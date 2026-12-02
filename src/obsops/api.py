"""Functions that analysis scripts call.

Under ``obso run`` they write into the run directory and report parameters and inputs
back to the runner through ``session.json``. When the script is started directly
(``python analysis/<topic>/x.py``) they write into ``results/_scratch/<topic>/`` and no
manifest is made.
"""

from __future__ import annotations

import json
import math
import os
import sys
from pathlib import Path
from typing import Any, TypeVar

from obsops.fingerprint import write_json_atomic
from obsops.project import SCRATCH, ObsopsError, Project, load
from obsops.providers import DataRef, resolve
from obsops.records import RESULTS, SCOPES, SESSION

ENV_RUN_DIR = "OBSOPS_RUN_DIR"
ENV_SCOPE = "OBSOPS_SCOPE"
ENV_SET = "OBSOPS_SET"

T = TypeVar("T")


class _Session:
    def __init__(self) -> None:
        run_dir = os.environ.get(ENV_RUN_DIR)
        self.run_dir: Path | None
        if run_dir:
            self.run_dir = Path(run_dir)
            self.project: Project = load(self.run_dir)
            self.out_dir = self.run_dir / "out"
        else:
            self.run_dir = None
            script = Path(sys.argv[0]).resolve() if sys.argv and sys.argv[0] else None
            is_script = script is not None and script.is_file()
            self.project = load(script.parent if script is not None and is_script else None)
            topic = "misc"
            if script is not None and is_script:
                try:
                    topic = self.project.topic_for(script)
                except ObsopsError:
                    pass
            self.out_dir = self.project.results_dir / SCRATCH / topic
        self.scope = os.environ.get(ENV_SCOPE, "full")
        if self.scope not in SCOPES:
            raise ObsopsError(f"scope は {' / '.join(SCOPES)} のどちらかです: {self.scope!r}")
        self.overrides: dict[str, Any] = json.loads(os.environ.get(ENV_SET, "{}"))
        self.state: dict[str, Any] = {
            "params": {},
            "inputs": [],
            "store_outputs": [],
            "scope_queried": False,
        }
        self.results: dict[str, dict[str, Any]] = {}
        self.refs: dict[str, DataRef] = {}

    def save(self) -> None:
        if self.run_dir is not None:
            write_json_atomic(self.run_dir / SESSION, self.state)


_session: _Session | None = None


def _current() -> _Session:
    global _session
    if _session is None:
        _session = _Session()
    return _session


def run_id() -> str | None:
    """ID of the run being recorded, or None when the script was started directly."""
    run_dir = _current().run_dir
    return run_dir.name if run_dir is not None else None


def scope() -> str:
    """``"quick"`` (a subset, to check the script) or ``"full"`` (the whole target)."""
    session = _current()
    if not session.state["scope_queried"]:
        session.state["scope_queried"] = True
        session.save()
    return session.scope


def param(name: str, default: T, *, unit: str | None = None) -> T:
    """A parameter of the analysis. ``obso run --set name=value`` replaces the default."""
    session = _current()
    value: Any = default
    if name in session.overrides:
        value = _coerce(name, session.overrides[name], default)
    session.state["params"][name] = {"value": value, "unit": unit}
    session.save()
    return value  # type: ignore[no-any-return]


def data(alias: str) -> DataRef:
    """Resolve an input alias from ``obsops.toml`` and record that it was read."""
    session = _current()
    if alias not in session.refs:
        ref = resolve(session.project, alias)
        session.refs[alias] = ref
        session.state["inputs"].append(ref.record())
        session.save()
    return session.refs[alias]


def out(name: str) -> Path:
    """Path of an output file inside the run's ``out/`` directory."""
    session = _current()
    path = session.out_dir / name
    if not path.resolve().is_relative_to(session.out_dir.resolve()):
        raise ObsopsError(f"出力は out/ の中に置きます: {name!r}")
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def result(key: str, value: Any, *, unit: str | None = None) -> None:
    """Record a number (or short value) that figures and papers will quote."""
    session = _current()
    entry: dict[str, Any] = {"value": _plain(value)}
    if isinstance(entry["value"], float) and not math.isfinite(entry["value"]):
        # JSON has no NaN or infinity: keep which one it was, apart from a missing value.
        entry = {"value": None, "nonfinite": repr(entry["value"])}
    if unit is not None:
        entry["unit"] = unit
    session.results[key] = entry
    session.out_dir.mkdir(parents=True, exist_ok=True)
    write_json_atomic(session.out_dir / RESULTS, session.results)
    session.save()  # tells the runner that the script used the API


def store_output(
    dataset: str,
    *,
    variant: str | None = None,
    layer: str | None = None,
    provider: str = "sopran",
) -> None:
    """Record a heavy output that was written to a data store instead of ``out/``."""
    session = _current()
    reference = {"provider": provider, "dataset": dataset, "variant": variant, "layer": layer}
    session.state["store_outputs"].append(
        {key: value for key, value in reference.items() if value is not None}
    )
    session.save()


def _coerce(name: str, value: Any, default: Any) -> Any:
    """Bring a ``--set`` value to the type of the default."""
    mismatch = ObsopsError(
        f"--set {name}={value!r} は既定値 {default!r}（{type(default).__name__}）と型が合いません"
    )
    if default is None:
        return value
    if isinstance(default, bool):
        if isinstance(value, bool):
            return value
        raise mismatch
    if isinstance(value, bool):
        raise mismatch
    if isinstance(default, int):
        if isinstance(value, int):
            return value
        if isinstance(value, float) and value.is_integer():
            return int(value)
        raise mismatch
    if isinstance(default, float):
        if isinstance(value, int | float):
            return float(value)
        raise mismatch
    if isinstance(default, str):
        return value if isinstance(value, str) else str(value)
    if isinstance(value, type(default)):
        return value
    raise mismatch


def _plain(value: Any) -> Any:
    """Convert numpy scalars and arrays to JSON types."""
    if hasattr(value, "tolist") and callable(value.tolist):
        return value.tolist()
    if isinstance(value, tuple):
        return list(value)
    return value
