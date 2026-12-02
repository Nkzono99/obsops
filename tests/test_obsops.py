from __future__ import annotations

import json
import re
import subprocess
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from obsops import cli, records
from obsops.api import _coerce
from obsops.project import ObsopsError, Project

Write = Callable[[Path, str], Path]

ANALYSIS = """
import obsops

scale = obsops.param("scale", 2.0, unit="nT")
table = obsops.data("table")
values = [float(line) for line in open(table).read().split()[1:]]
if obsops.scope() == "quick":
    values = values[:1]
total = scale * sum(values)
print("total", total)
with open(obsops.out("summary.csv"), "w") as handle:
    handle.write(f"total\\n{total}\\n")
obsops.result("total", total, unit="nT")
obsops.result("n", len(values))
"""


def _manifest(root: Path, run_id: str) -> dict[str, Any]:
    return records.read_manifest(records.find_run(Project(root), run_id))


def _run_ids(root: Path) -> list[str]:
    return sorted(path.name for path in records.run_dirs(Project(root)))


def _pin_table(root: Path) -> None:
    assert cli.main(["data", "pin", "table", "provider=file", "root=ext", "path=table.csv"]) == 0


def test_init_creates_project(project: Path) -> None:
    config = tomllib.loads((project / "obsops.toml").read_text(encoding="utf-8"))
    assert config["project"]["name"] == "demo"
    assert "obsops:begin" in (project / "AGENTS.md").read_text(encoding="utf-8")
    assert (project / "CLAUDE.md").read_text(encoding="utf-8") == "@AGENTS.md\n"
    assert "<!-- board -->" in (project / "analysis" / "README.md").read_text(encoding="utf-8")
    with pytest.raises(ObsopsError):
        from obsops.scaffold import init

        init(project, name=None, description="", git=False)


def test_run_records_inputs_params_outputs_and_results(project: Path, write: Write) -> None:
    _pin_table(project)
    write(project / "analysis" / "sums" / "total.py", ANALYSIS)
    code = cli.main(
        ["run", "analysis/sums/total.py", "--why", "合計を確かめる", "--set", "scale=3"]
    )
    assert code == 0
    [run_id] = _run_ids(project)
    manifest = _manifest(project, run_id)
    assert manifest["run"]["status"] == "completed"
    assert manifest["run"]["topic"] == "sums"
    assert manifest["params"] == {"scale": 3.0}
    assert manifest["param_units"] == {"scale": "nT"}
    assert manifest["command"]["set"] == {"scale": 3}
    [record] = manifest["inputs"]
    assert record["alias"] == "table" and record["fingerprint"].startswith("sha256:")
    assert {entry["path"] for entry in manifest["outputs"]} == {
        "out/summary.csv",
        "out/results.json",
    }
    assert manifest["code"]["packages"]["obsops"]
    assert manifest["job"]["attempts"][0]["exit_code"] == 0
    run_dir = records.find_run(Project(project), run_id)
    results = json.loads((run_dir / "out" / "results.json").read_text(encoding="utf-8"))
    assert results["total"] == {"value": 18.0, "unit": "nT"}
    assert "total 18.0" in (run_dir / "log" / "stdout.log").read_text(encoding="utf-8")
    assert not (run_dir / records.SESSION).exists()


def test_failed_script_is_recorded(project: Path, write: Write) -> None:
    write(project / "analysis" / "bad" / "fail.py", "raise SystemExit(3)\n")
    assert cli.main(["run", "analysis/bad/fail.py", "--why", "失敗を記録する"]) == 3
    [run_id] = _run_ids(project)
    assert _manifest(project, run_id)["run"]["status"] == "failed"


def test_quick_scope_without_scope_call_warns(project: Path, write: Write) -> None:
    write(project / "analysis" / "q" / "noscope.py", "import obsops\nobsops.result('a', 1)\n")
    cli.main(["run", "analysis/q/noscope.py", "--why", "quick の確認", "--scope", "quick"])
    [run_id] = _run_ids(project)
    warnings = _manifest(project, run_id)["run"]["warnings"]
    assert any("obsops.scope()" in warning for warning in warnings)


def test_unused_set_warns_and_wrong_type_fails(project: Path, write: Write) -> None:
    _pin_table(project)
    write(project / "analysis" / "sums" / "total.py", ANALYSIS)
    cli.main(["run", "analysis/sums/total.py", "--why", "w", "--set", "nope=1"])
    [run_id] = _run_ids(project)
    assert any("nope" in w for w in _manifest(project, run_id)["run"]["warnings"])
    code = cli.main(["run", "analysis/sums/total.py", "--why", "w", "--set", "scale=abc"])
    assert code != 0


def test_direct_execution_writes_to_scratch(project: Path, write: Write) -> None:
    _pin_table(project)
    script = write(project / "analysis" / "sums" / "total.py", ANALYSIS)
    subprocess.run([sys.executable, str(script)], cwd=project, check=True, capture_output=True)
    assert (project / "results" / "_scratch" / "sums" / "summary.csv").is_file()
    assert _run_ids(project) == []


def test_rerun_diff_and_stale(project: Path, write: Write, tmp_path: Path) -> None:
    _pin_table(project)
    write(project / "analysis" / "sums" / "total.py", ANALYSIS)
    cli.main(["run", "analysis/sums/total.py", "--why", "基準"])
    [first] = _run_ids(project)
    assert cli.main(["rerun", first, "--set", "scale=4"]) == 0
    second = [run for run in _run_ids(project) if run != first][0]
    manifest = _manifest(project, second)
    assert manifest["run"]["parent"] == first
    assert manifest["params"]["scale"] == 4.0

    from obsops import lineage

    report = lineage.diff(
        records.find_run(Project(project), first), records.find_run(Project(project), second)
    )
    assert [row["key"] for row in report["params"]] == ["scale"]
    total = next(row for row in report["results"] if row["key"] == "total")
    assert total["relative"] == pytest.approx(1.0)
    changed_files = {row["key"] for row in report["outputs"]}
    assert changed_files == {"out/summary.csv", "out/results.json"}

    assert lineage.stale(Project(project)) == []
    (tmp_path / "external" / "table.csv").write_text("x\n5\n", encoding="utf-8")
    report_stale = {entry.run_id: entry for entry in lineage.stale(Project(project))}
    assert set(report_stale) == {first, second}
    assert "内容が変わった" in report_stale[first].reasons[0]


def test_run_provider_propagates_staleness(project: Path, write: Write) -> None:
    _pin_table(project)
    write(project / "analysis" / "sums" / "total.py", ANALYSIS)
    cli.main(["run", "analysis/sums/total.py", "--why", "標本を作る"])
    [source] = _run_ids(project)
    cli.main(["data", "pin", "summary", "provider=run", f"run={source}", "file=summary.csv"])
    write(
        project / "analysis" / "use" / "read.py",
        """
        import obsops
        text = open(obsops.data("summary")).read()
        obsops.result("lines", len(text.splitlines()))
        """,
    )
    cli.main(["run", "analysis/use/read.py", "--why", "標本を読む"])
    consumer = [run for run in _run_ids(project) if run != source][0]
    assert _manifest(project, consumer)["inputs"][0]["run"] == source

    from obsops import lineage

    cli.main(["data", "pin", "table", "path=other.csv"])
    (Path(Project(project).local["roots"]["ext"]) / "other.csv").write_text("x\n9\n")
    report = {entry.run_id: entry for entry in lineage.stale(Project(project))}
    assert "指す先が変わった" in report[source].reasons[0]
    assert f"入力元 {source} が古い" in report[consumer].reasons[0]
    assert report[source].cited  # the alias and the consumer cite it
    cited = lineage.citations(Project(project))
    assert "obsops.toml [data.summary]" in cited[source]
    assert consumer not in cited  # nothing cites the consumer


def test_clean_keeps_cited_and_kept_runs(project: Path, write: Write) -> None:
    write(project / "analysis" / "t" / "a.py", "import obsops\nobsops.result('a', 1)\n")
    for _ in range(3):
        cli.main(["run", "analysis/t/a.py", "--why", "掃除の確認"])
    cited, kept, loose = _run_ids(project)
    for run_id in (cited, kept, loose):
        run_dir = records.find_run(Project(project), run_id)
        manifest = records.read_manifest(run_dir)
        manifest["run"]["created_at"] = "2020-01-01T00:00:00+09:00"
        records.write_manifest(run_dir, manifest)
    (project / "LOG.md").write_text(f"## 2026-12-03\n- 結果は {cited}\n", encoding="utf-8")
    cli.main(["keep", kept])
    assert cli.main(["clean"]) == 0
    assert len(_run_ids(project)) == 3
    assert cli.main(["clean", "--yes"]) == 0
    assert _run_ids(project) == [cited, kept]


def test_data_pin_keeps_comments_and_validates(project: Path) -> None:
    _pin_table(project)
    text = (project / "obsops.toml").read_text(encoding="utf-8")
    assert "# 入力の別名" in text and "[data.table]" in text
    assert cli.main(["data", "pin", "broken", "provider=nowhere"]) == 1


def test_list_brief_json_and_context(
    project: Path, write: Write, capsys: pytest.CaptureFixture[str]
) -> None:
    write(project / "analysis" / "t" / "a.py", "import obsops\nobsops.result('a', 1)\n")
    cli.main(["run", "analysis/t/a.py", "--why", "一覧の確認"])
    capsys.readouterr()
    cli.main(["list", "--brief", "--json"])
    [row] = json.loads(capsys.readouterr().out)
    assert {"id", "status", "run_dir", "label", "case", "job_id", "elapsed"} <= set(row)
    assert row["run_dir"].startswith("results/t/R")
    assert (row["label"], row["case"]) == ("一覧の確認", "t")
    assert re.fullmatch(r"\d\d:\d\d:\d\d", row["elapsed"])  # as Slurm and runo list write it
    cli.main(["context", "--json"])
    context = json.loads(capsys.readouterr().out)
    assert context["status_counts"]["completed"] == 1
    assert context["topics"]["t"]["runs"] == 1


def test_direct_paths_are_flagged_but_docstrings_are_not(project: Path, write: Write) -> None:
    write(
        project / "analysis" / "p" / "helper.py",
        '''
        """Copied from /LARGE1/group/user/scripts/old.py (a docstring is not checked)."""
        STORE = "F:/sopran_data"
        ''',
    )
    script = write(
        project / "analysis" / "p" / "direct.py",
        """
        import obsops
        from pathlib import Path
        # Path("/LARGE1/comment/is/ignored")
        fits = Path("/LARGE1/group/user") / "models/kaguya/er/fits/variants" / "v1"
        obsops.result("a", 1)
        """,
    )
    from obsops.checks import scan_script

    kinds = [(finding.path.name, finding.line, finding.kind) for finding in scan_script(script)]
    assert kinds == [
        ("direct.py", 4, "absolute"),
        ("direct.py", 4, "variants"),
        ("helper.py", 2, "absolute"),
    ]
    cli.main(["run", "analysis/p/direct.py", "--why", "直接のパスの警告"])
    [run_id] = _run_ids(project)
    warnings = _manifest(project, run_id)["run"]["warnings"]
    assert len(warnings) == 3 and all("obsops.data()" in warning for warning in warnings)
    assert cli.main(["doctor"]) == 0  # warnings, not failures


def test_doctor_passes_on_fresh_project(project: Path) -> None:
    assert cli.main(["doctor"]) == 0


def test_user_config_supplies_machine_defaults(project: Path, tmp_path: Path) -> None:
    from obsops.project import interpreter

    user = tmp_path / "user-config.toml"
    user.write_text(
        '[python]\nexecutable = "/user/python"\n'
        '[sopran]\ndata_root = "/user/store"\n'
        '[roots]\next = "/user/ext"\nshared = "/user/shared"\n',
        encoding="utf-8",
    )
    proj = Project(project)
    # The project's local.toml wins key by key; other keys come from the user config.
    assert proj.local["roots"]["ext"] != "/user/ext"
    assert proj.local["roots"]["shared"] == "/user/shared"
    assert proj.local["sopran"]["data_root"] == "/user/store"
    assert interpreter(proj) == sys.executable  # set in the project's local.toml

    (project / ".obsops" / "local.toml").write_text("", encoding="utf-8")
    assert interpreter(Project(project)) == "/user/python"
    (project / ".venv" / "Scripts").mkdir(parents=True)
    (project / ".venv" / "bin").mkdir(parents=True)
    (project / ".venv" / "Scripts" / "python.exe").write_text("")
    (project / ".venv" / "bin" / "python").write_text("")
    assert (
        interpreter(Project(project))
        .replace("\\", "/")
        .startswith(str(project / ".venv").replace("\\", "/"))
    )  # a project .venv is more specific than the user config


def test_library_aliases_resolve_with_the_analysis_python(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from obsops import providers

    _pin_table(project)
    here = providers.resolve(Project(project), "table")
    # Pretend the "file" provider needs a library that only the analysis Python has.
    monkeypatch.setattr(providers, "LIBRARY_PROVIDERS", frozenset({"file"}))
    monkeypatch.setattr(providers, "_same_python", lambda python: False)
    child = providers.resolve_all(Project(project))["table"]
    assert isinstance(child, providers.DataRef)
    assert (child.path, child.fingerprint, child.spec) == (here.path, here.fingerprint, here.spec)

    local = project / ".obsops" / "local.toml"
    local.write_text('[python]\nexecutable = "/no/such/python"\n', encoding="utf-8")
    failed = providers.resolve_all(Project(project))["table"]
    assert isinstance(failed, ObsopsError) and "/no/such/python" in str(failed)


def test_sopran_data_root_reaches_the_script(project: Path, write: Write) -> None:
    local = project / ".obsops" / "local.toml"
    local.write_text(
        local.read_text(encoding="utf-8") + '\n[sopran]\ndata_root = "/store/root"\n',
        encoding="utf-8",
    )
    write(
        project / "analysis" / "env" / "show.py",
        "import os, obsops\nobsops.result('root', os.environ.get('SOPRAN_DATA_ROOT'))\n",
    )
    cli.main(["run", "analysis/env/show.py", "--why", "Store root の受け渡し"])
    [run_id] = _run_ids(project)
    run_dir = records.find_run(Project(project), run_id)
    assert records.read_results(run_dir)["root"]["value"] == "/store/root"


def test_slurm_submit_job_and_sync(
    project: Path, write: Write, monkeypatch: pytest.MonkeyPatch
) -> None:
    import obsops.runner
    import obsops.slurm

    real_run = subprocess.run
    submitted: list[list[str]] = []

    def fake_run(command: list[str], *args: Any, **kwargs: Any) -> Any:
        if command[0] == "sbatch":
            submitted.append(command)
            return subprocess.CompletedProcess(
                command, 0, f"Submitted batch job {100 + len(submitted)}\n", ""
            )
        if command[0] == "sacct":
            return subprocess.CompletedProcess(command, 0, "102|TIMEOUT|2026-12-03T12:00:00\n", "")
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(obsops.runner.subprocess, "run", fake_run)
    monkeypatch.setattr(obsops.slurm.subprocess, "run", fake_run)
    write(
        project / "analysis" / "t" / "a.py",
        "import obsops\nobsops.result('a', obsops.param('k', 1))\n",
    )

    assert (
        cli.main(["run", "analysis/t/a.py", "--why", "Slurm の確認", "--slurm", "--set", "k=5"])
        == 0
    )
    [run_id] = _run_ids(project)
    manifest = _manifest(project, run_id)
    assert manifest["run"]["status"] == "submitted"
    assert manifest["job"]["attempts"] == [
        {"job_id": "101", "submitted_at": manifest["job"]["attempts"][0]["submitted_at"]}
    ]
    run_dir = records.find_run(Project(project), run_id)
    job_script = (run_dir / "log" / "job.sh").read_text(encoding="utf-8")
    assert "-m obsops.job" in job_script

    # What the job does on the compute node.
    from obsops import job

    assert job.main([str(run_dir)]) == 0
    manifest = _manifest(project, run_id)
    assert manifest["run"]["status"] == "completed"
    assert manifest["params"] == {"k": 5}
    [attempt] = manifest["job"]["attempts"]
    assert attempt["job_id"] == "101" and attempt["exit_code"] == 0

    # A second job that Slurm killed before it could complete its manifest.
    cli.main(["run", "analysis/t/a.py", "--why", "時間切れ", "--slurm"])
    killed = [run for run in _run_ids(project) if run != run_id][0]
    from obsops.slurm import sync

    [row] = sync(Project(project))
    assert row.run_id == killed and row.slurm_state == "TIMEOUT" and row.changed
    assert _manifest(project, killed)["run"]["status"] == "failed"


def test_run_ids_are_sequential_and_not_reused(project: Path) -> None:
    proj = Project(project)
    first = records.allocate_run_dir(proj, "a")
    second = records.allocate_run_dir(proj, "b")
    assert int(second.name[-4:]) == int(first.name[-4:]) + 1
    import shutil

    shutil.rmtree(second)
    third = records.allocate_run_dir(proj, "b")
    assert third.name != second.name


@pytest.mark.parametrize(
    ("value", "default", "expected"),
    [(3, 2.0, 3.0), (4.0, 1, 4), (True, False, True), ("x", "y", "x"), (5, "y", "5")],
)
def test_param_coercion(value: Any, default: Any, expected: Any) -> None:
    result = _coerce("p", value, default)
    assert result == expected and type(result) is type(expected)


@pytest.mark.parametrize(("value", "default"), [("abc", 1.0), (1.5, 2), (1, True)])
def test_param_coercion_rejects(value: Any, default: Any) -> None:
    with pytest.raises(ObsopsError):
        _coerce("p", value, default)


def test_git_dirty_counts_code_not_records(project: Path, write: Write) -> None:
    if subprocess.run(["git", "--version"], capture_output=True).returncode != 0:
        pytest.skip("git がありません")

    def git(*args: str) -> None:
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
            cwd=project,
            check=True,
            capture_output=True,
        )

    git("init", "-q")
    write(project / "analysis" / "t" / "a.py", "import obsops\nobsops.result('a', 1)\n")
    git("add", "-A")
    git("commit", "-q", "-m", "init")
    cli.main(["run", "analysis/t/a.py", "--why", "記録だけが増えた状態"])
    (project / "LOG.md").write_text("## 2026-12-03\n- メモ\n", encoding="utf-8")
    cli.main(["run", "analysis/t/a.py", "--why", "LOG と結果は dirty に数えない"])
    write(project / "analysis" / "t" / "helper.py", "X = 1\n")
    cli.main(["run", "analysis/t/a.py", "--why", "未追跡のヘルパーは数える"])
    first, second, third = (_manifest(project, run)["code"] for run in _run_ids(project))
    assert first["git_dirty"] is False and second["git_dirty"] is False
    assert third["git_dirty"] is True and third["untracked"] == ["analysis/t/helper.py"]
    assert first["script_tracked"] is True


def test_gitignore_keeps_only_manifest_and_results(project: Path) -> None:
    if subprocess.run(["git", "--version"], capture_output=True).returncode != 0:
        pytest.skip("git がありません")
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    run = project / "results" / "t" / "R20261203-0001"
    for relative in ("manifest.toml", "out/results.json", "out/big.csv", "log/stdout.log"):
        (run / relative).parent.mkdir(parents=True, exist_ok=True)
        (run / relative).write_text("x")
    (project / "results" / "_scratch" / "t").mkdir(parents=True)
    (project / "results" / "_scratch" / "t" / "results.json").write_text("x")

    def ignored(relative: str) -> bool:
        completed = subprocess.run(
            ["git", "check-ignore", "-q", relative], cwd=project, capture_output=True
        )
        return completed.returncode == 0

    assert not ignored("results/t/R20261203-0001/manifest.toml")
    assert not ignored("results/t/R20261203-0001/out/results.json")
    assert ignored("results/t/R20261203-0001/out/big.csv")
    assert ignored("results/t/R20261203-0001/log/stdout.log")
    assert ignored("results/_scratch/t/results.json")
    assert ignored(".obsops/local.toml")
    assert not ignored("obsops.toml")
