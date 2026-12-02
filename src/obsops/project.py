"""Project discovery and configuration (``obsops.toml`` and ``.obsops/local.toml``)."""

from __future__ import annotations

import os
import re
import sys
import tomllib
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any

MARKER = "obsops.toml"
SCRATCH = "_scratch"
TOPIC_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")


class ObsopsError(Exception):
    """An error to show to the user without a traceback."""


@dataclass(frozen=True)
class Project:
    root: Path

    @cached_property
    def config(self) -> dict[str, Any]:
        return _read_toml(self.root / MARKER)

    @cached_property
    def project_local(self) -> dict[str, Any]:
        """``.obsops/local.toml`` alone."""
        path = self.local_path
        return _read_toml(path) if path.is_file() else {}

    @cached_property
    def local(self) -> dict[str, Any]:
        """Machine-specific settings: absolute roots, interpreter, Store, queue names.

        The user config (defaults for every project on this machine) is read first and
        ``.obsops/local.toml`` overrides it key by key within each table.
        """
        path = user_config_path()
        merged: dict[str, Any] = {}
        sources = [_read_toml(path) if path.is_file() else {}, self.project_local]
        for source in sources:
            for key, value in source.items():
                if isinstance(value, dict) and isinstance(merged.get(key), dict):
                    merged[key] = {**merged[key], **value}
                else:
                    merged[key] = value
        return merged

    @property
    def name(self) -> str:
        return str(self.config.get("project", {}).get("name", self.root.name))

    @property
    def state_dir(self) -> Path:
        return self.root / ".obsops"

    @property
    def local_path(self) -> Path:
        return self.state_dir / "local.toml"

    @property
    def analysis_dir(self) -> Path:
        return self.root / "analysis"

    @property
    def results_dir(self) -> Path:
        return self.root / "results"

    @property
    def data_aliases(self) -> dict[str, dict[str, Any]]:
        data = self.config.get("data", {})
        return {str(alias): dict(spec) for alias, spec in data.items()}

    @property
    def tracked_packages(self) -> tuple[str, ...]:
        packages = self.config.get("project", {}).get("track_packages", ())
        return tuple(str(name) for name in packages)

    def relative(self, path: Path) -> str:
        """Path relative to the project root, with forward slashes."""
        try:
            return path.resolve().relative_to(self.root).as_posix()
        except ValueError:
            raise ObsopsError(f"{path} は project（{self.root}）の外にあります") from None

    def topic_for(self, script: Path) -> str:
        """Topic of ``analysis/<topic>/.../script.py``."""
        parts = Path(self.relative(script)).parts
        if len(parts) >= 3 and parts[0] == "analysis":
            return validate_topic(parts[1])
        raise ObsopsError(
            f"{script} から topic を決められません。"
            "analysis/<topic>/ に置くか、--topic で指定してください"
        )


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


def user_config_path() -> Path:
    """Settings shared by every project of this user on this machine.

    ``OBSOPS_CONFIG`` names the file; otherwise ``%APPDATA%\\obsops\\config.toml`` on Windows
    and ``$XDG_CONFIG_HOME/obsops/config.toml`` (``~/.config/obsops/config.toml``) elsewhere.
    """
    explicit = os.environ.get("OBSOPS_CONFIG")
    if explicit:
        return Path(explicit)
    if os.name == "nt" and os.environ.get("APPDATA"):
        return Path(os.environ["APPDATA"]) / "obsops" / "config.toml"
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "obsops" / "config.toml"


def validate_topic(topic: str) -> str:
    if not TOPIC_RE.match(topic):
        raise ObsopsError(f"topic 名は小文字の英数字とハイフンで書きます: {topic!r}")
    return topic


def find_root(start: Path | None = None) -> Path | None:
    here = (start or Path.cwd()).resolve()
    for directory in (here, *here.parents):
        if (directory / MARKER).is_file():
            return directory
    return None


def load(start: Path | None = None) -> Project:
    root = find_root(start)
    if root is None:
        raise ObsopsError(
            f"{MARKER} が見つかりません（{(start or Path.cwd()).resolve()} から上を探しました）"
        )
    return Project(root)


def _read_toml(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as handle:
            return tomllib.load(handle)
    except tomllib.TOMLDecodeError as error:
        raise ObsopsError(f"{path} を TOML として読めません: {error}") from None
