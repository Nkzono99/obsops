"""Run records: run IDs, discovery, and ``manifest.toml`` reading and writing."""

from __future__ import annotations

import json
import os
import re
import tomllib
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

from obsops.project import SCRATCH, ObsopsError, Project

RUN_ID_RE = re.compile(r"^R(\d{8})-(\d{4})$")
MANIFEST = "manifest.toml"
RESULTS = "results.json"
SESSION = "session.json"
STATUSES = ("submitted", "running", "completed", "failed", "cancelled")
TERMINAL = frozenset({"completed", "failed", "cancelled"})
SCOPES = ("quick", "full")


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def run_dirs(project: Project) -> Iterator[Path]:
    """Every ``results/<topic>/<run_id>/`` that holds a manifest."""
    if not project.results_dir.is_dir():
        return
    for manifest in sorted(project.results_dir.glob(f"*/R*/{MANIFEST}")):
        run_dir = manifest.parent
        if RUN_ID_RE.match(run_dir.name) and run_dir.parent.name != SCRATCH:
            yield run_dir


def find_run(project: Project, run_id: str) -> Path:
    if not RUN_ID_RE.match(run_id):
        raise ObsopsError(f"run ID の形式は RYYYYMMDD-NNNN です: {run_id!r}")
    matches = [path for path in run_dirs(project) if path.name == run_id]
    if not matches:
        raise ObsopsError(f"run {run_id} が見つかりません")
    if len(matches) > 1:
        listed = ", ".join(project.relative(path) for path in matches)
        raise ObsopsError(f"run {run_id} が複数あります: {listed}")
    return matches[0]


def allocate_run_dir(project: Project, topic: str, now: datetime | None = None) -> Path:
    """Reserve the next run ID of the day and create its directory.

    IDs are reserved with an exclusively created marker under ``.obsops/ids/`` so that
    concurrent ``obso run`` calls in different topics never share an ID.
    """
    day = (now or datetime.now()).strftime("%Y%m%d")
    markers = project.state_dir / "ids"
    markers.mkdir(parents=True, exist_ok=True)
    used = [path.name for path in run_dirs(project)] + [path.name for path in markers.iterdir()]
    numbers = [
        int(m.group(2)) for name in used if (m := RUN_ID_RE.match(name)) and m.group(1) == day
    ]
    number = max(numbers, default=0) + 1
    while True:
        if number > 9999:
            raise ObsopsError(f"{day} の run ID を使い切りました")
        run_id = f"R{day}-{number:04d}"
        try:
            os.close(os.open(markers / run_id, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            break
        except FileExistsError:
            number += 1
    run_dir = project.results_dir / topic / run_id
    (run_dir / "out").mkdir(parents=True)
    (run_dir / "log").mkdir()
    return run_dir


def read_manifest(run_dir: Path) -> dict[str, Any]:
    path = run_dir / MANIFEST
    try:
        with path.open("rb") as handle:
            return tomllib.load(handle)
    except tomllib.TOMLDecodeError as error:
        raise ObsopsError(f"{path} を TOML として読めません: {error}") from None


def write_manifest(run_dir: Path, manifest: dict[str, Any]) -> None:
    import tomlkit

    path = run_dir / MANIFEST
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    temporary.write_text(tomlkit.dumps(_without_none(manifest)), encoding="utf-8", newline="\n")
    os.replace(temporary, path)


def read_results(run_dir: Path) -> dict[str, dict[str, Any]]:
    path = run_dir / "out" / RESULTS
    if not path.is_file():
        return {}
    loaded = json.loads(path.read_text(encoding="utf-8"))
    return loaded if isinstance(loaded, dict) else {}


def elapsed_seconds(manifest: dict[str, Any]) -> float | None:
    attempts = manifest.get("job", {}).get("attempts", [])
    if not attempts:
        return None
    started = attempts[-1].get("started_at")
    finished = attempts[-1].get("finished_at")
    if not started:
        return None
    end = datetime.fromisoformat(finished) if finished else datetime.now().astimezone()
    return (end - datetime.fromisoformat(started)).total_seconds()


def _without_none(value: Any) -> Any:
    """TOML has no null: drop keys whose value is None."""
    if isinstance(value, dict):
        return {key: _without_none(item) for key, item in value.items() if item is not None}
    if isinstance(value, list | tuple):
        return [_without_none(item) for item in value]
    return value
