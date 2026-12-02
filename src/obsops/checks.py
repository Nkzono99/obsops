"""Static checks of analysis scripts: inputs read by path instead of through an alias.

Data whose content can change under the same name (variants that people name and rebuild)
must be read with ``obsops.data()`` so that runs record a fingerprint and ``obso stale``
can tell when a conclusion rests on old data. These checks look for string literals that
bypass that: absolute paths, and paths into a Store's ``variants/``. Comments and docstrings
are not checked.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path

_ABSOLUTE = re.compile(r"^(?:[A-Za-z]:[\\/]|/[^/\s]+/|~[\\/])")
_VARIANTS = re.compile(r"(?:^|[\\/])variants(?:[\\/]|$)")


@dataclass(frozen=True)
class Finding:
    path: Path
    line: int
    column: int
    text: str
    kind: str  # "absolute" | "variants"

    def message(self, shown: str) -> str:
        if self.kind == "variants":
            return (
                f"{shown}:{self.line}: Store の variant をパス {self.text!r} で読んでいます。"
                "obsops.toml の別名にして obsops.data() で引いてください"
            )
        return (
            f"{shown}:{self.line}: 絶対パス {self.text!r} を書いています。"
            "入力は obsops.data() で引き、計算機ごとの場所は .obsops/local.toml に置いてください"
        )


def scan_file(path: Path) -> list[Finding]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"), filename=str(path))
    except SyntaxError:
        return []
    docstrings = _docstring_nodes(tree)
    findings = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
            continue
        if id(node) in docstrings:
            continue
        text = node.value.strip()
        if _VARIANTS.search(text):
            findings.append(Finding(path, node.lineno, node.col_offset, text, "variants"))
        elif _ABSOLUTE.match(text):
            findings.append(Finding(path, node.lineno, node.col_offset, text, "absolute"))
    return sorted(findings, key=lambda finding: (finding.line, finding.column))


def scan_script(script: Path) -> list[Finding]:
    """The script and the other modules beside it (helpers of the same topic)."""
    files = [
        script,
        *sorted(p for p in script.parent.glob("*.py") if p.resolve() != script.resolve()),
    ]
    return [finding for path in files for finding in scan_file(path)]


def _docstring_nodes(tree: ast.AST) -> set[int]:
    nodes: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                nodes.add(id(body[0].value))
    return nodes
