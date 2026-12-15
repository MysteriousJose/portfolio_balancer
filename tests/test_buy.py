"""Tests for `pb buy` (prices stubbed, no network; YAML edits verified on disk)."""

from pathlib import Path

import pytest
import yaml

from portfolio_balancer import cli
from portfolio_balancer.cli import main
from portfolio_balancer.config import load_config
from portfolio_balancer.record import (
    PortfolioEditError,
    _format_dollars,
    record_cash_increment,
    record_purchase,
)
from portfolio_balancer.state import update_cache

STALE_AS_OF = "2026-12-03T21:00:00+00:00"

# A realistic hand-written config whose comments must survive a buy.
COMMENTED_CONFIG = """\
# NOTE: These holdings are placeholders for the tests.
portfolio:
  # Target assets: ticker symbol -> target weight in percent.
  targets:
    VTI: 70
    VXUS: 30

  # Absolute drift threshold in percentage points.
  drift_threshold_points: 3

  # Default contribution to deploy each time you rebalance.
  contribution: 500

  # Current holdings: ticker -> share count.
  positions:
    VTI: 6.429
    VXUS: 15.797  # international slice

  # Cash balance not invested in the targets above.
  cash: 1000
"""


@pytest.fixture
def stubbed_prices(monkeypatch, tmp_path):
    """Stub the fetch seam and redirect the cache to a temp path.

    Returns (set_result, cache_path) where set_result(configured by the
    test) is a callable taking (prices, failures) that the stub returns.
    The stub also records which tickers were asked for.
    """
    cache_path = tmp_path / "prices.json"
    monkeypatch.setattr(cli, "CACHE_PATH", cache_path)

    state = {"prices": {}, "failures": {}, "requested": []}

    def fake_fetch(tickers):
        state["requested"].extend(tickers)
        return state["prices"], state["failures"]

    monkeypatch.setattr(cli, "fetch_prices_best_effort", fake_fetch)

    def configure(prices, failures):
        state["prices"] = prices
        state["failures"] = failures

    return configure, cache_path, state


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "portfolio.yaml"
    path.write_text(text, encoding="utf-8")
    return path


class TestBuyHappyPath:
    """`pb buy <ticker> <dollars>` records shares and decrements cash."""

    def test_buy_updates_position_line_and_cash(self, capsys, stubbed_prices, tmp_path):
        configure, _, _ = stubbed_prices
        configure({"VTI": 220.10}, {})
        config_path = _write(tmp_path, COMMENTED_CONFIG)

        exit_code = main(["buy", "--config", str(config_path), "VTI", "250"])
        out = capsys.readouterr().out

        assert exit_code == 0
        # 250 / 220.10 = 1.1358... shares onto 6.429 => 7.565.
        assert (
            "Bought $250.00 of VTI at $220.10/share → +1.136 shares "
            "(new total: 7.565)" in out
        )
        assert "Cash: $1,000.00 → $750.00" in out

        updated = config_path.read_text(encoding="utf-8")
        assert "VTI: 7.565" in updated
        assert "cash: 750" in updated
        # The rest of the file is untouched, including the other position.
        assert "VXUS: 15.797" in updated

    def test_buy_preserves_comments_and_layout(self, capsys, stubbed_prices, tmp_path):
        configure, _, _ = stubbed_prices
        configure({"VTI": 220.10}, {})
        config_path = _write(tmp_path, COMMENTED_CONFIG)

        exit_code = main(["buy", "--config", str(config_path), "VTI", "100"])
        assert exit_code == 0

        updated = config_path.read_text(encoding="utf-8")
        for comment in (
            "# NOTE: These holdings are placeholders for the tests.",
            "# Target assets: ticker symbol -> target weight in percent.",
            "# Current holdings: ticker -> share count.",
            "# international slice",
            "# Cash balance not invested in the targets above.",
        ):
            assert comment in updated

    def test_buy_writes_still_load_as_valid_config(self, capsys, stubbed_prices, tmp_path):
        configure, _, _ = stubbed_prices
        configure({"VTI": 100.0}, {})
        config_path = _write(tmp_path, COMMENTED_CONFIG)

        exit_code = main(["buy", "--config", str(config_path), "VTI", "500"])
        assert exit_code == 0

        config = load_config(config_path)
        # 6.429 + 5.000 shares at $100.00 => 11.429.
        assert config.positions["VTI"] == pytest.approx(11.429)
        assert config.positions["VXUS"] == pytest.approx(15.797)
        assert config.cash == pytest.approx(500.0)

    def test_buy_only_fetches_the_bought_ticker(self, capsys, stubbed_prices, tmp_path):
        configure, _, state = stubbed_prices
        configure({"VTI": 100.0}, {})
        config_path = _write(tmp_path, COMMENTED_CONFIG)

        exit_code = main(["buy", "--config", str(config_path), "VTI", "100"])
        assert exit_code == 0
        assert state["requested"] == ["VTI"]

    def test_buy_without_cash_line_leaves_cash_alone(self, capsys, stubbed_prices, tmp_path):
        configure, _, _ = stubbed_prices
        configure({"VTI": 100.0}, {})
        config_path = _write(
            tmp_path,
            """\
portfolio:
  targets:
    VTI: 70
    VXUS: 30
  contribution: 500
  positions:
    VTI: 6.429
    VXUS: 15.797
""",
        )

        exit_code = main(["buy", "--config", str(config_path), "VTI", "100"])
        out = capsys.readouterr().out

        assert exit_code == 0
        assert "Cash:" not in out
        updated = config_path.read_text(encoding="utf-8")
        assert "VTI: 7.429" in updated  # 6.429 + 1.000
        assert "cash" not in updated

    def test_buy_uses_the_holdings_alias(self, capsys, stubbed_prices, tmp_path):
        configure, _, _ = stubbed_prices
        configure({"VTI": 100.0}, {})
        config_path = _write(
            tmp_path,
            """\
portfolio:
  targets:
    VTI: 70
    VXUS: 30
  contribution: 500
  holdings:
    VTI: 2
""",
        )

        exit_code = main(["buy", "--config", str(config_path), "VTI", "200"])
        assert exit_code == 0

        updated = config_path.read_text(encoding="utf-8")
        assert "holdings:" in updated
        assert "VTI: 4.000" in updated
        config = load_config(config_path)
        assert config.positions["VTI"] == pytest.approx(4.0)


class TestBuyNewPosition:
    """A ticker with no position line yet starts from zero shares."""

    def test_buy_adds_missing_ticker_to_positions(self, capsys, stubbed_prices, tmp_path):
        configure, _, _ = stubbed_prices
        configure({"VTI": 200.0}, {})
        config_path = _write(
            tmp_path,
            """\
portfolio:
  targets:
    VTI: 70
    VXUS: 30
  contribution: 500
  # Current holdings: ticker -> share count.
  positions:
    VXUS: 15.797
  cash: 1000
""",
        )

        exit_code = main(["buy", "--config", str(config_path), "VTI", "200"])
        out = capsys.readouterr().out

        assert exit_code == 0
        assert "+1.000 shares (new total: 1.000)" in out
        updated = config_path.read_text(encoding="utf-8")
        assert "VTI: 1.000" in updated
        assert "VXUS: 15.797" in updated
        assert "# Current holdings: ticker -> share count." in updated
        config = load_config(config_path)
        assert config.positions["VTI"] == pytest.approx(1.0)

    def test_buy_creates_positions_block_when_absent(self, capsys, stubbed_prices, tmp_path):
        configure, _, _ = stubbed_prices
        configure({"VTI": 100.0}, {})
        config_path = _write(
            tmp_path,
            """\
portfolio:
  targets:
    VTI: 70
    VXUS: 30
  contribution: 500
  cash: 1000
""",
        )

        exit_code = main(["buy", "--config", str(config_path), "VTI", "250"])
        assert exit_code == 0

        updated = config_path.read_text(encoding="utf-8")
        assert "positions:" in updated
        assert "VTI: 2.500" in updated
        assert "cash: 750" in updated
        config = load_config(config_path)
        assert config.positions["VTI"] == pytest.approx(2.5)


class TestBuyPriceResolution:
    """Price comes from a fresh fetch with cache fallback; no price, no buy."""

    def test_buy_falls_back_to_cached_price_when_fetch_fails(
        self, capsys, stubbed_prices, tmp_path
    ):
        configure, cache_path, _ = stubbed_prices
        update_cache({"VTI": 200.0}, cache_path, as_of=STALE_AS_OF)
        configure({}, {"VTI": "network down"})
        config_path = _write(tmp_path, COMMENTED_CONFIG)

        exit_code = main(["buy", "--config", str(config_path), "VTI", "100"])
        captured = capsys.readouterr()

        assert exit_code == 0
        assert "stale, cached from 2026-12-03 21:00 UTC" in captured.out
        assert "network down" in captured.err
        assert "VTI: 6.929" in config_path.read_text(encoding="utf-8")

    def test_buy_fails_without_fresh_or_cached_price(self, capsys, stubbed_prices, tmp_path):
        configure, _, _ = stubbed_prices
        configure({}, {"VTI": "no data"})
        config_path = _write(tmp_path, COMMENTED_CONFIG)
        before = config_path.read_text(encoding="utf-8")

        exit_code = main(["buy", "--config", str(config_path), "VTI", "100"])
        captured = capsys.readouterr()

        assert exit_code == 1
        assert "No price available" in captured.err
        assert "VTI" in captured.err
        # A failed buy must not touch the config file.
        assert config_path.read_text(encoding="utf-8") == before


class TestBuyErrors:
    """Bad input fails loudly on stderr with exit 1, file untouched."""

    def test_buy_rejects_unknown_ticker(self, capsys, stubbed_prices, tmp_path):
        configure, _, state = stubbed_prices
        configure({}, {})
        config_path = _write(tmp_path, COMMENTED_CONFIG)
        before = config_path.read_text(encoding="utf-8")

        exit_code = main(["buy", "--config", str(config_path), "SPY", "100"])
        captured = capsys.readouterr()

        assert exit_code == 1
        assert "'SPY' is not a target ticker" in captured.err
        # Validation happens before any network fetch.
        assert state["requested"] == []
        assert config_path.read_text(encoding="utf-8") == before

    @pytest.mark.parametrize("amount", ["0", "-5", "0.0"])
    def test_buy_rejects_non_positive_amount(self, capsys, stubbed_prices, tmp_path, amount):
        configure, _, _ = stubbed_prices
        configure({"VTI": 100.0}, {})
        config_path = _write(tmp_path, COMMENTED_CONFIG)

        exit_code = main(["buy", "--config", str(config_path), "VTI", amount])
        captured = capsys.readouterr()

        assert exit_code == 1
        assert "amount must be a positive dollar amount" in captured.err

    def test_buy_reports_missing_config(self, capsys, stubbed_prices, tmp_path):
        configure, _, _ = stubbed_prices
        configure({"VTI": 100.0}, {})

        exit_code = main(["buy", "--config", "/nonexistent/portfolio.yaml", "VTI", "100"])
        captured = capsys.readouterr()
        assert exit_code == 1
        assert "not found" in captured.err

    def test_buy_rejects_inline_flow_positions(self, capsys, stubbed_prices, tmp_path):
        configure, _, _ = stubbed_prices
        configure({"VTI": 100.0}, {})
        config_path = _write(
            tmp_path,
            """\
portfolio:
  targets:
    VTI: 70
    VXUS: 30
  contribution: 500
  positions: {VTI: 6.429, VXUS: 15.797}
  cash: 1000
""",
        )
        before = config_path.read_text(encoding="utf-8")

        exit_code = main(["buy", "--config", str(config_path), "VTI", "100"])
        captured = capsys.readouterr()

        assert exit_code == 1
        assert "cannot edit inline" in captured.err
        assert config_path.read_text(encoding="utf-8") == before

    def test_buy_rejects_insufficient_cash(self, capsys, stubbed_prices, tmp_path):
        configure, _, _ = stubbed_prices
        configure({"VTI": 100.0}, {})
        config_path = _write(tmp_path, COMMENTED_CONFIG)
        before = config_path.read_text(encoding="utf-8")

        exit_code = main(["buy", "--config", str(config_path), "VTI", "1500"])
        captured = capsys.readouterr()

        assert exit_code == 1
        assert "cash" in captured.err
        assert config_path.read_text(encoding="utf-8") == before


class TestBuyDuplicateSectionKeys:
    """A repeated section-level key is an explicit error, never a silent edit.

    PyYAML keeps only the last duplicate key on load, so editing the first
    occurrence would mis-write the file; record_purchase must refuse.
    """

    def test_buy_rejects_duplicate_positions_keys(self, capsys, stubbed_prices, tmp_path):
        configure, _, _ = stubbed_prices
        configure({"VTI": 100.0}, {})
        config_path = _write(
            tmp_path,
            """\
portfolio:
  targets:
    VTI: 70
    VXUS: 30
  contribution: 500
  positions:
    VTI: 6.429
  cash: 1000
  positions:
    VTI: 2
""",
        )
        before = config_path.read_text(encoding="utf-8")

        exit_code = main(["buy", "--config", str(config_path), "VTI", "100"])
        captured = capsys.readouterr()

        assert exit_code == 1
        assert "appears 2 times" in captured.err
        assert config_path.read_text(encoding="utf-8") == before

    def test_buy_rejects_duplicate_cash_keys(self, capsys, stubbed_prices, tmp_path):
        configure, _, _ = stubbed_prices
        configure({"VTI": 100.0}, {})
        config_path = _write(
            tmp_path,
            """\
portfolio:
  targets:
    VTI: 70
    VXUS: 30
  contribution: 500
  positions:
    VTI: 6.429
  cash: 1000
  cash: 900
""",
        )
        before = config_path.read_text(encoding="utf-8")

        exit_code = main(["buy", "--config", str(config_path), "VTI", "100"])
        captured = capsys.readouterr()

        assert exit_code == 1
        assert "'cash' appears 2 times" in captured.err
        assert config_path.read_text(encoding="utf-8") == before


class TestBuyQuotedKeys:
    """A hand-written quoted key must update the existing position, not
    append a duplicate line that PyYAML would let silently replace it."""

    def test_buy_updates_quoted_position_key(self, capsys, stubbed_prices, tmp_path):
        configure, _, _ = stubbed_prices
        configure({"VTI": 100.0}, {})
        config_path = _write(
            tmp_path,
            '''\
portfolio:
  targets:
    VTI: 70
    VXUS: 30
  contribution: 500
  positions:
    "VTI": 6.429  # core slice
    VXUS: 15.797
  cash: 1000
''',
        )

        exit_code = main(["buy", "--config", str(config_path), "VTI", "200"])

        assert exit_code == 0
        updated = config_path.read_text(encoding="utf-8")
        # One VTI position line only, rewritten in place; comment preserved.
        assert "6.429" not in updated
        assert updated.count("VTI: 8.429  # core slice") == 1
        config = load_config(config_path)
        assert config.positions["VTI"] == pytest.approx(8.429)

    def test_buy_rejects_duplicate_quoted_and_bare_ticker(
        self, capsys, stubbed_prices, tmp_path
    ):
        configure, _, _ = stubbed_prices
        configure({"VTI": 100.0}, {})
        config_path = _write(
            tmp_path,
            '''\
portfolio:
  targets:
    VTI: 70
    VXUS: 30
  contribution: 500
  positions:
    "VTI": 6.429
    VTI: 2
  cash: 1000
''',
        )
        before = config_path.read_text(encoding="utf-8")

        exit_code = main(["buy", "--config", str(config_path), "VTI", "100"])
        captured = capsys.readouterr()

        assert exit_code == 1
        assert "more than once" in captured.err
        assert config_path.read_text(encoding="utf-8") == before

    def test_record_purchase_rejects_unmatched_quoted_key(self, tmp_path):
        # load_config rejects malformed YAML before the CLI edit runs, so the
        # unmatched-quote guard is exercised directly at the record level.
        config_path = _write(
            tmp_path,
            '''\
portfolio:
  targets:
    VTI: 70
    VXUS: 30
  contribution: 500
  positions:
    "VTI: 6.429
''',
        )
        before = config_path.read_text(encoding="utf-8")

        with pytest.raises(PortfolioEditError, match="unmatched quote"):
            record_purchase(
                config_path, "VTI", 1.0, cash_dollars=0.0
            )

        assert config_path.read_text(encoding="utf-8") == before


class TestBuyTrailingCommentHeaders:
    """Section headers with trailing comments are valid YAML; the line
    editor must treat them as block-style headers and keep the comment."""

    def test_buy_accepts_positions_header_with_trailing_comment(
        self, capsys, stubbed_prices, tmp_path
    ):
        configure, _, _ = stubbed_prices
        configure({"VTI": 100.0}, {})
        config_path = _write(
            tmp_path,
            """\
portfolio:
  targets:
    VTI: 70
    VXUS: 30
  contribution: 500
  positions:  # current holdings
    VTI: 6.429
  cash: 1000
""",
        )

        exit_code = main(["buy", "--config", str(config_path), "VTI", "100"])
        assert exit_code == 0

        updated = config_path.read_text(encoding="utf-8")
        assert "positions:  # current holdings" in updated
        assert "VTI: 7.429" in updated
        config = load_config(config_path)
        assert config.positions["VTI"] == pytest.approx(7.429)

    def test_buy_accepts_portfolio_header_with_trailing_comment(
        self, capsys, stubbed_prices, tmp_path
    ):
        configure, _, _ = stubbed_prices
        configure({"VTI": 100.0}, {})
        config_path = _write(
            tmp_path,
            """\
portfolio:  # all portfolio config
  targets:
    VTI: 70
    VXUS: 30
  contribution: 500
  positions:
    VTI: 6.429
  cash: 1000
""",
        )

        exit_code = main(["buy", "--config", str(config_path), "VTI", "100"])
        assert exit_code == 0

        updated = config_path.read_text(encoding="utf-8")
        assert updated.startswith("portfolio:  # all portfolio config\n")
        assert "VTI: 7.429" in updated
        config = load_config(config_path)
        assert config.positions["VTI"] == pytest.approx(7.429)

    def test_record_purchase_rejects_portfolio_header_with_value(self, tmp_path):
        # 'portfolio: {}' is genuinely unsupported (no editable block); the
        # trailing-comment allowance must not let header values through.
        config_path = _write(tmp_path, "portfolio: {}\n")
        before = config_path.read_text(encoding="utf-8")

        with pytest.raises(PortfolioEditError, match="no top-level 'portfolio:'"):
            record_purchase(config_path, "VTI", 1.0, cash_dollars=0.0)

        assert config_path.read_text(encoding="utf-8") == before


class TestDollarsFormatting:
    """Cash landing exactly on zero must never be written as '-0'."""

    def test_format_dollars_normalizes_negative_zero(self):
        assert _format_dollars(-0.0) == "0"
        assert _format_dollars(0.0) == "0"

    def test_cash_line_landing_on_zero_writes_plain_zero(self, tmp_path):
        # 'cash: -0.0' minus 0.0 is IEEE -0.0; the rewritten line must
        # read 'cash: 0', not 'cash: -0'.
        config_path = _write(tmp_path, "portfolio:\n  cash: -0.0\n")

        edit = record_purchase(config_path, "VTI", 1.0, cash_dollars=0.0)

        assert edit.new_cash == 0.0
        updated = config_path.read_text(encoding="utf-8")
        assert "cash: 0\n" in updated
        assert "-0" not in updated


class TestBuyYamlOutput:
    """The written file is always parseable YAML matching the config loader."""

    def test_buy_keeps_yaml_parseable_by_pyyaml(self, capsys, stubbed_prices, tmp_path):
        configure, _, _ = stubbed_prices
        configure({"VTI": 100.0}, {})
        config_path = _write(tmp_path, COMMENTED_CONFIG)

        exit_code = main(["buy", "--config", str(config_path), "VTI", "300"])
        assert exit_code == 0

        raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        section = raw["portfolio"]
        assert section["positions"]["VTI"] == pytest.approx(9.429)
        assert section["cash"] == pytest.approx(700)


class TestRecordCashIncrement:
    """`record_cash_increment` adds dollars to the cash line (issue #22)."""

    def test_increment_updates_cash_preserving_comments(self, tmp_path):
        config_path = _write(
            tmp_path,
            """\
# A config whose comments must survive the cash edit.
portfolio:
  targets:
    VTI: 70
    VXUS: 30
  contribution: 500
  positions:
    VTI: 6.429
  # Cash balance not invested in the targets above.
  cash: 1000  # checking account
""",
        )

        edit = record_cash_increment(config_path, 2000)

        assert edit.previous_cash == pytest.approx(1000)
        assert edit.new_cash == pytest.approx(3000)
        updated = config_path.read_text(encoding="utf-8")
        assert "cash: 3000  # checking account" in updated
        assert "# A config whose comments must survive the cash edit." in updated
        assert "# Cash balance not invested in the targets above." in updated
        assert "VTI: 6.429" in updated

    def test_increment_rounds_to_two_decimals(self, tmp_path):
        config_path = _write(tmp_path, "portfolio:\n  cash: 1000.00\n")

        edit = record_cash_increment(config_path, 0.456)

        assert edit.previous_cash == pytest.approx(1000)
        assert edit.new_cash == pytest.approx(1000.46)
        assert "cash: 1000.46\n" in config_path.read_text(encoding="utf-8")

    def test_increment_without_cash_line_leaves_file_untouched(self, tmp_path):
        text = """\
portfolio:
  targets:
    VTI: 70
    VXUS: 30
  contribution: 500
  positions:
    VTI: 6.429
"""
        config_path = _write(tmp_path, text)

        edit = record_cash_increment(config_path, 500)

        assert edit.previous_cash is None
        assert edit.new_cash is None
        assert config_path.read_text(encoding="utf-8") == text

    def test_increment_rejects_duplicate_cash_keys(self, tmp_path):
        # Same unsafe-edit conventions as record_purchase: a repeated
        # section-level key is an explicit error, never a silent edit.
        text = """\
portfolio:
  targets:
    VTI: 70
    VXUS: 30
  contribution: 500
  cash: 1000
  cash: 900
"""
        config_path = _write(tmp_path, text)

        with pytest.raises(PortfolioEditError, match="'cash' appears 2 times"):
            record_cash_increment(config_path, 500)

        assert config_path.read_text(encoding="utf-8") == text


class TestAtomicWriteAndBackup:
    """The config write is atomic and leaves a restorable .bak behind.

    `record.py` is the only code path that rewrites a user's
    `portfolio.yaml`, and the web UI reaches it over an unauthenticated
    localhost port — so a crash mid-write must never leave a truncated
    config, and a bad edit must be undoable from disk.
    """

    CONFIG = """\
portfolio:
  targets:
    VTI: 70
    VXUS: 30
  contribution: 500
  positions:
    VTI: 10
  cash: 5000
"""

    def test_edit_leaves_a_backup_of_the_previous_contents(self, tmp_path):
        config_path = _write(tmp_path, self.CONFIG)

        record_purchase(config_path, "VTI", 1.5, cash_dollars=100.0)

        backup = tmp_path / "portfolio.yaml.bak"
        assert backup.read_text(encoding="utf-8") == self.CONFIG

    def test_backup_rolls_to_the_state_before_the_latest_edit(self, tmp_path):
        config_path = _write(tmp_path, self.CONFIG)
        backup = tmp_path / "portfolio.yaml.bak"

        record_purchase(config_path, "VTI", 1.5, cash_dollars=100.0)
        after_first = config_path.read_text(encoding="utf-8")

        record_cash_increment(config_path, 250.0)

        # One generation, not a trail: the .bak is the pre-second-edit file.
        assert backup.read_text(encoding="utf-8") == after_first
        assert "cash: 5150" in config_path.read_text(encoding="utf-8")

    def test_no_temporary_files_are_left_behind(self, tmp_path):
        config_path = _write(tmp_path, self.CONFIG)

        record_purchase(config_path, "VTI", 1.5, cash_dollars=100.0)

        # mkstemp debris (including the dot-prefixed temp name) must not
        # accumulate next to the config.
        assert sorted(p.name for p in tmp_path.iterdir()) == [
            "portfolio.yaml",
            "portfolio.yaml.bak",
        ]

    def test_file_permissions_survive_the_replace(self, tmp_path):
        # os.replace swaps in the mkstemp file, which is 0600 by default;
        # without the chmod the config would silently tighten.
        config_path = _write(tmp_path, self.CONFIG)
        config_path.chmod(0o640)

        record_purchase(config_path, "VTI", 1.5, cash_dollars=100.0)

        assert config_path.stat().st_mode & 0o777 == 0o640

    def test_backup_matches_the_source_permissions(self, tmp_path):
        # A 0600 portfolio.yaml must not leak its holdings through a
        # world-readable .bak.
        config_path = _write(tmp_path, self.CONFIG)
        config_path.chmod(0o600)

        record_purchase(config_path, "VTI", 1.5, cash_dollars=100.0)

        assert (tmp_path / "portfolio.yaml.bak").stat().st_mode & 0o777 == 0o600

    def test_a_rejected_edit_writes_neither_config_nor_backup(self, tmp_path):
        # Validation happens before any write, so a refused purchase (cash
        # too low) leaves the directory exactly as it was.
        config_path = _write(tmp_path, self.CONFIG)

        with pytest.raises(PortfolioEditError, match="update the cash line"):
            record_purchase(config_path, "VTI", 1.5, cash_dollars=99_999.0)

        assert config_path.read_text(encoding="utf-8") == self.CONFIG
        assert not (tmp_path / "portfolio.yaml.bak").exists()

    def test_an_unsafe_edit_writes_neither_config_nor_backup(self, tmp_path):
        text = "portfolio:\n  cash: 1000\n  cash: 900\n"
        config_path = _write(tmp_path, text)

        with pytest.raises(PortfolioEditError):
            record_cash_increment(config_path, 500)

        assert config_path.read_text(encoding="utf-8") == text
        assert not (tmp_path / "portfolio.yaml.bak").exists()

    def test_a_failed_replace_leaves_the_original_intact(
        self, tmp_path, monkeypatch
    ):
        # The dangerous window is between the temp file and the replace.
        # Blowing up os.replace must leave the readable original untouched
        # and no temp debris behind.
        config_path = _write(tmp_path, self.CONFIG)
        original = config_path.read_text(encoding="utf-8")

        def _boom(src, dst):
            raise OSError(28, "No space left on device")

        monkeypatch.setattr("os.replace", _boom)

        with pytest.raises(PortfolioEditError, match="Cannot write"):
            record_purchase(config_path, "VTI", 1.5, cash_dollars=100.0)

        assert config_path.read_text(encoding="utf-8") == original
        # The .bak is written before the replace, so it may exist even
        # though the edit did not land. That is harmless — it holds a copy
        # of the file that is still on disk — but no temp file may survive.
        assert (tmp_path / "portfolio.yaml.bak").read_text(encoding="utf-8") == original
        assert sorted(p.name for p in tmp_path.iterdir()) == [
            "portfolio.yaml",
            "portfolio.yaml.bak",
        ]
