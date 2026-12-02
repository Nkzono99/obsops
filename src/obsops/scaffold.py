"""``obso init``: create the files of a new project."""

from __future__ import annotations

import json
import subprocess
from importlib import resources
from pathlib import Path
from string import Template

from obsops.project import MARKER, ObsopsError

GITIGNORE_BEGIN = "# >>> obsops managed"
GITIGNORE_END = "# <<< obsops managed"


def template(template_name: str, /, **values: str) -> str:
    text = (
        resources.files("obsops").joinpath("templates", template_name).read_text(encoding="utf-8")
    )
    return Template(text).safe_substitute(values)


def init(root: Path, *, name: str | None, description: str, git: bool) -> list[Path]:
    root = root.resolve()
    if (root / MARKER).exists():
        raise ObsopsError(f"{root} はすでに obsops project です")
    name = name or root.name
    description = description or f"{name} の観測データ解析"
    values = {
        "name": name,
        "description": description,
        # TOML basic strings accept JSON string escapes
        "name_toml": json.dumps(name, ensure_ascii=False),
        "description_toml": json.dumps(description, ensure_ascii=False),
    }
    files = {
        MARKER: template("obsops.toml.tmpl", **values),
        "AGENTS.md": template("AGENTS.md", **values),
        "CLAUDE.md": "@AGENTS.md\n",
        "LOG.md": f"# {name} の作業記録\n\n`## YYYY-MM-DD` の見出しで追記します。\n",
        "analysis/README.md": template("analysis_README.md", **values),
        ".obsops/local.toml": template("local.toml.tmpl"),
    }
    created: list[Path] = []
    for relative, text in files.items():
        path = root / relative
        if path.exists():
            continue  # keep what an existing directory already has
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        created.append(path)
    for directory in ("notes", "results"):
        (root / directory).mkdir(parents=True, exist_ok=True)
    gitignore = root / ".gitignore"
    if write_gitignore_block(gitignore):
        created.append(gitignore)
    if git and not (root / ".git").exists() and _inside_git(root) is False:
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=root, check=False)
    return created


def write_gitignore_block(path: Path) -> bool:
    """Add or replace the managed block of ``.gitignore``; return True if it changed."""
    block = template("gitignore").strip("\n")
    existing = path.read_text(encoding="utf-8") if path.is_file() else ""
    if GITIGNORE_BEGIN in existing and GITIGNORE_END in existing:
        head, rest = existing.split(GITIGNORE_BEGIN, 1)
        tail = rest.split(GITIGNORE_END, 1)[1]
        updated = head + block + tail
    else:
        separator = "\n" if existing and not existing.endswith("\n") else ""
        updated = existing + separator + ("\n" if existing else "") + block + "\n"
    if updated == existing:
        return False
    path.write_text(updated, encoding="utf-8", newline="\n")
    return True


def has_gitignore_block(root: Path) -> bool:
    path = root / ".gitignore"
    return path.is_file() and GITIGNORE_BEGIN in path.read_text(encoding="utf-8")


def _inside_git(root: Path) -> bool | None:
    try:
        completed = subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree"],
            cwd=root,
            capture_output=True,
            text=True,
        )
    except OSError:
        return None
    return completed.returncode == 0
