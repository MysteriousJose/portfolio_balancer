"""Load and validate portfolio.yaml into a plain config object."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

# Weights must sum to within this many percentage points of 100.
WEIGHT_SUM_TOLERANCE_POINTS = 0.5

# Matches a `income:` key line, capturing the indent+key, the value, and any
# trailing comment so update_income can rewrite the value in place.
_INCOME_LINE = re.compile(r"^(\s*income:\s*)(\S+)(.*)$")

# ntfy topics are interpolated into https://ntfy.sh/<topic>, so only
# URL-safe characters (unreserved set: letters, digits, '-', '.', '_', '~')
# are accepted; whitespace, control characters, and anything that would need
# percent-encoding are rejected at config load.
_NTFY_TOPIC_RE = re.compile(r"[A-Za-z0-9._~-]+")


class ConfigError(Exception):
    """Raised when portfolio.yaml is missing, malformed, or invalid."""


@dataclass(frozen=True)
class Contribution:
    """Default contribution to deploy on each rebalance.

    Exactly one of the two models is set:
    - a fixed dollar amount, or
    - a percentage of a declared income.
    """

    amount: float | None = None
    percent_of_income: float | None = None
    income: float | None = None

    def describe(self) -> str:
        if self.amount is not None:
            return f"fixed ${self.amount:,.2f}"
        return f"{self.percent_of_income:g}% of ${self.income:,.2f} income"


@dataclass(frozen=True)
class PortfolioConfig:
    """Validated contents of portfolio.yaml."""

    targets: dict[str, float]
    drift_threshold_points: float
    contribution: Contribution
    positions: dict[str, float]
    # Parked cash balance. Excluded from weights, drift, and the invested
    # total (issue #45); reported separately by the drift report and UI.
    cash: float
    # Optional ntfy topic for `--notify` / `pb send-test-alert`. None when
    # the key is absent; commands that do not notify must keep working.
    ntfy_topic: str | None = None


def load_config(path: str | Path) -> PortfolioConfig:
    """Read portfolio.yaml at *path* and return a validated config.

    Raises ConfigError with an actionable message on any problem.
    """
    path = Path(path)
    if not path.is_file():
        raise ConfigError(f"Config file not found: {path}")

    try:
        raw_text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"Cannot read {path} as UTF-8 text: {exc}") from exc

    try:
        raw = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path} is not valid YAML: {exc}") from exc

    return _validate(path, raw)


def _validate(path: Path, raw: Any) -> PortfolioConfig:
    if not isinstance(raw, dict):
        raise ConfigError(
            f"{path}: expected a top-level mapping, got {type(raw).__name__}"
        )
    if "portfolio" not in raw:
        raise ConfigError(f"{path}: missing top-level 'portfolio' section")
    section = raw["portfolio"]
    if not isinstance(section, dict):
        raise ConfigError(f"{path}: 'portfolio' must be a mapping")

    targets = _validate_targets(path, section.get("targets"))
    threshold = _validate_threshold(path, section.get("drift_threshold_points"))
    contribution = _validate_contribution(path, section)
    positions, cash = _validate_holdings(path, section, targets)
    ntfy_topic = _validate_ntfy_topic(path, section.get("ntfy_topic"))
    return PortfolioConfig(targets, threshold, contribution, positions, cash, ntfy_topic)


def _checked_number(path: Path, field: str, value: Any, *, positive: bool) -> float:
    """Validate a YAML scalar is a finite number with the right sign.

    *field* names the value in error messages; *positive* requires > 0
    instead of >= 0. Non-finite values (NaN/inf) are rejected here so they
    cannot slip past the sign and sum checks.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{path}: {field} must be a number, got {value!r}")
    if not math.isfinite(value) or (value <= 0 if positive else value < 0):
        rule = "a positive number" if positive else "a non-negative number"
        raise ConfigError(f"{path}: {field} must be {rule}, got {value}")
    return float(value)


def _validate_holdings(
    path: Path, section: dict[str, Any], targets: Mapping[str, float]
) -> tuple[dict[str, float], float]:
    """Validate the optional positions/holdings and cash entries.

    'holdings' is accepted as an alias for 'positions'; both together are
    rejected. Absent holdings default to an empty portfolio with no cash.
    """
    has_positions = "positions" in section
    has_holdings = "holdings" in section
    if has_positions and has_holdings:
        raise ConfigError(
            f"{path}: 'positions' and 'holdings' are mutually exclusive; "
            "'holdings' is an alias for 'positions'"
        )

    raw_positions = section.get("positions", section.get("holdings"))
    positions: dict[str, float] = {}
    if raw_positions is not None:
        if not isinstance(raw_positions, dict):
            raise ConfigError(f"{path}: 'positions' must be a mapping of TICKER: shares")
        for ticker, shares in raw_positions.items():
            ticker = str(ticker)
            if ticker not in targets:
                raise ConfigError(
                    f"{path}: position ticker '{ticker}' is not a target ticker"
                )
            positions[ticker] = _checked_number(
                path, f"shares for '{ticker}'", shares, positive=False
            )

    cash = 0.0
    if "cash" in section:
        cash = _checked_number(path, "'cash'", section["cash"], positive=False)

    return positions, cash


def _validate_ntfy_topic(path: Path, raw: Any) -> str | None:
    """Validate the optional 'ntfy_topic' key: a URL-safe string or absent."""
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip():
        raise ConfigError(
            f"{path}: 'ntfy_topic' must be a non-empty string, got {raw!r}"
        )
    if _NTFY_TOPIC_RE.fullmatch(raw) is None:
        raise ConfigError(
            f"{path}: 'ntfy_topic' may only contain URL-safe characters "
            f"(letters, digits, '-', '.', '_', '~'); got {raw!r}"
        )
    return raw


def _validate_targets(path: Path, raw: Any) -> dict[str, float]:
    if raw is None:
        raise ConfigError(f"{path}: missing 'targets' section under 'portfolio'")
    if not isinstance(raw, dict) or not raw:
        raise ConfigError(
            f"{path}: 'targets' must be a non-empty mapping of TICKER: weight_percent"
        )

    targets: dict[str, float] = {}
    for ticker, weight in raw.items():
        targets[str(ticker)] = _checked_number(
            path, f"target weight for '{ticker}'", weight, positive=True
        )

    total = sum(targets.values())
    if abs(total - 100.0) > WEIGHT_SUM_TOLERANCE_POINTS:
        raise ConfigError(
            f"{path}: target weights sum to {total:g}%, expected 100% "
            f"(+/- {WEIGHT_SUM_TOLERANCE_POINTS} points tolerance)"
        )
    return targets


def _validate_threshold(path: Path, raw: Any) -> float:
    if raw is None:
        return 3.0
    return _checked_number(path, "'drift_threshold_points'", raw, positive=True)


def _validate_contribution(path: Path, section: dict[str, Any]) -> Contribution:
    has_amount = "contribution" in section
    has_percent = "percent_of_income" in section
    has_income = "income" in section

    if has_amount and has_percent:
        raise ConfigError(
            f"{path}: 'contribution' and 'percent_of_income' are mutually "
            "exclusive; use one or the other"
        )

    if has_percent:
        percent = _checked_number(
            path, "'percent_of_income'", section["percent_of_income"], positive=False
        )
        if not has_income:
            raise ConfigError(
                f"{path}: 'percent_of_income' requires an 'income' amount"
            )
        income = _checked_number(
            path, "'income'", section["income"], positive=False
        )
        return Contribution(percent_of_income=percent, income=income)

    if has_amount:
        amount = _checked_number(
            path, "'contribution'", section["contribution"], positive=False
        )
        if has_income:
            raise ConfigError(
                f"{path}: 'income' is only valid together with 'percent_of_income'"
            )
        return Contribution(amount=amount)

    if has_income:
        raise ConfigError(
            f"{path}: 'income' is only valid together with 'percent_of_income'"
        )

    raise ConfigError(
        f"{path}: set a contribution default: either 'contribution: <dollars>' "
        "or 'percent_of_income: <pct>' with 'income: <dollars>'"
    )


def _format_income(income: float) -> str:
    """Format an income amount for the rewritten `income:` YAML line.

    '%g' keeps only 6 significant digits, so amounts like 1234567.89 would
    be truncated to '1.23457e+06' and diverge from the confirmation prompt
    that offered them. Integer-valued amounts stay plain ('2000'); anything
    else uses repr(), the shortest decimal that round-trips to the exact
    float, so the written value matches what the user confirmed.
    """
    if float(income).is_integer():
        return str(int(income))
    return repr(income)


def update_income(config_path: str | Path, income: float) -> None:
    """Rewrite the `income:` value in *config_path* in place, line by line.

    'income' is only valid together with 'percent_of_income', so the key
    appears at most once in a valid config; that single line is rewritten
    in place, preserving any trailing comment and the rest of the file's
    formatting. Raises ConfigError when the file cannot be read or has no
    income line. OSError from the write propagates to the caller.
    """
    path = Path(config_path)
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"Cannot read {path} as UTF-8 text: {exc}") from exc

    updated = False
    new_lines: list[str] = []
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        line_end = line[len(body):]
        match = _INCOME_LINE.match(body)
        if match is not None and not updated:
            new_lines.append(
                f"{match.group(1)}{_format_income(income)}{match.group(3)}{line_end}"
            )
            updated = True
        else:
            new_lines.append(line)

    if not updated:
        raise ConfigError(f"{path}: no 'income:' line found to update")

    path.write_text("".join(new_lines), encoding="utf-8")