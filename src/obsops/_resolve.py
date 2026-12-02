"""Child process for ``providers.resolve_all``: ``python -m obsops._resolve ROOT ALIAS...``.

Prints one JSON object mapping each alias to its resolution or its error.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from obsops.project import ObsopsError, Project
from obsops.providers import resolve


def main(argv: list[str]) -> int:
    if not argv:
        print("usage: python -m obsops._resolve ROOT ALIAS...", file=sys.stderr)
        return 2
    project = Project(Path(argv[0]).resolve())
    out: dict[str, dict[str, Any]] = {}
    for alias in argv[1:]:
        try:
            ref = resolve(project, alias)
            out[alias] = {
                "ok": True,
                "provider": ref.provider,
                "path": str(ref.path),
                "fingerprint": ref.fingerprint,
                "spec": ref.spec,
            }
        except ObsopsError as error:
            out[alias] = {"ok": False, "error": str(error)}
    print(json.dumps(out))  # ASCII only, whatever the console encoding
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
