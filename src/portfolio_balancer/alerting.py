"""v2 alerting math: dedupe decision, ntfy priority mapping, alert-state storage.

Pure decision logic per v2PLAN.md M6: plain data in, plain decisions out —
all I/O beyond the alert-state file lives in cli.py. The dedupe rule is
pinned in v1 PLAN.md: re-alert a breached asset at most every 14 days,
*or* immediately if its drift grew by >= 1 point since the alert that set
the state. Never-alerted assets alert immediately.

The alert-state JSON helpers live here (same dumb pattern as state.py),
but fail loudly on a missing or corrupt file: unlike the price cache, a
silently reset alert state would either spam the phone every night or
silence a real breach for weeks.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Pinned v2 policy constants (v2PLAN.md / v1 PLAN.md "v2 alert policy").
RE_ALERT_INTERVAL = timedelta(days=14)
DRIFT_GROWTH_TRIGGER_POINTS = 1.0

DEFAULT_ALERT_STATE_PATH = Path.home() / ".cache" / "portfolio_balancer" / "alert_state.json"

# Floor of priority_for's mapping (the priority for breaches at 1x threshold).
MIN_PRIORITY = 3


class AlertStateError(Exception):
    """Raised when the alert-state file cannot be read, parsed, or written."""


@dataclass(frozen=True)
class AlertRecord:
    """Dedupe record for one breached asset: state as of its last alert."""

    drift_points: float  # absolute drift points when the last alert fired
    alerted_at: str  # ISO-8601 timestamp in UTC


def should_alert(
    asset_state: AlertRecord | None,
    current_drift_points: float,
    threshold: float,
    now: datetime,
) -> bool:
    """Decide whether one asset's breach earns an alert right now.

    *asset_state* is None for a never-alerted asset. The alert fires when
    the absolute drift is at or above *threshold* AND one of:

    - never alerted before;
    - at least RE_ALERT_INTERVAL (14 days) since the last alert;
    - drift grew by at least DRIFT_GROWTH_TRIGGER_POINTS (1.0 pt) since
      the drift recorded at the last alert.

    *now* is injected so tests control the clock (v2PLAN.md) and must be
    tz-aware: stored timestamps are resolved to UTC, so a naive *now*
    would fail on the subtraction rather than silently skew the window.
    """
    if current_drift_points < threshold:
        return False
    if asset_state is None:
        return True
    alerted_at = _as_utc(datetime.fromisoformat(asset_state.alerted_at))
    if now - alerted_at >= RE_ALERT_INTERVAL:
        return True
    return (
        current_drift_points - asset_state.drift_points
        >= DRIFT_GROWTH_TRIGGER_POINTS
    )


def priority_for(worst_drift: float, threshold: float) -> int:
    """Map the worst breach's absolute drift to an ntfy priority.

    3/4/5 at 1x/2x/3x the drift threshold (pinned v2 policy). Callers
    consult this only for breaches; below threshold the floor 3 applies.
    """
    if worst_drift >= 3 * threshold:
        return 5
    if worst_drift >= 2 * threshold:
        return 4
    return MIN_PRIORITY


def load_alert_state(path: Path = DEFAULT_ALERT_STATE_PATH) -> dict[str, AlertRecord]:
    """Read the alert-state file, failing loudly if missing or invalid.

    Missing or corrupt state must surface as an error, not be treated as
    "never alerted": the latter would re-ping every asset every night.
    """
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise AlertStateError(f"Cannot read alert state {path}: {exc}") from exc
    except ValueError as exc:
        raise AlertStateError(f"Corrupt alert state {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise AlertStateError(
            f"Corrupt alert state {path}: expected a JSON object, "
            f"got {type(raw).__name__}"
        )
    records: dict[str, AlertRecord] = {}
    for ticker, value in raw.items():
        record = _parse_record(ticker, value)
        records[ticker] = record
    return records


def save_alert_state(
    records: dict[str, AlertRecord],
    path: Path = DEFAULT_ALERT_STATE_PATH,
) -> None:
    """Write alert-state records to disk, failing loudly on write errors."""
    payload = {
        ticker: {"drift_points": record.drift_points, "alerted_at": record.alerted_at}
        for ticker, record in records.items()
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        raise AlertStateError(f"Cannot write alert state {path}: {exc}") from exc


def _parse_record(ticker: str, value: object) -> AlertRecord:
    """Validate one per-ticker record, raising AlertStateError on any defect."""
    if not isinstance(value, dict):
        raise AlertStateError(
            f"Corrupt alert state entry for '{ticker}': expected an object"
        )
    drift, alerted_at = value.get("drift_points"), value.get("alerted_at")
    # bool is an int subclass: reject it alongside non-numeric drift,
    # mirroring state.py's price validation.
    if isinstance(drift, bool) or not isinstance(drift, (int, float)):
        raise AlertStateError(
            f"Corrupt alert state entry for '{ticker}': drift_points must be numeric"
        )
    if not isinstance(alerted_at, str):
        raise AlertStateError(
            f"Corrupt alert state entry for '{ticker}': alerted_at must be a string"
        )
    try:
        datetime.fromisoformat(alerted_at)
    except ValueError as exc:
        raise AlertStateError(
            f"Corrupt alert state entry for '{ticker}': unparseable alerted_at "
            f"{alerted_at!r}"
        ) from exc
    return AlertRecord(drift_points=float(drift), alerted_at=alerted_at)


def _as_utc(moment: datetime) -> datetime:
    """Attach UTC to naive timestamps (state files are written in UTC)."""
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment