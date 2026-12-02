"""Content fingerprints for inputs and outputs."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

_CHUNK = 1 << 20


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def fingerprint_path(path: Path, cache_file: Path | None = None) -> str:
    """``sha256:<hex>`` for a file, ``listing:sha256:<hex>`` for a directory.

    A directory is identified by the relative paths and sizes of its files, so that
    large stores are not read in full.
    """
    if path.is_dir():
        entries = sorted(
            (item.relative_to(path).as_posix(), item.stat().st_size)
            for item in path.rglob("*")
            if item.is_file()
        )
        return "listing:sha256:" + sha256_text(json.dumps(entries))
    return "sha256:" + _cached_sha256(path, cache_file)


def _cached_sha256(path: Path, cache_file: Path | None) -> str:
    """Hash a file, reusing the result while its size and mtime are unchanged."""
    if cache_file is None:
        return sha256_file(path)
    stat = path.stat()
    key = str(path.resolve())
    cache = _read_cache(cache_file)
    entry = cache.get(key)
    if entry and entry[:2] == [stat.st_size, stat.st_mtime_ns]:
        return str(entry[2])
    value = sha256_file(path)
    cache = _read_cache(cache_file)
    cache[key] = [stat.st_size, stat.st_mtime_ns, value]
    write_json_atomic(cache_file, cache)
    return value


def _read_cache(cache_file: Path) -> dict[str, list[object]]:
    try:
        loaded = json.loads(cache_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def write_json_atomic(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)
