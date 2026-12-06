"""Append-only JSON history of check runs: newest last, capped at 365 entries."""

from __future__ import annotations

import json
from pathlib import Path

from .state import utc_now_iso

DEFAULT_HISTORY_PATH = Path.home() / ".cache" / "portfolio_balancer" / "history.json"

# The history file is a local convenience cache: keep it bounded so it
# never grows without limit (roughly one year of daily runs).
MAX_HISTORY_ENTRIES = 365


def append_history(entry: dict, path: Path = DEFAULT_HISTORY_PATH) -> list[dict]:
    """Append *entry* to the history file and return the entries on disk.

    The entry is stamped with a UTC "timestamp" key. A missing or corrupt
    file starts a fresh history. Only the most recent
    ``MAX_HISTORY_ENTRIES`` entries are kept. Raises OSError if the file
    cannot be written — callers must treat that as non-fatal.
    """
    history = load_history(path)
    record = dict(entry)
    record["timestamp"] = utc_now_iso()
    history.append(record)
    history = history[-MAX_HISTORY_ENTRIES:]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(history, indent=2) + "\n", encoding="utf-8")
    return history


def load_history(path: Path = DEFAULT_HISTORY_PATH) -> list[dict]:
    """Read the history file, returning an empty list if missing or invalid."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(raw, list):
        return []
    return [entry for entry in raw if isinstance(entry, dict)]