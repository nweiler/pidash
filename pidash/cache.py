"""Atomic JSON disk cache helpers so pidash survives offline boots."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any


def save_json_cache(cache_dir: Path, filename: str, payload: dict[str, Any]) -> None:
    """Atomically write JSON data to cache_dir/filename, ignoring filesystem errors."""
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        target = cache_dir / filename
        fd, tmp_name = tempfile.mkstemp(prefix=".pidash-", suffix=".tmp", dir=str(cache_dir))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False)
            os.replace(tmp_name, target)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    except OSError:
        # Read-only SD card or restricted environment: fail silently.
        return


def load_json_cache(cache_dir: Path, filename: str) -> dict[str, Any] | None:
    """Load JSON data from cache_dir/filename, returning None on miss or corruption."""
    target = cache_dir / filename
    try:
        if not target.is_file():
            return None
        data = json.loads(target.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None
