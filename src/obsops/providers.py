"""Resolve an input alias from ``obsops.toml`` to a location and a fingerprint."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from obsops.fingerprint import fingerprint_path, sha256_file
from obsops.project import ObsopsError, Project

REQUIRED_KEYS: dict[str, tuple[str, ...]] = {
    "sopran": ("dataset",),
    "run": ("run", "file"),
    "file": ("path",),
}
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
