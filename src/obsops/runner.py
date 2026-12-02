"""Execute an analysis script and record it as a run (locally or as a Slurm job)."""

from __future__ import annotations

import json
import os
import platform
import re
import shlex
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any

from obsops.api import ENV_RUN_DIR, ENV_SCOPE, ENV_SET
from obsops.checks import scan_script
from obsops.fingerprint import sha256_file, sha256_text
from obsops.project import ObsopsError, Project, validate_topic
from obsops.providers import sopran_data_root
from obsops.records import (
    SCOPES,
    SESSION,
    allocate_run_dir,
    now_iso,
    write_manifest,
)


@dataclass
class RunRequest:
    script: Path
    why: str
    scope: str = "full"
    topic: str | None = None
    overrides: dict[str, Any] = field(default_factory=dict)
    argv: list[str] = field(default_factory=list)
    parent: str | None = None


@dataclass(frozen=True)
class RunOutcome:
    run_dir: Path
    status: str
    exit_code: int
    warnings: tuple[str, ...]


def parse_set(items: list[str]) -> dict[str, Any]:
    """``k=v`` pairs; values are read as JSON when possible, otherwise as text."""
    overrides: dict[str, Any] = {}
    for item in items:
        key, separator, raw = item.partition("=")
        if not separator or not key:
            raise ObsopsError(f"--set は name=value の形で書きます: {item!r}")
        try:
            overrides[key] = json.loads(raw)
        except ValueError:
            overrides[key] = raw
    return overrides


def interpreter(project: Project) -> str:
    """Python that runs the scripts.

    In order: ``.obsops/local.toml``, the project's ``.venv``, the user config, and the
    Python running obsops.
    """
    configured = project.project_local.get("python", {}).get("executable")
    if configured:
        return str(configured)
    for candidate in (".venv/Scripts/python.exe", ".venv/bin/python"):
        path = project.root / candidate
        if path.is_file():
            return str(path)
    configured = project.local.get("python", {}).get("executable")
    if configured:
        return str(configured)
    return sys.executable


# ---------------------------------------------------------------------------
# Creating a run


def prepare(
    project: Project, request: RunRequest, *, backend: str, python: str
) -> tuple[Path, dict[str, Any]]:
    """Check the request, reserve a run ID and write the first manifest."""
    script = request.script.resolve()
    if not script.is_file():
        raise ObsopsError(f"スクリプトがありません: {request.script}")
    if not request.why.strip():
        raise ObsopsError("--why に、この run で確かめたいことを書いてください")
    if request.scope not in SCOPES:
        raise ObsopsError(f"--scope は {' / '.join(SCOPES)} のどちらかです")
    topic = validate_topic(request.topic) if request.topic else project.topic_for(script)
    relative_script = project.relative(script)
    path_warnings = [
        finding.message(project.relative(finding.path)) for finding in scan_script(script)
    ]
    code = code_provenance(project, script, python)

    run_dir = allocate_run_dir(project, topic)
    manifest: dict[str, Any] = {
        "run": {
            "id": run_dir.name,
            "topic": topic,
            "why": request.why.strip(),
            "scope": request.scope,
            "status": "running" if backend == "local" else "submitted",
            "created_at": now_iso(),
            "parent": request.parent,
            "keep": False,
            "warnings": path_warnings or None,
        },
        "command": {
            "script": relative_script,
            "argv": list(request.argv),
            "set": dict(request.overrides),
        },
        "params": {},
        "code": code,
        "inputs": [],
        "outputs": [],
        "job": {"backend": backend, "attempts": []},
    }
    write_manifest(run_dir, manifest)
    return run_dir, manifest


def execute(project: Project, request: RunRequest) -> RunOutcome:
    """Run the script here, echoing its output, and record the run."""
    python = interpreter(project)
    run_dir, manifest = prepare(project, request, backend="local", python=python)
    for warning in manifest["run"].get("warnings") or []:
        print(f"obso: 注意: {warning}", file=sys.stderr, flush=True)
    return launch(project, run_dir, manifest, python=python, tee=True)


def launch(
    project: Project,
    run_dir: Path,
    manifest: dict[str, Any],
    *,
    python: str,
    tee: bool,
) -> RunOutcome:
    """Start the script of a prepared run, wait for it and complete the manifest."""
    attempts: list[dict[str, Any]] = manifest["job"]["attempts"]
    if attempts and "started_at" not in attempts[-1]:
        attempt = attempts[-1]  # submitted to Slurm, now starting on a node
    else:
        attempt = {}
        attempts.append(attempt)
    attempt.update({"host": platform.node(), "started_at": now_iso()})
    manifest["run"]["status"] = "running"
    write_manifest(run_dir, manifest)

    command_info = manifest["command"]
    env = dict(os.environ)
    env.update(
        {
            ENV_RUN_DIR: str(run_dir),
            ENV_SCOPE: str(manifest["run"]["scope"]),
            ENV_SET: json.dumps(command_info.get("set", {})),
            "PYTHONUNBUFFERED": "1",
        }
    )
    data_root = sopran_data_root(project)
    if data_root is not None:
        # Scripts that also call sopran directly see the same Store as obsops.data().
        env.setdefault("SOPRAN_DATA_ROOT", data_root)
    command = [python, str(project.root / command_info["script"]), *command_info.get("argv", [])]
    try:
        exit_code = _run_logged(command, project.root, env, run_dir, manifest, attempt, tee=tee)
        status = "completed" if exit_code == 0 else "failed"
    except KeyboardInterrupt:
        exit_code, status = 130, "cancelled"
    attempt["finished_at"] = now_iso()
    attempt["exit_code"] = exit_code
    manifest["run"]["status"] = status

    found_before = [str(warning) for warning in manifest["run"].get("warnings") or []]
    warnings = found_before + _merge_session(run_dir, manifest)
    if warnings:
        manifest["run"]["warnings"] = warnings
    write_manifest(run_dir, manifest)
    return RunOutcome(run_dir, status, exit_code, tuple(warnings))


# Records, not code: changes here do not make the code differ from the commit.
_NOT_CODE = (":(exclude)results", ":(exclude)notes", ":(exclude)LOG.md")


def code_provenance(project: Project, script: Path, python: str) -> dict[str, Any]:
    code: dict[str, Any] = {"script_sha256": sha256_file(script)}
    root = project.root
    head = _git(root, "rev-parse", "HEAD")
    if head is not None:
        code["git_commit"] = head
        status = _git(root, "status", "--porcelain", "--untracked-files=no", "--", ".", *_NOT_CODE)
        listed = _git(root, "ls-files", "--others", "--exclude-standard", "--", "analysis")
        untracked = sorted(line for line in (listed or "").splitlines() if line)
        code["git_dirty"] = bool(status) or bool(untracked)
        if code["git_dirty"]:
            diff = _git(root, "diff", "HEAD", "--binary", "--", ".", *_NOT_CODE) or ""
            contents = "".join(f"{path}:{sha256_file(root / path)}\n" for path in untracked)
            code["diff_sha256"] = sha256_text(diff + contents)
        if untracked:
            code["untracked"] = untracked
        tracked = _git(root, "ls-files", "--error-unmatch", str(script))
        code["script_tracked"] = tracked is not None
    code.update(_interpreter_versions(python, project.tracked_packages))
    return code


def _interpreter_versions(python: str, packages: tuple[str, ...]) -> dict[str, Any]:
    probe = (
        "import json, sys, importlib.metadata as m\n"
        "out = {'python': sys.version.split()[0], 'packages': {}}\n"
        "for name in json.loads(sys.argv[1]):\n"
        "    try: out['packages'][name] = m.version(name)\n"
        "    except m.PackageNotFoundError: out['packages'][name] = 'not installed'\n"
        "print(json.dumps(out))\n"
    )
    try:
        completed = subprocess.run(
            [python, "-c", probe, json.dumps(["obsops", *packages])],
            capture_output=True,
            text=True,
            timeout=120,
            check=True,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise ObsopsError(f"解析用の Python（{python}）を起動できません: {error}") from None
    loaded: dict[str, Any] = json.loads(completed.stdout)
    loaded["python_executable"] = python
    return loaded


def _git(root: Path, *args: str) -> str | None:
    try:
        completed = subprocess.run(
            ["git", *args], cwd=root, capture_output=True, text=True, timeout=60
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return completed.stdout.strip() if completed.returncode == 0 else None


def _run_logged(
    command: list[str],
    cwd: Path,
    env: dict[str, str],
    run_dir: Path,
    manifest: dict[str, Any],
    attempt: dict[str, Any],
    *,
    tee: bool,
) -> int:
    """Run the command, writing stdout and stderr to log/ (and to the terminal if tee)."""
    log_dir = run_dir / "log"
    log_dir.mkdir(exist_ok=True)
    with (
        (log_dir / "stdout.log").open("wb") as stdout_log,
        (log_dir / "stderr.log").open("wb") as stderr_log,
    ):
        process = subprocess.Popen(
            command, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )
        attempt["pid"] = process.pid
        write_manifest(run_dir, manifest)
        assert process.stdout is not None and process.stderr is not None
        threads = [
            threading.Thread(
                target=_copy, args=(process.stdout, stdout_log, sys.stdout if tee else None)
            ),
            threading.Thread(
                target=_copy, args=(process.stderr, stderr_log, sys.stderr if tee else None)
            ),
        ]
        for thread in threads:
            thread.start()
        try:
            exit_code = process.wait()
        except KeyboardInterrupt:
            process.terminate()
            process.wait()
            raise
        finally:
            for thread in threads:
                thread.join()
    return exit_code


def _copy(source: IO[bytes], log: IO[bytes], terminal: IO[str] | None) -> None:
    sink = getattr(terminal, "buffer", None) if terminal is not None else None
    while chunk := source.read1(65536):  # type: ignore[attr-defined]
        log.write(chunk)
        log.flush()
        if sink is not None:
            sink.write(chunk)
            sink.flush()
        elif terminal is not None:
            terminal.write(chunk.decode(errors="replace"))
            terminal.flush()


def _merge_session(run_dir: Path, manifest: dict[str, Any]) -> list[str]:
    """Move what the script reported through the API into the manifest."""
    warnings: list[str] = []
    session_path = run_dir / SESSION
    state: dict[str, Any] = {}
    if session_path.is_file():
        state = json.loads(session_path.read_text(encoding="utf-8"))
        session_path.unlink()

    params = state.get("params", {})
    manifest["params"] = {name: entry["value"] for name, entry in params.items()}
    units = {name: entry["unit"] for name, entry in params.items() if entry.get("unit")}
    if units:
        manifest["param_units"] = units
    overrides = manifest["command"].get("set", {})
    unused = sorted(set(overrides) - set(params))
    if unused:
        warnings.append(f"--set {', '.join(unused)} はスクリプトで使われませんでした")
    if manifest["run"]["scope"] == "quick" and not state.get("scope_queried"):
        warnings.append(
            "--scope quick を指定しましたが、スクリプトは obsops.scope() を見ていません。"
            "対象全体で実行された可能性があります"
        )

    manifest["inputs"] = state.get("inputs", [])
    outputs: list[dict[str, Any]] = []
    out_dir = run_dir / "out"
    if out_dir.is_dir():
        for path in sorted(item for item in out_dir.rglob("*") if item.is_file()):
            outputs.append(
                {
                    "kind": "file",
                    "path": path.relative_to(run_dir).as_posix(),
                    "sha256": sha256_file(path),
                }
            )
    outputs.extend({"kind": "store", **entry} for entry in state.get("store_outputs", []))
    manifest["outputs"] = outputs
    if not state and manifest["run"]["status"] == "completed":
        warnings.append("スクリプトは obsops の API を使っていません。入力は記録されていません")
    return warnings


# ---------------------------------------------------------------------------
# Slurm


_SUBMITTED_RE = re.compile(r"Submitted batch job (\d+)")
_PARSABLE_RE = re.compile(r"^(\d+)(;\S+)?$", re.MULTILINE)


def submit(
    project: Project, request: RunRequest, *, extra_options: list[str] | None = None
) -> tuple[Path, str]:
    """Write ``log/job.sh`` for the run and hand it to sbatch."""
    slurm = project.local.get("slurm", {})
    python = str(slurm.get("python") or interpreter(project))
    run_dir, manifest = prepare(project, request, backend="slurm", python=python)
    script_path = run_dir / "log" / "job.sh"
    script_path.write_text(
        _job_script(project, run_dir, slurm, python), encoding="utf-8", newline="\n"
    )

    log = project.relative(run_dir / "log")
    command = [
        str(slurm.get("sbatch", "sbatch")),
        "-J",
        f"obso-{run_dir.name}",
        "-D",
        str(project.root),
        "-o",
        f"{log}/slurm-%j.out",
        "-e",
        f"{log}/slurm-%j.err",
        *[str(option) for option in slurm.get("options", [])],
        *(extra_options or []),
        project.relative(script_path),
    ]
    manifest["job"]["sbatch"] = command
    try:
        completed = subprocess.run(
            command, cwd=project.root, capture_output=True, text=True, timeout=300
        )
    except (OSError, subprocess.SubprocessError) as error:
        _fail_submission(run_dir, manifest, str(error))
        raise ObsopsError(f"sbatch を実行できません: {error}") from None
    output = completed.stdout + completed.stderr
    job_id = _parse_job_id(completed.stdout)
    if completed.returncode != 0 or job_id is None:
        _fail_submission(run_dir, manifest, output.strip())
        raise ObsopsError(f"sbatch が失敗しました（{run_dir.name}）:\n{output.strip()}")
    manifest["job"]["attempts"].append({"job_id": job_id, "submitted_at": now_iso()})
    write_manifest(run_dir, manifest)
    return run_dir, job_id


def _job_script(project: Project, run_dir: Path, slurm: dict[str, Any], python: str) -> str:
    lines = [
        "#!/bin/bash",
        f"# obsops run {run_dir.name}: started by `obso run --slurm`",
        "set -e",
        f"cd {shlex.quote(project.root.as_posix())}",
        *[str(line) for line in slurm.get("setup", [])],
        f"exec {shlex.quote(python)} -m obsops.job {shlex.quote(project.relative(run_dir))}",
    ]
    return "\n".join(lines) + "\n"


def _parse_job_id(stdout: str) -> str | None:
    match = _SUBMITTED_RE.search(stdout) or _PARSABLE_RE.search(stdout.strip())
    return match.group(1) if match else None


def _fail_submission(run_dir: Path, manifest: dict[str, Any], message: str) -> None:
    manifest["run"]["status"] = "failed"
    manifest["run"]["warnings"] = [f"sbatch に失敗: {message}"]
    write_manifest(run_dir, manifest)
