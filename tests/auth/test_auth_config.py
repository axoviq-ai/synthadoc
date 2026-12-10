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


_ID = "0b6f3d1e-5c0a-4b7e-9d2a-1f3c5e7a9b11"


def test_sensitive_is_off_and_allowlist_empty_by_default(tmp_path):
    auth = _load(tmp_path).auth
    assert auth == AuthConfig(enforce=False)
    assert auth.sensitive is False and auth.cross_wiki_allow == ()


def test_sensitive_and_allowlist_parse_and_ids_are_lower_cased(tmp_path):
    auth = _load(tmp_path, f'[auth]\nsensitive = true\ncross_wiki_allow = ["{_ID.upper()}"]\n').auth
    assert auth.sensitive is True and auth.cross_wiki_allow == (_ID,)


@pytest.mark.parametrize("value", ['"true"', "1"])
def test_sensitive_must_be_a_toml_boolean(tmp_path, value):
    with pytest.raises(ConfigError, match="sensitive"):
        _load(tmp_path, f"[auth]\nsensitive = {value}\n")


@pytest.mark.parametrize("value", ['"abc"', '["not-a-uuid"]', "[1]"])
def test_allowlist_must_be_a_list_of_wiki_ids(tmp_path, value):
    with pytest.raises(ConfigError) as err:
        _load(tmp_path, f"[auth]\ncross_wiki_allow = {value}\n")
    assert err.value.code == CFG_INVALID_AUTH


def test_the_unknown_setting_hint_lists_the_cross_wiki_settings(tmp_path):
    with pytest.raises(ConfigError) as err:
        _load(tmp_path, "[auth]\nsomething = 1\n")
    assert "sensitive" in err.value.hint and "cross_wiki_allow" in err.value.hint
