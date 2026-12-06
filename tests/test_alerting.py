"""Tests for the v2 alerting math and alert-state storage (no network, no CLI).

Written tests-first per v2PLAN.md M6: the dedupe rule (14 days since last
alert, or immediately if drift grew >= 1 point) and the 3/4/5 priority
mapping at 1x/2x/3x threshold, plus loud-failure alert-state JSON storage.
"""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from portfolio_balancer.alerting import (
    RE_ALERT_INTERVAL,
    AlertRecord,
    AlertStateError,
    load_alert_state,
    priority_for,
    save_alert_state,
    should_alert,
)

# A fixed "nightly run" clock; every case is expressed relative to it.
NOW = datetime(2026, 3, 10, 22, 0, tzinfo=timezone.utc)
THRESHOLD = 5.0


def record(drift_points: float, days_ago: float) -> AlertRecord:
    """AlertRecord as of *days_ago* before NOW, for relative-time tests."""
    alerted_at = (NOW - timedelta(days=days_ago)).isoformat()
    return AlertRecord(drift_points=drift_points, alerted_at=alerted_at)


# --- should_alert: breach gate ------------------------------------------------


def test_never_alerted_asset_in_breach_alerts_immediately():
    assert should_alert(None, 5.0, THRESHOLD, NOW) is True


def test_never_alerted_asset_below_threshold_does_not_alert():
    assert should_alert(None, 4.9, THRESHOLD, NOW) is False


def test_drift_at_exactly_threshold_counts_as_breach():
    assert should_alert(None, THRESHOLD, THRESHOLD, NOW) is True


def test_drift_that_fell_below_threshold_does_not_alert_even_with_prior_record():
    # Previously alerted at 8.0 drift, now down to 4.0: no longer a breach.
    assert should_alert(record(8.0, days_ago=1), 4.0, THRESHOLD, NOW) is False


# --- should_alert: the 14-days-or-+1pt dedupe rule ---------------------------


def test_fresh_alert_suppressed_within_window_when_drift_growth_below_one_point():
    # Alerted 10 days ago at 5.0; now 5.5 — growth of only 0.5 pt.
    assert should_alert(record(5.0, days_ago=10), 5.5, THRESHOLD, NOW) is False


def test_growth_below_one_point_never_realerts_inside_window():
    assert should_alert(record(5.0, days_ago=1), 5.99, THRESHOLD, NOW) is False


def test_drift_shrink_never_realerts_inside_window():
    # Drift fell from 8.0 to 5.2: still breached, but nothing grew.
    assert should_alert(record(8.0, days_ago=1), 5.2, THRESHOLD, NOW) is False


def test_realert_at_exactly_14_days_even_without_drift_growth():
    just_over = record(5.0, days_ago=14)
    assert NOW - datetime.fromisoformat(just_over.alerted_at) == RE_ALERT_INTERVAL
    assert should_alert(just_over, 5.2, THRESHOLD, NOW) is True


def test_realert_one_instant_before_14_days_is_suppressed():
    almost = AlertRecord(
        drift_points=5.0,
        alerted_at=(NOW - RE_ALERT_INTERVAL + timedelta(microseconds=1)).isoformat(),
    )
    assert should_alert(almost, 5.2, THRESHOLD, NOW) is False


def test_immediate_realert_when_drift_grew_exactly_one_point():
    # Alerted only 1 day ago, but drift grew exactly +1.0 pt.
    assert should_alert(record(5.0, days_ago=1), 6.0, THRESHOLD, NOW) is True


def test_realert_when_growth_exceeds_one_point_inside_window():
    assert should_alert(record(5.0, days_ago=3), 7.0, THRESHOLD, NOW) is True


def test_growth_measured_against_drift_recorded_at_last_alert():
    # +0.5 vs the 5.0 recorded at last alert, so no early re-alert.
    assert should_alert(record(5.0, days_ago=3), 5.5, THRESHOLD, NOW) is False


def test_naive_stored_timestamp_is_treated_as_utc():
    naive = AlertRecord(drift_points=5.0, alerted_at="2026-03-01T22:00:00")
    # 9 days before NOW, growth < 1 pt: suppressed either way the tz resolves.
    assert should_alert(naive, 5.5, THRESHOLD, NOW) is False
    naive_old = AlertRecord(drift_points=5.0, alerted_at="2026-02-20T22:00:00")
    assert should_alert(naive_old, 5.0, THRESHOLD, NOW) is True


# --- priority_for: ntfy 3/4/5 at 1x/2x/3x threshold --------------------------


def test_priority_at_exactly_one_times_threshold():
    assert priority_for(5.0, THRESHOLD) == 3


def test_priority_between_one_and_two_times_threshold():
    assert priority_for(7.5, THRESHOLD) == 3


def test_priority_at_exactly_two_times_threshold():
    assert priority_for(10.0, THRESHOLD) == 4


def test_priority_just_below_three_times_threshold():
    assert priority_for(14.5, THRESHOLD) == 4


def test_priority_at_exactly_three_times_threshold():
    assert priority_for(15.0, THRESHOLD) == 5


def test_priority_far_above_three_times_threshold():
    assert priority_for(25.0, THRESHOLD) == 5


def test_priority_below_threshold_floors_at_three():
    # Callers only consult this for breaches; the mapping floors at 3.
    assert priority_for(2.0, THRESHOLD) == 3


# --- alert-state JSON storage: round-trip and loud failure -------------------


def test_save_load_roundtrip(tmp_path: Path):
    path = tmp_path / "alert_state.json"
    records = {"VTI": record(6.0, days_ago=2), "VXUS": record(5.5, days_ago=9)}

    save_alert_state(records, path)
    loaded = load_alert_state(path)

    assert loaded == records
    # On-disk shape is plain JSON so it stays inspectable by hand.
    assert json.loads(path.read_text()) == {
        "VTI": {"drift_points": 6.0, "alerted_at": records["VTI"].alerted_at},
        "VXUS": {"drift_points": 5.5, "alerted_at": records["VXUS"].alerted_at},
    }


def test_load_missing_state_file_raises(tmp_path: Path):
    # Loud failure: a wrong --alert-state path must not silently mean
    # "never alerted" (that would spam the phone every night).
    with pytest.raises(AlertStateError) as excinfo:
        load_alert_state(tmp_path / "nope" / "alert_state.json")
    assert "alert state" in str(excinfo.value)


def test_load_corrupt_state_file_raises(tmp_path: Path):
    path = tmp_path / "alert_state.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(AlertStateError):
        load_alert_state(path)


def test_load_state_file_that_is_not_an_object_raises(tmp_path: Path):
    path = tmp_path / "alert_state.json"
    path.write_text(json.dumps(["VTI"]), encoding="utf-8")
    with pytest.raises(AlertStateError):
        load_alert_state(path)


def test_load_state_record_with_bad_drift_raises(tmp_path: Path):
    path = tmp_path / "alert_state.json"
    path.write_text(
        json.dumps({"VTI": {"drift_points": "loud", "alerted_at": NOW.isoformat()}}),
        encoding="utf-8",
    )
    with pytest.raises(AlertStateError):
        load_alert_state(path)


def test_load_state_record_with_unparseable_timestamp_raises(tmp_path: Path):
    path = tmp_path / "alert_state.json"
    path.write_text(
        json.dumps({"VTI": {"drift_points": 6.0, "alerted_at": "yesterday"}}),
        encoding="utf-8",
    )
    with pytest.raises(AlertStateError):
        load_alert_state(path)


def test_load_state_record_missing_fields_raises(tmp_path: Path):
    path = tmp_path / "alert_state.json"
    path.write_text(json.dumps({"VTI": {"drift_points": 6.0}}), encoding="utf-8")
    with pytest.raises(AlertStateError):
        load_alert_state(path)