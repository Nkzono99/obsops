"""Relations between runs, inputs and the documents that cite them.

- ``stale``: runs whose inputs no longer match what the aliases point to.
- ``citations``: where run IDs appear (README, LOG, notes, extra paths).
- ``clean_candidates``: old runs that nothing cites.
- ``diff``: what differs between two runs.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from obsops.fingerprint import sha256_file
from obsops.project import SCRATCH, ObsopsError, Project
from obsops.providers import DataRef, resolve
from obsops.records import TERMINAL, read_manifest, read_results, run_dirs

RUN_REF_RE = re.compile(r"R\d{8}-\d{4}")
_CITING_SUFFIXES = {".md", ".tex", ".txt", ".toml", ".py", ".bib", ".csv", ".json"}
_RECORD_ONLY_KEYS = {"alias", "provider", "fingerprint"}


@dataclass
class RunInfo:
    run_dir: Path
    manifest: dict[str, Any]

    @property
    def id(self) -> str:
        return str(self.manifest["run"]["id"])


def load_runs(project: Project) -> dict[str, RunInfo]:
    return {run_dir.name: RunInfo(run_dir, read_manifest(run_dir)) for run_dir in run_dirs(project)}


# ---------------------------------------------------------------------------
# stale


@dataclass
class Staleness:
    run_id: str
    topic: str
    reasons: list[str] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)
    code_changed: bool = False
    cited: bool = False

    @property
    def stale(self) -> bool:
        return bool(self.reasons)

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.run_id,
            "topic": self.topic,
            "stale": self.stale,
            "reasons": self.reasons,
            "unknown": self.unknown,
            "code_changed": self.code_changed,
            "cited": self.cited,
        }


def stale(project: Project) -> list[Staleness]:
    """Check every completed run; return those that are stale, unverifiable or edited."""
    runs = load_runs(project)
    cited = citations(project, runs)
    resolved: dict[str, DataRef | ObsopsError] = {}
    memo: dict[str, Staleness] = {}

    def current(alias: str) -> DataRef | ObsopsError:
        if alias not in resolved:
            try:
                resolved[alias] = resolve(project, alias)
            except ObsopsError as error:
                resolved[alias] = error
        return resolved[alias]

    def check(run_id: str, visiting: frozenset[str]) -> Staleness:
        if run_id in memo:
            return memo[run_id]
        info = runs[run_id]
        result = Staleness(run_id, str(info.manifest["run"]["topic"]), cited=run_id in cited)
        aliases = project.data_aliases
        for record in info.manifest.get("inputs", []):
            alias = str(record["alias"])
            if alias not in aliases:
                result.reasons.append(f"別名 {alias} は obsops.toml から消えた")
                continue
            changed = _spec_change(record, aliases[alias])
            if changed:
                result.reasons.append(f"{alias} の指す先が変わった（{changed}）")
                continue
            if record.get("provider") == "run":
                source = str(record.get("run"))
                if source in runs and source not in visiting:
                    if check(source, visiting | {run_id}).stale:
                        result.reasons.append(f"{alias} の入力元 {source} が古い")
                        continue
            now = current(alias)
            if isinstance(now, ObsopsError):
                result.unknown.append(f"{alias} を確かめられない: {now}")
            elif now.fingerprint != record.get("fingerprint"):
                result.reasons.append(f"{alias} の内容が変わった（fingerprint）")
        script = project.root / str(info.manifest["command"]["script"])
        recorded = info.manifest.get("code", {}).get("script_sha256")
        result.code_changed = not script.is_file() or sha256_file(script) != recorded
        memo[run_id] = result
        return result

    report = []
    for run_id, info in runs.items():
        if info.manifest["run"].get("status") != "completed":
            continue
        entry = check(run_id, frozenset())
        if entry.stale or entry.unknown or entry.code_changed:
            report.append(entry)
    return report


def _spec_change(record: dict[str, Any], spec: dict[str, Any]) -> str:
    """Describe how the alias definition differs from the one the run read."""
    if record.get("provider") != spec.get("provider"):
        return f"provider: {record.get('provider')} → {spec.get('provider')}"
    old = {key: str(value) for key, value in record.items() if key not in _RECORD_ONLY_KEYS}
    new = {key: str(value) for key, value in spec.items() if key != "provider"}
    parts = [
        f"{key}: {old.get(key, '-')} → {new.get(key, '-')}"
        for key in sorted(old.keys() | new.keys())
        if old.get(key) != new.get(key)
    ]
    return ", ".join(parts)


# ---------------------------------------------------------------------------
# citations and cleaning


def citing_files(project: Project) -> list[Path]:
    files: list[Path] = []
    for name in ("README.md", "LOG.md"):
        path = project.root / name
        if path.is_file():
            files.append(path)
    roots = [project.analysis_dir, project.root / "notes"]
    extra = project.config.get("clean", {}).get("extra_paths", [])
    roots.extend((project.root / str(path)).resolve() for path in extra)
    for root in roots:
        if root.is_file():
            files.append(root)
        elif root.is_dir():
            files.extend(
                path
                for path in root.rglob("*")
                if path.is_file() and path.suffix.lower() in _CITING_SUFFIXES
            )
    return files


def citations(project: Project, runs: dict[str, RunInfo] | None = None) -> dict[str, list[str]]:
    """Run ID → where it is cited (documents, aliases, inputs of other runs, keep)."""
    runs = load_runs(project) if runs is None else runs
    cited: dict[str, list[str]] = {}

    def add(run_id: str, where: str) -> None:
        cited.setdefault(run_id, [])
        if where not in cited[run_id]:
            cited[run_id].append(where)

    for path in citing_files(project):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        where = _display(project, path)
        for run_id in RUN_REF_RE.findall(text):
            add(run_id, where)
    # obsops.toml is read for its aliases, not as text: its comments hold example IDs.
    for alias, spec in project.data_aliases.items():
        if spec.get("provider") == "run" and spec.get("run"):
            add(str(spec["run"]), f"obsops.toml [data.{alias}]")
    for run_id, info in runs.items():
        if info.manifest["run"].get("keep"):
            add(run_id, "keep")
        for record in info.manifest.get("inputs", []):
            if record.get("provider") == "run":
                add(str(record.get("run")), f"{run_id} の入力")
    return cited


def clean_candidates(project: Project, older_than_days: float) -> list[RunInfo]:
    runs = load_runs(project)
    cited = citations(project, runs)
    limit = datetime.now().astimezone() - timedelta(days=older_than_days)
    candidates = []
    for run_id, info in runs.items():
        run = info.manifest["run"]
        if run_id in cited or run.get("status") not in TERMINAL:
            continue
        if datetime.fromisoformat(str(run["created_at"])) > limit:
            continue
        candidates.append(info)
    return candidates


def remove_runs(candidates: list[RunInfo]) -> None:
    for info in candidates:
        shutil.rmtree(info.run_dir)
        topic_dir = info.run_dir.parent
        if topic_dir.is_dir() and not any(topic_dir.iterdir()):
            topic_dir.rmdir()


def scratch_dir(project: Project) -> Path:
    return project.results_dir / SCRATCH


def _display(project: Project, path: Path) -> str:
    try:
        return path.resolve().relative_to(project.root).as_posix()
    except ValueError:
        return str(path)


# ---------------------------------------------------------------------------
# diff


def diff(run_a: Path, run_b: Path) -> dict[str, Any]:
    a, b = read_manifest(run_a), read_manifest(run_b)
    return {
        "runs": [a["run"]["id"], b["run"]["id"]],
        "run": _changed(
            {key: a["run"].get(key) for key in ("topic", "scope", "status", "why")},
            {key: b["run"].get(key) for key in ("topic", "scope", "status", "why")},
        ),
        "script": _changed(
            {"script": a["command"].get("script"), "argv": a["command"].get("argv")},
            {"script": b["command"].get("script"), "argv": b["command"].get("argv")},
        ),
        "params": _changed(a.get("params", {}), b.get("params", {})),
        "inputs": _changed(_inputs_by_alias(a), _inputs_by_alias(b)),
        "code": _changed(_code_summary(a), _code_summary(b)),
        "results": _result_changes(read_results(run_a), read_results(run_b)),
        "outputs": _changed(_output_hashes(a), _output_hashes(b)),
    }


def _output_hashes(manifest: dict[str, Any]) -> dict[str, str]:
    return {
        str(entry["path"]): str(entry.get("sha256", ""))[:12]
        for entry in manifest.get("outputs", [])
        if entry.get("kind") == "file"
    }


def _changed(a: dict[str, Any], b: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {"key": key, "a": a.get(key), "b": b.get(key)}
        for key in sorted(a.keys() | b.keys())
        if a.get(key) != b.get(key)
    ]


def _inputs_by_alias(manifest: dict[str, Any]) -> dict[str, str]:
    summary = {}
    for record in manifest.get("inputs", []):
        target = ", ".join(
            f"{key}={value}" for key, value in record.items() if key not in _RECORD_ONLY_KEYS
        )
        summary[str(record["alias"])] = f"{target} [{str(record.get('fingerprint'))[-12:]}]"
    return summary


def _code_summary(manifest: dict[str, Any]) -> dict[str, Any]:
    code = manifest.get("code", {})
    summary = {
        key: code.get(key)
        for key in ("git_commit", "git_dirty", "diff_sha256", "script_sha256", "python")
    }
    for name, version in code.get("packages", {}).items():
        summary[f"package:{name}"] = version
    return summary


def _result_changes(
    a: dict[str, dict[str, Any]], b: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    rows = []
    for key in sorted(a.keys() | b.keys()):
        value_a: Any = a.get(key, {}).get("value")
        value_b: Any = b.get(key, {}).get("value")
        row: dict[str, Any] = {
            "key": key,
            "a": value_a,
            "b": value_b,
            "unit": a.get(key, {}).get("unit") or b.get(key, {}).get("unit"),
            "same": value_a == value_b,
        }
        if _is_number(value_a) and _is_number(value_b):
            number_a, number_b = float(value_a), float(value_b)
            row["delta"] = number_b - number_a
            if number_a != 0:
                row["relative"] = (number_b - number_a) / abs(number_a)
        rows.append(row)
    return rows


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)
