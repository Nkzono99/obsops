from __future__ import annotations

import sys
import textwrap
from collections.abc import Callable
from pathlib import Path

import pytest

from obsops import cli


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An initialised project whose scripts run with this interpreter."""
    # Keep the real user config of the machine out of the tests.
    monkeypatch.setenv("OBSOPS_CONFIG", str(tmp_path / "user-config.toml"))
    root = tmp_path / "proj"
    assert cli.main(["init", str(root), "--no-git", "--name", "demo"]) == 0
    (root / ".obsops" / "local.toml").write_text(
        textwrap.dedent(
            f"""
            [python]
            executable = {str(Path(sys.executable)).__repr__().replace("'", '"')}

            [roots]
            ext = {str(tmp_path / "external").__repr__().replace("'", '"')}
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "external").mkdir()
    (tmp_path / "external" / "table.csv").write_text("x\n1\n2\n3\n", encoding="utf-8")
    monkeypatch.chdir(root)
    for name in ("OBSOPS_RUN_DIR", "OBSOPS_SCOPE", "OBSOPS_SET"):
        monkeypatch.delenv(name, raising=False)
    return root


@pytest.fixture
def write() -> Callable[[Path, str], Path]:
    def _write(path: Path, text: str) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text).lstrip(), encoding="utf-8")
        return path

    return _write
