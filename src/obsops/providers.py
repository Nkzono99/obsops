"""Resolve an input alias from ``obsops.toml`` to a location and a fingerprint."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from obsops.fingerprint import fingerprint_path, sha256_file
from obsops.project import ObsopsError, Project, interpreter

REQUIRED_KEYS: dict[str, tuple[str, ...]] = {
    "sopran": ("dataset",),
    "run": ("run", "file"),
    "file": ("path",),
}
# Providers that import an analysis library and so resolve with the analysis Python.
LIBRARY_PROVIDERS = frozenset({"sopran"})
# Files that identify the content of a sopran dataset, in order of preference.
_SOPRAN_IDENTITY_FILES = ("catalog.parquet", "dataset.json", "run.json")


@dataclass(frozen=True)
class DataRef:
    """A resolved input. Usable wherever a path is accepted (``os.fspath``)."""

    alias: str
    provider: str
    path: Path
    fingerprint: str
    spec: dict[str, str] = field(default_factory=dict)

    def __fspath__(self) -> str:
        return str(self.path)

    def record(self) -> dict[str, str]:
        """The ``[[inputs]]`` entry written to the manifest."""
        return {
            "alias": self.alias,
            "provider": self.provider,
            **self.spec,
            "fingerprint": self.fingerprint,
        }


def validate_spec(alias: str, spec: dict[str, Any]) -> str:
    provider = spec.get("provider")
    if provider not in REQUIRED_KEYS:
        known = ", ".join(REQUIRED_KEYS)
        raise ObsopsError(f"[data.{alias}] の provider は {known} のどれかです: {provider!r}")
    missing = [key for key in REQUIRED_KEYS[provider] if not spec.get(key)]
    if missing:
        raise ObsopsError(f"[data.{alias}]（{provider}）に {', '.join(missing)} が要ります")
    return str(provider)


def resolve(project: Project, alias: str) -> DataRef:
    aliases = project.data_aliases
    if alias not in aliases:
        known = ", ".join(sorted(aliases)) or "なし"
        raise ObsopsError(f"入力の別名 {alias!r} は obsops.toml にありません（定義済み: {known}）")
    spec = aliases[alias]
    provider = validate_spec(alias, spec)
    path, fingerprint = _RESOLVERS[provider](project, alias, spec)
    recorded = {key: str(value) for key, value in spec.items() if key != "provider"}
    return DataRef(alias, provider, path, fingerprint, recorded)


def resolve_all(
    project: Project, aliases: list[str] | None = None
) -> dict[str, DataRef | ObsopsError]:
    """Resolve aliases as the analysis scripts would.

    Providers backed by an analysis library (sopran) are resolved with the analysis Python,
    in a child process when the CLI runs under another one, so that the CLI sees the same
    library version and Store as the scripts. The others are resolved here.
    """
    names = sorted(project.data_aliases) if aliases is None else list(aliases)
    python = interpreter(project)
    here = _same_python(python)
    results: dict[str, DataRef | ObsopsError] = {}
    delegated: list[str] = []
    for alias in names:
        spec = project.data_aliases.get(alias, {})
        if spec.get("provider") in LIBRARY_PROVIDERS and not here:
            delegated.append(alias)
            continue
        try:
            results[alias] = resolve(project, alias)
        except ObsopsError as error:
            results[alias] = error
    if delegated:
        results.update(_resolve_with(python, project, delegated))
    return {alias: results[alias] for alias in names}


def _same_python(python: str) -> bool:
    # Compare without following links: a venv's python links to the base interpreter.
    def normal(path: str) -> str:
        return os.path.normcase(os.path.abspath(path))

    return normal(python) == normal(sys.executable)


def _resolve_with(
    python: str, project: Project, aliases: list[str]
) -> dict[str, DataRef | ObsopsError]:
    command = [python, "-m", "obsops._resolve", str(project.root), *aliases]
    try:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.SubprocessError) as error:
        failure = ObsopsError(f"解析用の Python（{python}）で別名を解決できません: {error}")
        return dict.fromkeys(aliases, failure)
    if completed.returncode != 0:
        lines = completed.stderr.strip().splitlines()
        reason = lines[-1] if lines else f"終了コード {completed.returncode}"
        failure = ObsopsError(f"解析用の Python（{python}）で別名を解決できません: {reason}")
        return dict.fromkeys(aliases, failure)
    results: dict[str, DataRef | ObsopsError] = {}
    for alias, entry in json.loads(completed.stdout).items():
        if entry["ok"]:
            results[alias] = DataRef(
                alias, entry["provider"], Path(entry["path"]), entry["fingerprint"], entry["spec"]
            )
        else:
            results[alias] = ObsopsError(entry["error"])
    return results


def sopran_data_root(project: Project) -> str | None:
    """Store root from ``.obsops/local.toml`` ``[sopran] data_root``; None lets sopran decide."""
    root = project.local.get("sopran", {}).get("data_root")
    return str(root) if root else None


def _resolve_file(project: Project, alias: str, spec: dict[str, Any]) -> tuple[Path, str]:
    root_name = spec.get("root")
    if root_name is None:
        base = project.root
    else:
        roots = project.local.get("roots", {})
        if root_name not in roots:
            raise ObsopsError(
                f"[data.{alias}] の root {root_name!r} を "
                f"{project.relative(project.local_path)} の [roots] に書いてください"
            )
        base = Path(roots[root_name])
    path = base / str(spec["path"])
    if not path.exists():
        raise ObsopsError(f"[data.{alias}] の指す先がありません: {path}")
    return path, fingerprint_path(path, project.state_dir / "fingerprints.json")


def _resolve_run(project: Project, alias: str, spec: dict[str, Any]) -> tuple[Path, str]:
    from obsops.records import find_run

    path = find_run(project, str(spec["run"])) / "out" / str(spec["file"])
    if not path.is_file():
        raise ObsopsError(f"[data.{alias}] の指すファイルがありません: {path}")
    return path, "sha256:" + sha256_file(path)


def _resolve_sopran(project: Project, alias: str, spec: dict[str, Any]) -> tuple[Path, str]:
    try:
        from sopran.core.store import Store
    except ImportError:
        raise ObsopsError(
            f"[data.{alias}] は sopran を使います。この Python 環境に sopran を入れてください"
        ) from None
    store = Store(root=sopran_data_root(project))
    dataset = str(spec["dataset"])
    variant = spec.get("variant")
    layer = spec.get("layer")
    if layer is not None:
        root = Path(store.dataset_path(dataset, layer=str(layer), variant_id=variant))
    else:
        try:
            root = Path(store.dataset(dataset, variant_id=variant).root)
        except LookupError as error:
            raise ObsopsError(f"[data.{alias}]: {error}") from None
    if not root.is_dir():
        raise ObsopsError(f"[data.{alias}] の dataset が Store にありません: {root}")
    for name in _SOPRAN_IDENTITY_FILES:
        if (root / name).is_file():
            return root, f"{name}:sha256:{sha256_file(root / name)}"
    raise ObsopsError(
        f"[data.{alias}] の内容を識別するファイル"
        f"（{', '.join(_SOPRAN_IDENTITY_FILES)}）が {root} にありません"
    )


_RESOLVERS: dict[str, Callable[[Project, str, dict[str, Any]], tuple[Path, str]]] = {
    "file": _resolve_file,
    "run": _resolve_run,
    "sopran": _resolve_sopran,
}
