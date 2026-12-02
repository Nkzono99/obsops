"""Command line: ``obsops`` / ``obso``."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import unicodedata
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from obsops import __version__, lineage, records, scaffold
from obsops.checks import scan_file
from obsops.project import (
    TOPIC_RE,
    ObsopsError,
    Project,
    interpreter,
    load,
    user_config_path,
    validate_topic,
)
from obsops.providers import resolve_all, validate_spec
from obsops.runner import RunRequest, execute, parse_set, submit
from obsops.slurm import sync


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(errors="replace")
    args_list = list(sys.argv[1:] if argv is None else argv)
    # Everything after "--" goes to the analysis script untouched.
    script_args: list[str] = []
    if "--" in args_list:
        cut = args_list.index("--")
        args_list, script_args = args_list[:cut], args_list[cut + 1 :]
    parser = _parser()
    args = parser.parse_args(args_list)
    args.script_args = script_args
    if not hasattr(args, "handler"):
        parser.print_help()
        return 0
    try:
        return int(args.handler(args))
    except ObsopsError as error:
        print(f"obso: {error}", file=sys.stderr)
        return 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="obso", description="衛星観測データ解析の実行と記録を管理する"
    )
    parser.add_argument("--version", action="version", version=f"obsops {__version__}")
    sub = parser.add_subparsers(metavar="COMMAND")

    p = sub.add_parser("init", help="project を作る")
    p.add_argument("path", nargs="?", default=".")
    p.add_argument("--name")
    p.add_argument("--description", default="")
    p.add_argument("--no-git", action="store_true", help="git init しない")
    p.set_defaults(handler=cmd_init)

    p = sub.add_parser("run", help="スクリプトを実行して記録する（スクリプトの引数は -- の後）")
    p.add_argument("script", type=Path)
    _add_run_options(p, why_required=True)
    p.add_argument("--topic", help="既定は analysis/<topic>/ から決める")
    p.set_defaults(handler=cmd_run)

    p = sub.add_parser("rerun", help="run を同じスクリプトで、いまの別名とコードで再実行する")
    p.add_argument("run_id")
    _add_run_options(p, why_required=False)
    p.set_defaults(handler=cmd_rerun)

    p = sub.add_parser("list", help="run の一覧")
    p.add_argument("--topic")
    p.add_argument("--status", action="append", choices=records.STATUSES)
    p.add_argument("--scope", choices=records.SCOPES)
    p.add_argument("--brief", action="store_true", help="JSON を一覧に必要な項目だけにする")
    p.add_argument("--json", action="store_true")
    p.set_defaults(handler=cmd_list)

    p = sub.add_parser("show", help="run の詳細")
    p.add_argument("run_id")
    p.add_argument("--json", action="store_true")
    p.set_defaults(handler=cmd_show)

    p = sub.add_parser("diff", help="2 つの run の差")
    p.add_argument("run_a")
    p.add_argument("run_b")
    p.add_argument("--json", action="store_true")
    p.set_defaults(handler=cmd_diff)

    p = sub.add_parser("stale", help="入力が変わって古くなった run")
    p.add_argument("--cited", action="store_true", help="引用されている run だけを表示する")
    p.add_argument("--json", action="store_true")
    p.set_defaults(handler=cmd_stale)

    p = sub.add_parser("data", help="入力の別名")
    data_sub = p.add_subparsers(metavar="ACTION")
    q = data_sub.add_parser("list", help="別名と解決結果の一覧")
    q.add_argument("--json", action="store_true")
    q.set_defaults(handler=cmd_data_list)
    q = data_sub.add_parser("pin", help="別名を作る・指す先を変える（key= で key を消す）")
    q.add_argument("alias")
    q.add_argument("items", nargs="+", metavar="key=value")
    q.set_defaults(handler=cmd_data_pin)
    p.set_defaults(handler=cmd_data_list, json=False)

    p = sub.add_parser("note", help="run に注記を足す")
    p.add_argument("run_id")
    p.add_argument("text")
    p.add_argument("--by", default=os.environ.get("OBSOPS_BY", "user"))
    p.set_defaults(handler=cmd_note)

    p = sub.add_parser("keep", help="run に残す印を付ける")
    p.add_argument("run_id")
    p.add_argument("--unset", action="store_true")
    p.set_defaults(handler=cmd_keep)

    p = sub.add_parser("sync", help="Slurm の状態を manifest に反映する")
    p.add_argument("--json", action="store_true")
    p.set_defaults(handler=cmd_sync)

    p = sub.add_parser("clean", help="引用されていない古い run を片付ける")
    p.add_argument("--older-than", type=float, default=30.0, metavar="DAYS")
    p.add_argument("--yes", action="store_true", help="一覧を表示するだけでなく削除する")
    p.add_argument("--scratch", action="store_true", help="results/_scratch/ も消す")
    p.set_defaults(handler=cmd_clean)

    p = sub.add_parser("context", help="エージェント向けの現状要約")
    p.add_argument("--json", action="store_true")
    p.set_defaults(handler=cmd_context)

    p = sub.add_parser("doctor", help="設定と記録を検査する")
    p.set_defaults(handler=cmd_doctor)
    return parser


def _add_run_options(p: argparse.ArgumentParser, *, why_required: bool) -> None:
    p.add_argument("--why", required=why_required, help="この run で確かめたいこと")
    p.add_argument("--set", action="append", default=[], metavar="NAME=VALUE")
    p.add_argument("--scope", choices=records.SCOPES)
    p.add_argument("--slurm", action="store_true", help="Slurm に投入する")
    p.add_argument(
        "--slurm-opt",
        action="append",
        default=[],
        metavar="OPTION",
        help="この run だけの sbatch オプション（例: --slurm-opt=-t --slurm-opt=8:00:00）",
    )


# ---------------------------------------------------------------------------
# commands


def cmd_init(args: argparse.Namespace) -> int:
    root = Path(args.path)
    created = scaffold.init(root, name=args.name, description=args.description, git=not args.no_git)
    print(f"obsops project を作りました: {root.resolve()}")
    for path in created:
        print(f"  {path.relative_to(root.resolve()).as_posix()}")
    print("次に .obsops/local.toml と obsops.toml の [data] を書き、obso doctor で確かめます。")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    project = load()
    request = RunRequest(
        script=args.script,
        why=args.why,
        scope=args.scope or "full",
        topic=args.topic,
        overrides=parse_set(args.set),
        argv=args.script_args,
    )
    return _start(project, request, args)


def cmd_rerun(args: argparse.Namespace) -> int:
    project = load()
    parent_dir = records.find_run(project, args.run_id)
    parent = records.read_manifest(parent_dir)
    overrides = dict(parent["command"].get("set", {}))
    overrides.update(parse_set(args.set))
    changed = ", ".join(f"{key}={value}" for key, value in parse_set(args.set).items())
    why = (
        args.why
        or f"{parent['run']['why']}（{args.run_id} の再実行{'、' + changed if changed else ''}）"
    )
    request = RunRequest(
        script=project.root / parent["command"]["script"],
        why=why,
        scope=args.scope or str(parent["run"].get("scope", "full")),
        topic=str(parent["run"]["topic"]),
        overrides=overrides,
        argv=args.script_args or list(parent["command"].get("argv", [])),
        parent=args.run_id,
    )
    return _start(project, request, args)


def _start(project: Project, request: RunRequest, args: argparse.Namespace) -> int:
    if args.slurm:
        run_dir, job_id = submit(project, request, extra_options=args.slurm_opt)
        print(f"obso: {run_dir.name} を Slurm に投入しました（job {job_id}）")
        print(f"      {project.relative(run_dir)}  状態は obso sync で反映します")
        return 0
    if args.slurm_opt:
        raise ObsopsError("--slurm-opt は --slurm と一緒に使います")
    outcome = execute(project, request)
    for warning in outcome.warnings:
        print(f"obso: 注意: {warning}", file=sys.stderr)
    print(
        f"obso: {outcome.run_dir.name} {outcome.status}（{project.relative(outcome.run_dir)}）",
        file=sys.stderr,
    )
    return outcome.exit_code


def _brief(project: Project, run_dir: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    """One run as runops-hub reads it; keys shared with ``runo list --brief`` mean the same."""
    run = manifest["run"]
    attempts = manifest.get("job", {}).get("attempts", [])
    seconds = records.elapsed_seconds(manifest)
    return {
        "id": run["id"],
        "status": run["status"],
        "run_dir": project.relative(run_dir),
        "label": run["why"],
        "case": run["topic"],
        "topic": run["topic"],
        "scope": run.get("scope", "full"),
        "why": run["why"],
        "created_at": run["created_at"],
        "parent_run": run.get("parent") or "",
        "job_id": str(attempts[-1].get("job_id", "")) if attempts else "",
        "elapsed": _duration(seconds),
        "elapsed_seconds": seconds,
        "keep": bool(run.get("keep")),
    }


def _duration(seconds: float | None) -> str:
    """``[D-]HH:MM:SS`` as Slurm (and ``runo list``) writes elapsed time; "" when unknown."""
    if seconds is None:
        return ""
    total = int(seconds)
    days, rest = divmod(total, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    clock = f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{days}-{clock}" if days else clock


def cmd_list(args: argparse.Namespace) -> int:
    project = load()
    rows = []
    for run_dir in records.run_dirs(project):
        manifest = records.read_manifest(run_dir)
        run = manifest["run"]
        if args.topic and run["topic"] != args.topic:
            continue
        if args.status and run["status"] not in args.status:
            continue
        if args.scope and run.get("scope") != args.scope:
            continue
        rows.append((run_dir, manifest))
    rows.sort(key=lambda item: str(item[1]["run"]["id"]))
    if args.json:
        payload = [
            _brief(project, run_dir, manifest) if args.brief else manifest
            for run_dir, manifest in rows
        ]
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return 0
    if not rows:
        print("run はありません")
        return 0
    table = []
    for _run_dir, manifest in rows:
        run = manifest["run"]
        table.append(
            [
                run["id"],
                run["topic"],
                run["status"],
                run.get("scope", "full"),
                str(run["created_at"])[:16].replace("T", " "),
                _clip(str(run["why"]), 60),
            ]
        )
    print(_format_table(["ID", "topic", "状態", "scope", "作成", "目的"], table))
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    project = load()
    run_dir = records.find_run(project, args.run_id)
    manifest = records.read_manifest(run_dir)
    results = records.read_results(run_dir)
    if args.json:
        print(
            json.dumps({**manifest, "results": results}, ensure_ascii=False, indent=2, default=str)
        )
        return 0
    run = manifest["run"]
    print(f"{run['id']}  {run['topic']}  {run['status']}  scope={run.get('scope', 'full')}")
    print(f"  場所:   {project.relative(run_dir)}")
    print(f"  目的:   {run['why']}")
    if run.get("parent"):
        print(f"  元:     {run['parent']}")
    command = manifest["command"]
    print(f"  script: {command['script']} {' '.join(command.get('argv', []))}".rstrip())
    units = manifest.get("param_units", {})
    if manifest.get("params"):
        print("  params:")
        for key, value in manifest["params"].items():
            mark = " (--set)" if key in command.get("set", {}) else ""
            print(f"    {key} = {value!r} {units.get(key, '')}{mark}".rstrip())
    if manifest.get("inputs"):
        print("  inputs:")
        for record in manifest["inputs"]:
            target = ", ".join(
                f"{key}={value}"
                for key, value in record.items()
                if key not in ("alias", "provider", "fingerprint")
            )
            print(f"    {record['alias']} ({record['provider']}) {target}")
    code = manifest.get("code", {})
    commit = str(code.get("git_commit", "-"))[:10]
    dirty = " +未コミットの変更" if code.get("git_dirty") else ""
    print(f"  code:   {commit}{dirty}  python {code.get('python', '-')}")
    for name, version in code.get("packages", {}).items():
        print(f"    {name} {version}")
    for attempt in manifest.get("job", {}).get("attempts", []):
        job = f"job {attempt['job_id']} " if attempt.get("job_id") else ""
        print(
            f"  実行:   {job}{attempt.get('started_at', '-')} → {attempt.get('finished_at', '-')}"
            f"  exit={attempt.get('exit_code', '-')}"
        )
    outputs = [entry for entry in manifest.get("outputs", []) if entry.get("kind") == "file"]
    stores = [entry for entry in manifest.get("outputs", []) if entry.get("kind") == "store"]
    if outputs:
        print(f"  outputs: {', '.join(entry['path'] for entry in outputs)}")
    for entry in stores:
        print(f"  store:  {entry.get('dataset')} variant={entry.get('variant', '-')}")
    if results:
        print("  results:")
        for key, entry in results.items():
            value = entry.get("value") if "nonfinite" not in entry else entry["nonfinite"]
            print(f"    {key} = {value} {entry.get('unit', '')}".rstrip())
    for warning in run.get("warnings", []):
        print(f"  注意:   {warning}")
    for note in manifest.get("notes", []):
        print(f"  note:   [{note.get('at')} {note.get('by')}] {note.get('text')}")
    return 0


def cmd_diff(args: argparse.Namespace) -> int:
    project = load()
    report = lineage.diff(
        records.find_run(project, args.run_a), records.find_run(project, args.run_b)
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
        return 0
    a, b = report["runs"]
    print(f"A = {a}   B = {b}")
    for section in ("run", "script", "params", "inputs", "code"):
        rows = report[section]
        if not rows:
            continue
        print(f"\n[{section}]")
        print(
            _format_table(
                ["項目", "A", "B"],
                [[row["key"], _clip(str(row["a"]), 50), _clip(str(row["b"]), 50)] for row in rows],
            )
        )
    results = report["results"]
    if results:
        print("\n[results]")
        table = []
        for row in results:
            change = ""
            if row["same"]:
                change = "="
            elif "relative" in row:
                change = f"{row['relative']:+.2%}"
            elif "delta" in row:
                change = f"{row['delta']:+g}"
            elif not row["same"]:
                change = "変化"
            table.append([row["key"], _fmt(row["a"]), _fmt(row["b"]), row["unit"] or "", change])
        print(_format_table(["key", "A", "B", "単位", "変化"], table))
    if report["outputs"]:
        print("\n[outputs]（sha256 の先頭 12 桁）")
        print(
            _format_table(
                ["ファイル", "A", "B"],
                [
                    [row["key"], str(row["a"] or "-"), str(row["b"] or "-")]
                    for row in report["outputs"]
                ],
            )
        )
    sections = ("run", "script", "params", "inputs", "code", "results", "outputs")
    if not any(report[key] for key in sections):
        print("差はありません")
    return 0


def cmd_stale(args: argparse.Namespace) -> int:
    project = load()
    report = lineage.stale(project)
    if args.cited:
        report = [entry for entry in report if entry.cited]
    if args.json:
        print(json.dumps([entry.as_dict() for entry in report], ensure_ascii=False, indent=2))
        return 0
    stale_runs = [entry for entry in report if entry.stale]
    unknown = [entry for entry in report if not entry.stale and entry.unknown]
    edited = [entry for entry in report if entry.code_changed]
    if not report:
        print("古くなった run はありません")
        return 0
    if stale_runs:
        print("入力が変わった run:")
        for entry in stale_runs:
            mark = "（引用あり）" if entry.cited else ""
            print(f"  {entry.run_id} {entry.topic}{mark}")
            for reason in entry.reasons:
                print(f"      {reason}")
    if unknown:
        print("この計算機では入力を確かめられない run:")
        for entry in unknown:
            print(f"  {entry.run_id} {entry.topic}: {'; '.join(entry.unknown)}")
    if edited:
        print("記録後にスクリプトが変わった run:")
        print("  " + " ".join(entry.run_id for entry in edited))
    return 0


def cmd_data_list(args: argparse.Namespace) -> int:
    project = load()
    rows = []
    for alias, ref in resolve_all(project).items():
        row: dict[str, Any] = {"alias": alias, **project.data_aliases[alias]}
        if isinstance(ref, ObsopsError):
            row.update({"ok": False, "error": str(ref)})
        else:
            row.update({"path": str(ref.path), "fingerprint": ref.fingerprint, "ok": True})
        rows.append(row)
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    if not rows:
        print("別名はありません。obsops.toml の [data.<alias>] か obso data pin で作ります")
        return 0
    for row in rows:
        target = ", ".join(
            f"{key}={value}"
            for key, value in row.items()
            if key not in ("alias", "provider", "path", "fingerprint", "ok", "error")
        )
        print(f"{row['alias']} ({row['provider']}) {target}")
        if row["ok"]:
            print(f"    {row['path']}  [{str(row['fingerprint'])[-12:]}]")
        else:
            print(f"    解決できません: {row['error']}")
    return 0


def cmd_data_pin(args: argparse.Namespace) -> int:
    import tomlkit

    project = load()
    path = project.root / "obsops.toml"
    document = tomlkit.parse(path.read_text(encoding="utf-8"))
    data = document.get("data")
    if data is None:
        data = tomlkit.table(is_super_table=True)
        document["data"] = data
    table = data.get(args.alias)
    if table is None:
        table = tomlkit.table()
        data[args.alias] = table
    before = {key: str(value) for key, value in table.items()}
    for item in args.items:
        key, separator, value = item.partition("=")
        if not separator or not key:
            raise ObsopsError(f"key=value の形で書きます: {item!r}")
        if value == "":
            table.pop(key, None)
        else:
            table[key] = value
    validate_spec(args.alias, {key: str(value) for key, value in table.items()})
    path.write_text(tomlkit.dumps(document), encoding="utf-8", newline="\n")
    after = {key: str(value) for key, value in table.items()}
    changes = [
        f"{key}: {before.get(key, '-')} → {after.get(key, '-')}"
        for key in sorted(before.keys() | after.keys())
        if before.get(key) != after.get(key)
    ]
    print(f"[data.{args.alias}] {'; '.join(changes) or '変更なし'}")
    ref = resolve_all(Project(project.root), [args.alias])[args.alias]
    if isinstance(ref, ObsopsError):
        print(f"  注意: この計算機では解決できません: {ref}")
    else:
        print(f"  {ref.path}  [{ref.fingerprint[-12:]}]")
    if before and changes:
        print("  obso stale で影響を受ける run を確かめてください")
    return 0


def cmd_note(args: argparse.Namespace) -> int:
    project = load()
    run_dir = records.find_run(project, args.run_id)
    manifest = records.read_manifest(run_dir)
    manifest.setdefault("notes", []).append(
        {"at": records.now_iso(), "by": args.by, "text": args.text}
    )
    records.write_manifest(run_dir, manifest)
    print(f"{args.run_id} に note を足しました")
    return 0


def cmd_keep(args: argparse.Namespace) -> int:
    project = load()
    run_dir = records.find_run(project, args.run_id)
    manifest = records.read_manifest(run_dir)
    manifest["run"]["keep"] = not args.unset
    records.write_manifest(run_dir, manifest)
    print(f"{args.run_id}: keep = {not args.unset}")
    return 0


def cmd_sync(args: argparse.Namespace) -> int:
    project = load()
    rows = sync(project)
    if args.json:
        print(json.dumps([row.__dict__ for row in rows], ensure_ascii=False, indent=2))
        return 0
    if not rows:
        print("Slurm で実行中の run はありません")
        return 0
    print(
        _format_table(
            ["ID", "job", "Slurm", "状態", ""],
            [
                [row.run_id, row.job_id, row.slurm_state, row.status, "更新" if row.changed else ""]
                for row in rows
            ],
        )
    )
    return 0


def cmd_clean(args: argparse.Namespace) -> int:
    project = load()
    candidates = lineage.clean_candidates(project, args.older_than)
    scratch = lineage.scratch_dir(project)
    if not candidates and not (args.scratch and scratch.exists()):
        print(f"片付ける run はありません（{args.older_than:g} 日より古く、引用されていないもの）")
        return 0
    for info in candidates:
        run = info.manifest["run"]
        print(f"  {run['id']} {run['topic']} {run['status']}  {_clip(str(run['why']), 50)}")
    if args.scratch and scratch.exists():
        print(f"  {project.relative(scratch)}/")
    if not args.yes:
        print(f"{len(candidates)} 件。--yes を付けると削除します")
        return 0
    lineage.remove_runs(candidates)
    if args.scratch and scratch.exists():
        import shutil

        shutil.rmtree(scratch)
    print(f"{len(candidates)} 件を削除しました")
    return 0


def cmd_context(args: argparse.Namespace) -> int:
    project = load()
    manifests = [(run_dir, records.read_manifest(run_dir)) for run_dir in records.run_dirs(project)]
    manifests.sort(key=lambda item: str(item[1]["run"]["id"]))
    counts = Counter(str(manifest["run"]["status"]) for _, manifest in manifests)
    topics: dict[str, dict[str, Any]] = {}
    if project.analysis_dir.is_dir():
        # Directories such as _lib/ or __pycache__/ hold shared code, not topics.
        subdirs = (path for path in project.analysis_dir.iterdir() if path.is_dir())
        for directory in sorted(path for path in subdirs if TOPIC_RE.match(path.name)):
            readme = directory / "README.md"
            topics[directory.name] = {
                "readme": project.relative(readme) if readme.is_file() else None,
                "title": _first_heading(readme),
                "runs": 0,
                "latest": None,
            }
    for _run_dir, manifest in manifests:
        topic = topics.setdefault(
            str(manifest["run"]["topic"]),
            {"readme": None, "title": None, "runs": 0, "latest": None},
        )
        topic["runs"] += 1
        topic["latest"] = manifest["run"]["id"]
    payload: dict[str, Any] = {
        "project": project.name,
        "root": str(project.root),
        "status_counts": {status: counts.get(status, 0) for status in records.STATUSES},
        "topics": topics,
        "data": {
            alias: {key: value for key, value in spec.items()}
            for alias, spec in sorted(project.data_aliases.items())
        },
        "active": [
            _brief(project, run_dir, manifest)
            for run_dir, manifest in manifests
            if manifest["run"]["status"] in ("submitted", "running")
        ],
        "recent": [_brief(project, run_dir, manifest) for run_dir, manifest in manifests[-10:]],
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return 0
    print(f"project: {project.name}  ({project.root})")
    print("runs: " + ", ".join(f"{key} {value}" for key, value in payload["status_counts"].items()))
    if topics:
        print("topics:")
        for name, topic in topics.items():
            title = f"  {topic['title']}" if topic["title"] else ""
            print(f"  {name}: run {topic['runs']} 件, 最新 {topic['latest'] or '-'}{title}")
    if payload["data"]:
        print("data: " + ", ".join(payload["data"]))
    if payload["active"]:
        print("実行中:")
        for row in payload["active"]:
            print(f"  {row['id']} {row['status']} {_clip(row['label'], 60)}")
    if payload["recent"]:
        print("最近の run:")
        for row in payload["recent"][::-1]:
            print(f"  {row['id']} {row['status']:9} {row['scope']:5} {_clip(row['label'], 60)}")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    project = load()
    problems = 0

    def report(ok: bool | None, message: str) -> None:
        nonlocal problems
        mark = {True: "ok  ", False: "NG  ", None: "注意"}[ok]
        if ok is False:
            problems += 1
        print(f"[{mark}] {message}")

    report(True, f"obsops.toml: {project.root / 'obsops.toml'}")
    for label, path in (
        ("計算機の設定", user_config_path()),
        ("project の設定", project.local_path),
    ):
        state = "あり" if path.is_file() else "なし"
        report(True, f"{label}: {path}（{state}）")
    python = interpreter(project)
    try:
        completed = subprocess.run(
            [python, "-c", "import obsops; print(obsops.__version__)"],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if completed.returncode == 0:
            version = completed.stdout.strip()
            same = "" if version == __version__ else f"（CLI は {__version__}）"
            report(
                version == __version__ or None, f"解析用 Python {python}: obsops {version}{same}"
            )
        else:
            report(False, f"解析用 Python {python} で obsops を import できません")
    except OSError as error:
        report(False, f"解析用 Python {python} を起動できません: {error}")
    report(
        scaffold.has_gitignore_block(project.root) or None,
        ".gitignore の obsops 管理ブロック",
    )
    for alias, ref in resolve_all(project).items():
        if isinstance(ref, ObsopsError):
            report(None, f"data.{alias}: {ref}")
        else:
            report(True, f"data.{alias}: {ref.path}")
    seen: dict[str, str] = {}
    bad = 0
    for run_dir in records.run_dirs(project):
        try:
            manifest = records.read_manifest(run_dir)
            missing = [
                key for key in ("id", "topic", "why", "status") if key not in manifest["run"]
            ]
            if missing or manifest["run"]["id"] != run_dir.name:
                report(False, f"{project.relative(run_dir)}: manifest の [run] が不完全です")
                bad += 1
        except (ObsopsError, KeyError) as error:
            report(False, f"{project.relative(run_dir)}: {error}")
            bad += 1
            continue
        if run_dir.name in seen:
            report(
                False,
                f"run ID {run_dir.name} が重複: {seen[run_dir.name]}, {project.relative(run_dir)}",
            )
            bad += 1
        seen[run_dir.name] = project.relative(run_dir)
    if not bad:
        report(True, f"run {len(seen)} 件の manifest")
    if project.analysis_dir.is_dir():
        scripts = sorted(path for path in project.analysis_dir.rglob("*.py") if path.is_file())
        flagged = 0
        for path in scripts:
            findings = scan_file(path)
            if findings:
                flagged += 1
                lines = ", ".join(str(finding.line) for finding in findings)
                report(
                    None, f"{project.relative(path)}: 入力を直接のパスで読んでいます（行 {lines}）"
                )
        if not flagged:
            report(True, f"analysis/ のスクリプト {len(scripts)} 件に直接のパスはありません")
    for topic_dir in project.results_dir.iterdir() if project.results_dir.is_dir() else []:
        if topic_dir.is_dir() and topic_dir.name != "_scratch":
            try:
                validate_topic(topic_dir.name)
            except ObsopsError as error:
                report(None, str(error))
    return 1 if problems else 0


# ---------------------------------------------------------------------------
# text helpers


def _width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(char) in "WF" else 1 for char in text)


def _clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    if _width(text) <= limit:
        return text
    out = ""
    for char in text:
        if _width(out + char) > limit - 1:
            break
        out += char
    return out + "…"


def _format_table(headers: list[str], rows: list[list[str]]) -> str:
    columns = list(zip(headers, *rows, strict=False))
    widths = [max(_width(str(cell)) for cell in column) for column in columns]

    def line(cells: list[str]) -> str:
        return "  ".join(
            str(cell) + " " * (width - _width(str(cell)))
            for cell, width in zip(cells, widths, strict=False)
        ).rstrip()

    return "\n".join([line(headers), *(line(row) for row in rows)])


def _fmt(value: Any) -> str:
    if isinstance(value, float):
        return f"{value:.6g}"
    return _clip(str(value), 30)


def _first_heading(path: Path) -> str | None:
    if not path.is_file():
        return None
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("#"):
            return line.lstrip("#").strip()
    return None


if __name__ == "__main__":
    sys.exit(main())
