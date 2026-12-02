"""``obso sync``: bring the manifests of Slurm runs up to date with the scheduler."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from obsops.project import Project
from obsops.records import TERMINAL, now_iso, read_manifest, run_dirs, write_manifest

_TO_STATUS = {
    "PENDING": "submitted",
    "CONFIGURING": "running",
    "RUNNING": "running",
    "COMPLETING": "running",
    "SUSPENDED": "running",
    "COMPLETED": "completed",
    "CANCELLED": "cancelled",
    "FAILED": "failed",
    "TIMEOUT": "failed",
    "NODE_FAIL": "failed",
    "OUT_OF_MEMORY": "failed",
    "BOOT_FAIL": "failed",
    "DEADLINE": "failed",
    "PREEMPTED": "failed",
    "GONE": "failed",  # no longer known to squeue, and sacct was not available
}


@dataclass(frozen=True)
class SyncRow:
    run_id: str
    job_id: str
    slurm_state: str
    status: str
    changed: bool


def sync(project: Project) -> list[SyncRow]:
    active: dict[str, Path] = {}
    for run_dir in run_dirs(project):
        manifest = read_manifest(run_dir)
        attempts = manifest.get("job", {}).get("attempts", [])
        if (
            manifest.get("job", {}).get("backend") == "slurm"
            and manifest["run"]["status"] not in TERMINAL
            and attempts
            and attempts[-1].get("job_id")
        ):
            active[str(attempts[-1]["job_id"])] = run_dir
    if not active:
        return []

    slurm = project.local.get("slurm", {})
    states = _sacct(slurm, list(active)) or _squeue(slurm, list(active))
    rows: list[SyncRow] = []
    for job_id, run_dir in active.items():
        state, end = states.get(job_id, ("UNKNOWN", None))
        # Read again: the job may have completed its own manifest in the meantime.
        manifest = read_manifest(run_dir)
        status = manifest["run"]["status"]
        target = _TO_STATUS.get(state)
        changed = False
        if target in TERMINAL and status not in TERMINAL:
            # The job ends by writing its own manifest; it did not get that far.
            final = "failed" if target == "completed" else target
            attempt: dict[str, Any] = manifest["job"]["attempts"][-1]
            attempt["slurm_state"] = state
            attempt.setdefault("finished_at", end or now_iso())
            manifest["run"]["status"] = final
            warnings = list(manifest["run"].get("warnings", []))
            warnings.append(f"Slurm の状態 {state} を obso sync が反映（manifest は未確定だった）")
            manifest["run"]["warnings"] = warnings
            write_manifest(run_dir, manifest)
            status, changed = final, True
        rows.append(SyncRow(run_dir.name, job_id, state, status, changed))
    return rows


def _sacct(slurm: dict[str, Any], job_ids: list[str]) -> dict[str, tuple[str, str | None]]:
    command = [
        str(slurm.get("sacct", "sacct")),
        "-n",
        "-P",
        "-X",
        "-o",
        "JobID,State,End",
        "-j",
        ",".join(job_ids),
    ]
    output = _call(command)
    if output is None:
        return {}
    states: dict[str, tuple[str, str | None]] = {}
    for line in output.splitlines():
        fields = line.split("|")
        if len(fields) < 3:
            continue
        job_id = fields[0].split("_")[0].split(".")[0]
        state = fields[1].split()[0] if fields[1].strip() else "UNKNOWN"
        end = fields[2] if fields[2] not in ("", "Unknown", "None") else None
        states[job_id] = (state, end)
    return states


def _squeue(slurm: dict[str, Any], job_ids: list[str]) -> dict[str, tuple[str, str | None]]:
    command = [str(slurm.get("squeue", "squeue")), "-h", "-o", "%i %T", "-j", ",".join(job_ids)]
    output = _call(command)
    if output is None:
        return {}
    states: dict[str, tuple[str, str | None]] = {job_id: ("GONE", None) for job_id in job_ids}
    for line in output.splitlines():
        fields = line.split()
        if len(fields) == 2:
            states[fields[0]] = (fields[1], None)
    return states


def _call(command: list[str]) -> str | None:
    try:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        # squeue exits non-zero when every listed job has left the queue.
        if "Invalid job id" in completed.stderr:
            return ""
        return None
    return completed.stdout
