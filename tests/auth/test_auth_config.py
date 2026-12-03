# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
import pytest

from synthadoc.config import AuthConfig, load_config
from synthadoc.errors import CFG_INVALID_AUTH, ConfigError

_BASE = '[agents]\ndefault = { provider = "anthropic", model = "claude-opus-4-6" }\n'


def _load(tmp_path, extra=""):
    f = tmp_path / "config.toml"
    f.write_text(_BASE + extra)
    return load_config(project_config=f)


def test_enforce_is_off_by_default(tmp_path):
    assert _load(tmp_path).auth == AuthConfig(enforce=False)


def test_enforce_can_be_turned_on(tmp_path):
    assert _load(tmp_path, "[auth]\nenforce = true\n").auth.enforce is True


@pytest.mark.parametrize("value", ['"false"', '"true"', "1", "0"])
def test_enforce_must_be_a_toml_boolean(tmp_path, value):
    """A string "false" is truthy in Python, which would silently turn enforcement on."""
    with pytest.raises(ConfigError, match="enforce"):
        _load(tmp_path, f"[auth]\nenforce = {value}\n")


def test_a_misspelt_setting_stops_startup_and_names_only_that_key(tmp_path):
    """``enfroce = true`` would otherwise leave the server open without a word."""
    with pytest.raises(ConfigError) as err:
        _load(tmp_path, '[auth]\nenfroce = true\n\n[web_search]\nprovider = "tavily"\n')
    text = f"{err.value} {err.value.hint}"
    assert "enfroce" in text and err.value.code == CFG_INVALID_AUTH
    assert "tavily" not in text and "claude-opus" not in text


def test_auth_must_be_a_table(tmp_path):
    f = tmp_path / "config.toml"
    f.write_text("auth = true\n" + _BASE)
    with pytest.raises(ConfigError, match=r"\[auth\]"):
        load_config(project_config=f)


def test_password_rules_default_to_length(tmp_path):
    assert _load(tmp_path).auth.password_rules == "length"
    assert _load(tmp_path, "[auth]\nenforce = true\n").auth.password_rules == "length"


def test_password_rules_can_ask_for_complexity(tmp_path):
    assert _load(tmp_path, '[auth]\npassword_rules = "complexity"\n').auth.password_rules == "complexity"


@pytest.mark.parametrize("value", ['"strict"', "true", "1", '""'])
def test_password_rules_must_be_one_of_the_two_names(tmp_path, value):
    with pytest.raises(ConfigError) as err:
        _load(tmp_path, f"[auth]\npassword_rules = {value}\n")
    assert err.value.code == CFG_INVALID_AUTH
    assert "length" in f"{err.value} {err.value.hint}" and "complexity" in f"{err.value} {err.value.hint}"


def test_the_unknown_setting_hint_lists_both_settings(tmp_path):
    with pytest.raises(ConfigError) as err:
        _load(tmp_path, "[auth]\nsomething = 1\n")
    assert "enforce" in err.value.hint and "password_rules" in err.value.hint
