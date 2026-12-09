"""Tests for the pure watchdog decision in history.py (no I/O, injected clock)."""

from datetime import datetime, timedelta, timezone

from portfolio_balancer.history import (
    WATCHDOG_MAX_GAP_DAYS,
    last_successful_run,
    watchdog_is_due,
)

NOW = datetime(2026, 12, 5, 22, 30, tzinfo=timezone.utc)


def _entry(days_ago: float, **extra) -> dict:
    """One history entry stamped *days_ago* before NOW (tz-aware UTC)."""
    entry = {"timestamp": (NOW - timedelta(days=days_ago)).isoformat()}
    entry.update(extra)
    return entry


class TestWatchdogMaxGapDays:
    def test_gap_is_three_days(self):
        assert WATCHDOG_MAX_GAP_DAYS == 3


class TestLastSuccessfulRun:
    def test_empty_history_has_no_successful_run(self):
        assert last_successful_run([]) is None

    def test_newest_successful_entry_wins(self):
        older = _entry(5, status="ok")
        newer = _entry(2, status="ok")
        assert last_successful_run([older, newer]) is newer

    def test_ok_entries_count_as_success(self):
        entry = _entry(1, status="ok")
        assert last_successful_run([entry]) is entry

    def test_legacy_entries_without_status_count_as_success(self):
        entry = _entry(1)  # pb check shape: no 'status' key at all
        assert last_successful_run([entry]) is entry

    def test_error_entries_never_count_as_success(self):
        assert last_successful_run([_entry(1, status="error")]) is None

    def test_newest_error_falls_back_to_older_success(self):
        older = _entry(5, status="ok")
        newer = _entry(1, status="error")
        assert last_successful_run([older, newer]) is older

    def test_unparseable_timestamp_entries_are_skipped(self):
        older = _entry(5, status="ok")
        broken = {"timestamp": "not-a-timestamp", "status": "ok"}
        assert last_successful_run([older, broken]) is older

    def test_missing_timestamp_entries_are_skipped(self):
        older = _entry(5, status="ok")
        assert last_successful_run([older, {"status": "ok"}]) is older

    def test_non_string_timestamp_entries_are_skipped(self):
        older = _entry(5, status="ok")
        assert last_successful_run([older, {"timestamp": 12345, "status": "ok"}]) is older

    def test_all_entries_unusable_returns_none(self):
        entries = [_entry(1, status="error"), {"status": "ok"}, {"timestamp": "?"}]
        assert last_successful_run(entries) is None


class TestWatchdogIsDue:
    def test_empty_history_is_due(self):
        # The nightly job should have run at least once; silence means due.
        due, last = watchdog_is_due([], NOW)
        assert due is True
        assert last is None

    def test_recent_success_is_not_due(self):
        entry = _entry(2)
        due, last = watchdog_is_due([entry], NOW)
        assert due is False
        assert last is entry

    def test_exactly_max_gap_days_is_due(self):
        # >= comparison: exactly 3 days old tips the watchdog over.
        entry = _entry(WATCHDOG_MAX_GAP_DAYS)
        due, last = watchdog_is_due([entry], NOW)
        assert due is True
        assert last is entry

    def test_just_under_max_gap_days_is_not_due(self):
        entry = _entry(WATCHDOG_MAX_GAP_DAYS - 1 / 24)  # one hour shy
        due, _ = watchdog_is_due([entry], NOW)
        assert due is False

    def test_max_gap_days_is_overridable(self):
        entry = _entry(6)
        assert watchdog_is_due([entry], NOW, max_gap_days=7)[0] is False
        assert watchdog_is_due([entry], NOW, max_gap_days=5)[0] is True

    def test_error_entries_never_count_toward_success(self):
        entry = _entry(1, status="error")
        due, last = watchdog_is_due([entry], NOW)
        assert due is True
        assert last is None

    def test_legacy_entries_without_status_count(self):
        entry = _entry(1)  # pb check shape: no 'status' key
        due, last = watchdog_is_due([entry], NOW)
        assert due is False
        assert last is entry

    def test_unparseable_timestamps_are_skipped(self):
        older = _entry(1)
        broken = {"timestamp": "not-a-timestamp", "status": "ok"}
        due, last = watchdog_is_due([older, broken], NOW)
        assert due is False
        assert last is older

    def test_naive_timestamp_is_treated_as_utc(self):
        # A naive stamp one minute before NOW reads as UTC and is recent.
        naive = {"timestamp": "2026-12-05T22:29:00"}
        due, last = watchdog_is_due([naive], NOW)
        assert due is False
        assert last is naive

    def test_naive_old_timestamp_is_due(self):
        naive = {"timestamp": "2026-12-01T00:00:00"}  # naive, ~5 days old
        due, last = watchdog_is_due([naive], NOW)
        assert due is True
        assert last is naive

    def test_only_oldest_success_counts_when_newest_entries_fail(self):
        older = _entry(5)
        entries = [older, _entry(1, status="error")]
        due, last = watchdog_is_due(entries, NOW)
        assert due is True
        assert last is older