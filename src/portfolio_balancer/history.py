"""Append-only JSON history of check runs: newest last, capped at 365 entries."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .state import utc_now_iso

DEFAULT_HISTORY_PATH = Path.home() / ".cache" / "portfolio_balancer" / "history.json"

# The history file is a local convenience cache: keep it bounded so it
# never grows without limit (roughly one year of daily runs).
MAX_HISTORY_ENTRIES = 365

# The watchdog fires when the newest successful run is at least this old.
WATCHDOG_MAX_GAP_DAYS = 3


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


def parse_timestamp_utc(raw: str) -> datetime:
    """ISO timestamp as tz-aware UTC; naive stamps are stored in UTC by
    convention (state.py, alerting.py, history entries)."""
    parsed = datetime.fromisoformat(raw)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def _entry_timestamp_utc(entry: dict) -> datetime | None:
    """The entry's timestamp as tz-aware UTC, or None when missing/unparseable."""
    raw = entry.get("timestamp")
    if not isinstance(raw, str):
        return None
    try:
        return parse_timestamp_utc(raw)
    except ValueError:
        return None


def _is_successful_run(entry: dict) -> bool:
    """True when the entry counts as a successful run: a non-'error' status
    (legacy `pb check` entries have no 'status' key at all) and a parseable
    timestamp."""
    if entry.get("status", "ok") == "error":
        return False
    return _entry_timestamp_utc(entry) is not None


def last_successful_run(entries: list[dict]) -> dict | None:
    """The newest entry (list is oldest-first) that counts as a successful
    run, or None when no entry does. Error-status entries and entries with
    missing/unparseable timestamps never count; the search walks newest
    first, so a failed or corrupt newest entry falls back to an older one."""
    for entry in reversed(entries):
        if _is_successful_run(entry):
            return entry
    return None


def watchdog_is_due(
    entries: list[dict], now: datetime, *, max_gap_days: float = WATCHDOG_MAX_GAP_DAYS
) -> tuple[bool, dict | None]:
    """Pure watchdog decision (no I/O; *now* is tz-aware UTC).

    Returns (due, last_success). Due when the newest successful run is at
    least *max_gap_days* old (>= comparison: exactly 3 days ⇒ due) or there
    is no successful run at all — an empty or corrupt history is due, since
    the nightly job should have run.
    """
    last = last_successful_run(entries)
    if last is None:
        return True, None
    last_ts = _entry_timestamp_utc(last)
    return (now - last_ts) >= timedelta(days=max_gap_days), last
