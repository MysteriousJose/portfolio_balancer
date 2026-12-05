"""Tests for the JSON price cache in portfolio_balancer.state (no network)."""

import json
from pathlib import Path

import pytest

from portfolio_balancer.state import (
    PriceEntry,
    PriceUnavailableError,
    format_as_of,
    load_cache,
    resolve_prices,
    update_cache,
)

OLD = "2026-12-03T21:00:00+00:00"
NEW = "2026-12-04T21:05:00+00:00"


def test_write_read_roundtrip(tmp_path: Path):
    path = tmp_path / "prices.json"
    update_cache({"VTI": 359.9}, path, as_of=OLD)

    cache = load_cache(path)
    assert cache == {"VTI": PriceEntry(price=359.9, as_of=OLD)}
    # On-disk shape is plain JSON so it stays inspectable by hand.
    assert json.loads(path.read_text()) == {
        "VTI": {"price": 359.9, "as_of": OLD}
    }


def test_fresh_prices_overwrite_cache(tmp_path: Path):
    path = tmp_path / "prices.json"
    update_cache({"VTI": 359.9, "VXUS": 92.0}, path, as_of=OLD)
    update_cache({"VTI": 361.25}, path, as_of=NEW)

    cache = load_cache(path)
    assert cache["VTI"] == PriceEntry(price=361.25, as_of=NEW)
    # Tickers absent from the fresh update keep their older entry.
    assert cache["VXUS"] == PriceEntry(price=92.0, as_of=OLD)


def test_load_cache_tolerates_missing_or_invalid_file(tmp_path: Path):
    missing = tmp_path / "prices.json"
    assert load_cache(missing) == {}

    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    assert load_cache(broken) == {}


def test_resolve_prefers_fresh_and_marks_cached_as_stale():
    fresh = {"VTI": PriceEntry(price=361.25, as_of=NEW)}
    cached = {"VXUS": PriceEntry(price=92.0, as_of=OLD)}

    resolved = {r.ticker: r for r in resolve_prices(["VTI", "VXUS"], fresh, cached)}

    assert resolved["VTI"].stale is False
    assert resolved["VTI"].price == 361.25
    assert resolved["VTI"].as_of == NEW
    assert resolved["VXUS"].stale is True
    assert resolved["VXUS"].price == 92.0
    assert resolved["VXUS"].as_of == OLD


def test_resolve_without_fresh_or_cached_raises_listing_tickers():
    with pytest.raises(PriceUnavailableError) as excinfo:
        resolve_prices(["VTI", "BAD"], {}, {})
    message = str(excinfo.value)
    assert "VTI" in message
    assert "BAD" in message


def test_format_as_of_renders_utc_display_string():
    assert format_as_of("2026-12-04T16:00:00+00:00") == "2026-12-04 16:00 UTC"
    assert format_as_of(OLD) == "2026-12-03 21:00 UTC"


def test_load_cache_skips_entries_with_unparseable_timestamp(tmp_path: Path):
    path = tmp_path / "prices.json"
    path.write_text(
        json.dumps(
            {
                "GOOD": {"price": 359.9, "as_of": OLD},
                "BAD": {"price": 100.0, "as_of": "yesterday"},
            }
        ),
        encoding="utf-8",
    )
    assert load_cache(path) == {"GOOD": PriceEntry(price=359.9, as_of=OLD)}
