"""Entry point that a Slurm job runs: ``python -m obsops.job results/<topic>/<run_id>``.

It records the code as found when the job starts (which can differ from submission),
runs the script and completes the manifest.
"""

from __future__ import annotations

import signal
import sys
from pathlib import Path
from types import FrameType

from obsops.project import ObsopsError, load
from obsops.records import read_manifest
from obsops.runner import code_provenance, launch


def _interrupt(signum: int, frame: FrameType | None) -> None:
    # scancel and time limits send SIGTERM: record the run as cancelled.
    raise KeyboardInterrupt


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: python -m obsops.job RUN_DIR", file=sys.stderr)
        return 2
    signal.signal(signal.SIGTERM, _interrupt)
    try:
        run_dir = Path(args[0]).resolve()
        project = load(run_dir)
        manifest = read_manifest(run_dir)
        script = project.root / manifest["command"]["script"]
        manifest["code"] = code_provenance(project, script, sys.executable)
        outcome = launch(project, run_dir, manifest, python=sys.executable, tee=False)
    except ObsopsError as error:
        print(f"obsops: {error}", file=sys.stderr)
        return 1
    for warning in outcome.warnings:
        print(f"obsops: {warning}", file=sys.stderr)
    return outcome.exit_code


if __name__ == "__main__":
    sys.exit(main())
