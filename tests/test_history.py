"""Tests for the history JSON file (append/load, cap, corrupt recovery)."""

import json
from pathlib import Path

from portfolio_balancer import history
from portfolio_balancer.history import (
    MAX_HISTORY_ENTRIES,
    append_history,
    load_history,
)


def _write_raw(path: Path, raw: str) -> None:
    path.write_text(raw, encoding="utf-8")


def test_append_history_stamps_timestamp_and_appends(tmp_path):
    path = tmp_path / "history.json"

    append_history({"breach": False}, path)
    append_history({"breach": True}, path)

    entries = load_history(path)
    assert len(entries) == 2
    assert entries[0]["breach"] is False
    assert entries[1]["breach"] is True
    assert "timestamp" in entries[0]
    assert "timestamp" in entries[1]
    assert entries[0]["timestamp"] <= entries[1]["timestamp"]


def test_append_history_does_not_mutate_caller_entry(tmp_path):
    path = tmp_path / "history.json"
    entry = {"breach": False}

    append_history(entry, path)

    assert entry == {"breach": False}


def test_append_history_caps_at_max_entries(tmp_path):
    path = tmp_path / "history.json"

    for i in range(MAX_HISTORY_ENTRIES + 100):
        append_history({"index": i}, path)

    entries = load_history(path)
    assert len(entries) == MAX_HISTORY_ENTRIES
    # The oldest entries are dropped: the newest survive.
    assert entries[0]["index"] == 100
    assert entries[-1]["index"] == MAX_HISTORY_ENTRIES + 99


def test_append_history_creates_missing_parent_dirs(tmp_path):
    path = tmp_path / "nested" / "dir" / "history.json"

    append_history({"breach": False}, path)

    assert path.is_file()
    assert len(load_history(path)) == 1


def test_load_history_missing_file_returns_empty(tmp_path):
    assert load_history(tmp_path / "missing.json") == []


def test_load_history_corrupt_file_returns_empty(tmp_path):
    path = tmp_path / "history.json"
    _write_raw(path, "{not valid json")

    assert load_history(path) == []


def test_load_history_non_list_json_returns_empty(tmp_path):
    path = tmp_path / "history.json"
    _write_raw(path, json.dumps({"unexpected": "object"}))

    assert load_history(path) == []


def test_append_history_recovers_from_corrupt_file(tmp_path):
    path = tmp_path / "history.json"
    _write_raw(path, "corrupted")

    append_history({"breach": True}, path)

    entries = load_history(path)
    assert len(entries) == 1
    assert entries[0]["breach"] is True
