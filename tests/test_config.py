"""Tests for portfolio_balancer.config validation."""

from pathlib import Path

import pytest
import yaml

from portfolio_balancer.config import ConfigError, load_config, update_income

REPO_ROOT = Path(__file__).resolve().parent.parent
PLACEHOLDER_CONFIG = REPO_ROOT / "portfolio.example.yaml"


def _write(tmp_path: Path, raw: object) -> Path:
    path = tmp_path / "portfolio.yaml"
    if isinstance(raw, str):
        path.write_text(raw, encoding="utf-8")
    else:
        path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return path


def test_placeholder_config_loads():
    """The shipped portfolio.example.yaml must load faithfully.

    Contract (format-agnostic): whatever the file declares — fixed
    contribution OR percent_of_income + income — load_config() must
    reproduce it exactly. Works no matter which form the file uses.
    """
    raw = yaml.safe_load(PLACEHOLDER_CONFIG.read_text())["portfolio"]
    config = load_config(PLACEHOLDER_CONFIG)

    assert config.targets == {k: float(v) for k, v in raw["targets"].items()}
    assert config.drift_threshold_points == float(
        raw.get("drift_threshold_points", 3)
    )

    if "contribution" in raw:
        assert config.contribution.amount == float(raw["contribution"])
        assert config.contribution.percent_of_income is None
        assert config.contribution.income is None
    else:
        assert config.contribution.amount is None
        assert config.contribution.percent_of_income == float(
            raw["percent_of_income"]
        )
        assert config.contribution.income == float(raw["income"])


def test_threshold_defaults_to_three_when_omitted(tmp_path):
    config = load_config(
        _write(
            tmp_path,
            {"portfolio": {"targets": {"VTI": 100}, "contribution": 100}},
        )
    )
    assert config.drift_threshold_points == 3.0


def test_percent_of_income_contribution(tmp_path):
    config = load_config(
        _write(
            tmp_path,
            {
                "portfolio": {
                    "targets": {"VTI": 50, "VXUS": 50},
                    "percent_of_income": 10,
                    "income": 2000,
                }
            },
        )
    )
    assert config.contribution.percent_of_income == 10.0
    assert config.contribution.income == 2000.0


def test_weights_within_tolerance_accepted(tmp_path):
    load_config(
        _write(tmp_path, {"portfolio": {"targets": {"VTI": 70.2, "VXUS": 30}, "contribution": 1}})
    )


def test_missing_file():
    with pytest.raises(ConfigError, match="not found"):
        load_config("/nonexistent/portfolio.yaml")


def test_invalid_yaml(tmp_path):
    with pytest.raises(ConfigError, match="not valid YAML"):
        load_config(_write(tmp_path, "portfolio: [unclosed"))


def test_wrong_top_level_structure(tmp_path):
    with pytest.raises(ConfigError, match="top-level mapping"):
        load_config(_write(tmp_path, ["a", "b"]))
    with pytest.raises(ConfigError, match="missing top-level 'portfolio'"):
        load_config(_write(tmp_path, {"targets": {"VTI": 100}}))


def test_missing_or_empty_tickers(tmp_path):
    with pytest.raises(ConfigError, match="missing 'targets'"):
        load_config(_write(tmp_path, {"portfolio": {"contribution": 1}}))
    with pytest.raises(ConfigError, match="non-empty mapping"):
        load_config(_write(tmp_path, {"portfolio": {"targets": {}, "contribution": 1}}))


def test_non_numeric_weight(tmp_path):
    with pytest.raises(ConfigError, match="must be a number"):
        load_config(
            _write(tmp_path, {"portfolio": {"targets": {"VTI": "seventy"}, "contribution": 1}})
        )


def test_negative_or_zero_weight(tmp_path):
    with pytest.raises(ConfigError, match="must be a positive number"):
        load_config(
            _write(tmp_path, {"portfolio": {"targets": {"VTI": -70, "VXUS": 170}, "contribution": 1}})
        )
    with pytest.raises(ConfigError, match="must be a positive number"):
        load_config(
            _write(tmp_path, {"portfolio": {"targets": {"VTI": 0, "VXUS": 100}, "contribution": 1}})
        )


def test_non_finite_weight_rejected(tmp_path):
    for bad in (".nan", ".inf"):
        with pytest.raises(ConfigError, match="must be a positive number"):
            load_config(
                _write(
                    tmp_path,
                    f"portfolio:\n  targets:\n    VTI: {bad}\n  contribution: 1\n",
                )
            )


def test_binary_file_rejected(tmp_path):
    path = tmp_path / "portfolio.yaml"
    path.write_bytes(b"\xff\xfe\x00\x01 binary")
    with pytest.raises(ConfigError, match="Cannot read"):
        load_config(path)


def test_weights_not_summing_to_100(tmp_path):
    with pytest.raises(ConfigError, match=r"sum to 95%.*tolerance"):
        load_config(_write(tmp_path, {"portfolio": {"targets": {"VTI": 70, "VXUS": 25}, "contribution": 1}}))


def test_contribution_and_percent_of_income_mutually_exclusive(tmp_path):
    with pytest.raises(ConfigError, match="mutually exclusive"):
        load_config(
            _write(
                tmp_path,
                {
                    "portfolio": {
                        "targets": {"VTI": 100},
                        "contribution": 500,
                        "percent_of_income": 10,
                        "income": 2000,
                    }
                },
            )
        )


def test_percent_of_income_without_income(tmp_path):
    with pytest.raises(ConfigError, match="requires an 'income'"):
        load_config(
            _write(tmp_path, {"portfolio": {"targets": {"VTI": 100}, "percent_of_income": 10}})
        )


def test_negative_contribution(tmp_path):
    with pytest.raises(ConfigError, match="'contribution' must be a non-negative"):
        load_config(_write(tmp_path, {"portfolio": {"targets": {"VTI": 100}, "contribution": -5}}))


def test_negative_income(tmp_path):
    with pytest.raises(ConfigError, match="'income' must be a non-negative"):
        load_config(
            _write(
                tmp_path,
                {
                    "portfolio": {
                        "targets": {"VTI": 100},
                        "percent_of_income": 10,
                        "income": -2000,
                    }
                },
            )
        )


def test_negative_percent_of_income(tmp_path):
    with pytest.raises(ConfigError, match="'percent_of_income' must be a non-negative"):
        load_config(
            _write(
                tmp_path,
                {
                    "portfolio": {
                        "targets": {"VTI": 100},
                        "percent_of_income": -10,
                        "income": 2000,
                    }
                },
            )
        )


def test_no_contribution_configured(tmp_path):
    with pytest.raises(ConfigError, match="set a contribution default"):
        load_config(_write(tmp_path, {"portfolio": {"targets": {"VTI": 100}}}))


def test_income_without_percent_of_income(tmp_path):
    with pytest.raises(ConfigError, match="only valid together"):
        load_config(_write(tmp_path, {"portfolio": {"targets": {"VTI": 100}, "income": 2000}}))


class TestHoldings:
    """Validation of the optional positions/cash holdings section."""

    def _load(self, tmp_path, holdings_section):
        raw = {"portfolio": {"targets": {"VTI": 70, "VXUS": 30}, "contribution": 1}}
        raw["portfolio"].update(holdings_section)
        return load_config(_write(tmp_path, raw))

    def test_positions_and_cash_load(self, tmp_path):
        config = self._load(tmp_path, {"positions": {"VTI": 12.5, "VXUS": 3}, "cash": 2_500})
        assert config.positions == {"VTI": 12.5, "VXUS": 3.0}
        assert config.cash == 2_500.0

    def test_holdings_key_is_accepted_as_alias(self, tmp_path):
        config = self._load(tmp_path, {"holdings": {"VTI": 4}, "cash": 10})
        assert config.positions == {"VTI": 4.0}
        assert config.cash == 10.0

    def test_positions_and_holdings_together_rejected(self, tmp_path):
        with pytest.raises(ConfigError, match="mutually exclusive"):
            self._load(tmp_path, {"positions": {"VTI": 1}, "holdings": {"VTI": 1}})

    def test_missing_holdings_section_defaults_to_empty(self, tmp_path):
        config = self._load(tmp_path, {})
        assert config.positions == {}
        assert config.cash == 0.0

    def test_negative_shares_rejected(self, tmp_path):
        with pytest.raises(ConfigError, match="shares for 'VTI' must be a non-negative"):
            self._load(tmp_path, {"positions": {"VTI": -5}})

    def test_non_numeric_shares_rejected(self, tmp_path):
        with pytest.raises(ConfigError, match="shares for 'VTI' must be a number"):
            self._load(tmp_path, {"positions": {"VTI": "ten"}})

    def test_unknown_position_ticker_rejected(self, tmp_path):
        with pytest.raises(ConfigError, match="SPY.*not a target"):
            self._load(tmp_path, {"positions": {"SPY": 5}})

    def test_non_mapping_positions_rejected(self, tmp_path):
        with pytest.raises(ConfigError, match="'positions' must be a mapping"):
            self._load(tmp_path, {"positions": ["VTI"]})

    def test_negative_cash_rejected(self, tmp_path):
        with pytest.raises(ConfigError, match="'cash' must be a non-negative"):
            self._load(tmp_path, {"cash": -100})

    def test_non_numeric_cash_rejected(self, tmp_path):
        with pytest.raises(ConfigError, match="'cash' must be a number"):
            self._load(tmp_path, {"cash": "lots"})

    def test_placeholder_config_declares_valid_holdings(self):
        """The shipped portfolio.example.yaml must carry positions consistent with targets."""
        raw = yaml.safe_load(PLACEHOLDER_CONFIG.read_text())["portfolio"]
        config = load_config(PLACEHOLDER_CONFIG)
        positions = raw.get("positions", raw.get("holdings", {})) or {}
        assert config.positions == {k: float(v) for k, v in positions.items()}
        assert config.cash == float(raw.get("cash", 0))
        for ticker in config.positions:
            assert ticker in config.targets


def test_invalid_threshold(tmp_path):
    with pytest.raises(ConfigError, match="'drift_threshold_points' must be a positive number"):
        load_config(
            _write(
                tmp_path,
                {"portfolio": {"targets": {"VTI": 100}, "drift_threshold_points": -1, "contribution": 1}},
            )
        )


class TestNtfyTopic:
    """The optional 'ntfy_topic' key feeds --notify / send-test-alert."""

    def _load(self, tmp_path, raw_portfolio):
        raw = {"portfolio": {"targets": {"VTI": 100}, "contribution": 1}}
        raw["portfolio"].update(raw_portfolio)
        return load_config(_write(tmp_path, raw))

    def test_missing_ntfy_topic_is_fine(self, tmp_path):
        config = self._load(tmp_path, {})
        assert config.ntfy_topic is None

    def test_valid_ntfy_topic_accepted(self, tmp_path):
        config = self._load(tmp_path, {"ntfy_topic": "my-secret-topic"})
        assert config.ntfy_topic == "my-secret-topic"

    def test_empty_ntfy_topic_rejected(self, tmp_path):
        with pytest.raises(ConfigError, match="'ntfy_topic' must be a non-empty string"):
            self._load(tmp_path, {"ntfy_topic": ""})

    def test_whitespace_only_ntfy_topic_rejected(self, tmp_path):
        with pytest.raises(ConfigError, match="'ntfy_topic' must be a non-empty string"):
            self._load(tmp_path, {"ntfy_topic": "   "})

    def test_non_string_ntfy_topic_rejected(self, tmp_path):
        with pytest.raises(ConfigError, match="'ntfy_topic' must be a non-empty string"):
            self._load(tmp_path, {"ntfy_topic": 12345})

    @pytest.mark.parametrize(
        "bad_topic",
        [
            "my topic",  # space
            "my\tsecret",  # tab
            "topic\n",  # trailing newline
            "topic\x00",  # control character
            "topic/slash",  # URL path separator
            "topic?query",  # URL query marker
            "top%20ic",  # percent-encoding is not a literal topic
            "caf\u00e9-topic",  # non-ASCII
        ],
    )
    def test_topic_with_invalid_characters_rejected(self, tmp_path, bad_topic):
        with pytest.raises(ConfigError, match="URL-safe characters"):
            self._load(tmp_path, {"ntfy_topic": bad_topic})

    @pytest.mark.parametrize(
        "good_topic",
        ["my-secret-topic", "alerts.prod_1", "topic~name", "A1b2C3"],
    )
    def test_url_safe_topics_accepted(self, tmp_path, good_topic):
        config = self._load(tmp_path, {"ntfy_topic": good_topic})
        assert config.ntfy_topic == good_topic


class TestUpdateIncome:
    """update_income rewrites the `income:` line in place, preserving formatting."""

    CONFIG_TEXT = (
        "# Target 60/40 split; income drives the paycheck contribution.\n"
        "portfolio:\n"
        "  targets:\n"
        "    VTI: 60\n"
        "    VXUS: 40\n"
        "  percent_of_income: 10\n"
        "  income: 2000  # keep this comment\n"
        "  contribution_unused: null\n"
    )

    def _write(self, tmp_path: Path, text: str | None = None) -> Path:
        path = tmp_path / "portfolio.yaml"
        path.write_text(text if text is not None else self.CONFIG_TEXT, encoding="utf-8")
        return path

    def test_updates_value_preserving_comments(self, tmp_path):
        path = self._write(tmp_path)
        update_income(path, 2500)
        text = path.read_text(encoding="utf-8")
        assert "  income: 2500  # keep this comment\n" in text
        assert "# Target 60/40 split" in text
        assert "contribution_unused: null" in text
        # The rewritten file still loads and parses the new income.
        config = load_config(path)
        assert config.contribution.income == 2500.0

    def test_non_integer_value_keeps_decimals(self, tmp_path):
        path = self._write(tmp_path)
        update_income(path, 2250.5)
        assert "income: 2250.5" in path.read_text(encoding="utf-8")

    def test_more_than_six_significant_digits_round_trip(self, tmp_path):
        """'#14: '%g' truncated 1234567.89 to '1.23457e+06'; the rewrite must
        keep full precision so the file matches the confirmed paycheck amount.
        """
        path = self._write(tmp_path)
        update_income(path, 1234567.89)
        text = path.read_text(encoding="utf-8")
        assert "income: 1234567.89" in text
        assert "e+06" not in text
        assert load_config(path).contribution.income == 1234567.89

    def test_full_double_precision_value_round_trips(self, tmp_path):
        value = 1234567.8901234567  # 17 significant digits; '%g' would truncate
        path = self._write(tmp_path)
        update_income(path, value)
        assert load_config(path).contribution.income == value

    def test_integer_valued_float_stays_plain(self, tmp_path):
        """2000.0 must render as '2000', not '2000.0' or exponent notation."""
        path = self._write(tmp_path)
        update_income(path, 2000.0)
        assert "income: 2000  # keep this comment" in path.read_text(encoding="utf-8")

    def test_raises_when_no_income_line(self, tmp_path):
        path = self._write(
            tmp_path,
            "portfolio:\n  targets:\n    VTI: 100\n  contribution: 500\n",
        )
        with pytest.raises(ConfigError, match="no 'income:' line"):
            update_income(path, 2500)
        # A failed update must leave the file untouched.
        assert "contribution: 500" in path.read_text(encoding="utf-8")

    def test_raises_when_file_missing(self, tmp_path):
        with pytest.raises(ConfigError, match="not found|Cannot read"):
            update_income(tmp_path / "missing.yaml", 2500)
