# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026-2027 Paul Chen / axoviq.com
"""`synthadoc install --description` and the scope that a plain install writes (issue #695).

These run the real init_wiki. Only the registry path and the Obsidian plugin copy are replaced.
"""
from __future__ import annotations

from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from synthadoc.cli.main import app
from synthadoc.core.purpose import NO_SCOPE_MARKER, scope_is_unset

runner = CliRunner()
DESCRIPTION = "Notes on home solar panels and batteries: sizing, cost and grid rules for Ontario."


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    import synthadoc.cli.install as install_mod
    monkeypatch.setattr(install_mod, "_REGISTRY", tmp_path / "wikis.json")
    with patch("synthadoc.cli.install._install_plugin_into", return_value=False):
        yield


def _install(tmp_path, *args, **kwargs):
    return runner.invoke(app, ["install", "solar", "--target", str(tmp_path), *args], **kwargs)


def _purpose(tmp_path) -> str:
    return (tmp_path / "solar" / "wiki" / "purpose.md").read_text(encoding="utf-8")


def test_description_is_written_into_purpose_as_the_scope(tmp_path):
    result = _install(tmp_path, "--description", DESCRIPTION)
    assert result.exit_code == 0, result.output
    text = _purpose(tmp_path)
    assert DESCRIPTION in text
    assert not scope_is_unset(text)
    assert "Exclude: unrelated domains" in text


def test_description_does_not_change_the_domain_label(tmp_path):
    _install(tmp_path, "--domain", "Home Solar", "--description", DESCRIPTION)
    config = (tmp_path / "solar" / ".synthadoc" / "config.toml").read_text(encoding="utf-8")
    assert 'domain = "Home Solar"' in config
    assert DESCRIPTION not in config
    assert "This wiki covers: Home Solar." in _purpose(tmp_path)


def test_description_is_tidied_to_one_line(tmp_path):
    _install(tmp_path, "--description", "  Solar panels\n  and   batteries for homes, with sizing and grid rules.  ")
    assert "Solar panels and batteries for homes, with sizing and grid rules." in _purpose(tmp_path)


def test_no_domain_template_or_description_sets_no_scope(tmp_path):
    result = _install(tmp_path)
    assert result.exit_code == 0, result.output
    text = _purpose(tmp_path)
    assert NO_SCOPE_MARKER in text and scope_is_unset(text)
    assert "Every source is accepted" in text
    assert "Exclude" not in text              # nothing is excluded until a scope is set
    assert "This wiki covers: Solar" not in text  # the name is not guessed into a scope


def test_a_plain_install_says_how_to_set_a_scope(tmp_path):
    result = _install(tmp_path)
    assert "--description" in result.output
    assert "purpose.md" in result.output


def test_blank_description_counts_as_missing(tmp_path):
    _install(tmp_path, "--description", "   ")
    assert scope_is_unset(_purpose(tmp_path))


def test_domain_alone_is_a_label_and_sets_no_scope(tmp_path):
    _install(tmp_path, "--domain", "Home Solar")
    text = _purpose(tmp_path)
    assert scope_is_unset(text)
    assert "This wiki covers" not in text and "Include" not in text   # a label is too thin to filter on
    config = (tmp_path / "solar" / ".synthadoc" / "config.toml").read_text(encoding="utf-8")
    assert 'domain = "Home Solar"' in config      # it is still the wiki's label






def test_domain_alone_gets_the_no_scope_tip(tmp_path):
    result = _install(tmp_path, "--domain", "Home Solar")
    assert result.exit_code == 0, result.output
    assert "No scope is set" in result.output and "--description" in result.output


def test_a_described_wiki_gets_no_scope_tip(tmp_path):
    result = _install(tmp_path, "--domain", "Home Solar", "--description", DESCRIPTION)
    assert "No scope" not in result.output


def test_a_clear_description_gets_no_hint(tmp_path):
    result = _install(tmp_path, "--description", DESCRIPTION)
    assert "short" not in result.output.lower()
    assert "No scope" not in result.output


def test_description_is_refused_with_demo_and_with_template(tmp_path):
    for flag in (["--demo"], ["--template", "finance/investment"]):
        result = runner.invoke(app, ["install", "history-of-computing", "--target", str(tmp_path),
                                     "--description", DESCRIPTION, *flag])
        assert result.exit_code != 0
        assert "--description" in result.output


def test_at_a_terminal_the_person_is_asked_and_can_answer(tmp_path):
    with patch("synthadoc.cli.install._at_a_terminal", return_value=True):
        result = _install(tmp_path, input=DESCRIPTION + "\n")
    assert result.exit_code == 0, result.output
    assert DESCRIPTION in _purpose(tmp_path)


def test_at_a_terminal_enter_skips_and_never_blocks(tmp_path):
    with patch("synthadoc.cli.install._at_a_terminal", return_value=True):
        result = _install(tmp_path, input="\n")
    assert result.exit_code == 0, result.output
    assert scope_is_unset(_purpose(tmp_path))






def test_a_clear_description_is_never_asked_about(tmp_path):
    with patch("synthadoc.cli.install._at_a_terminal", return_value=True):
        result = _install(tmp_path, "--description", DESCRIPTION)   # no input given: would abort if asked
    assert result.exit_code == 0, result.output


def test_without_a_terminal_nothing_is_asked(tmp_path):
    result = _install(tmp_path)            # CliRunner has no terminal and no input
    assert result.exit_code == 0, result.output


def test_registry_summary_reflects_the_description(tmp_path):
    import json
    import synthadoc.cli.install as install_mod
    _install(tmp_path, "--description", DESCRIPTION)
    entry = json.loads(install_mod._REGISTRY.read_text(encoding="utf-8"))["solar"]
    assert DESCRIPTION in entry["purpose_summary"]


def test_help_recommends_the_description():
    result = runner.invoke(app, ["install", "--help"])
    assert "Recommended" in result.output and "purpose.md" in result.output


def test_a_name_derived_label_is_not_put_in_the_scope(tmp_path):
    _install(tmp_path, "--description", DESCRIPTION)
    assert "This wiki covers" not in _purpose(tmp_path)


def test_a_short_description_stops_the_install_and_creates_nothing(tmp_path):
    result = _install(tmp_path, "--description", "abcd")
    assert result.exit_code == 1
    assert "too short (1 word)" in result.output and "needs at least 10 words" in result.output
    assert "leave --description out" in result.output
    assert not (tmp_path / "solar").exists()
    import synthadoc.cli.install as install_mod
    assert not install_mod._REGISTRY.exists()


def test_nine_words_is_refused_and_ten_is_enough(tmp_path):
    nine = "Notes on home solar panels and batteries for Ontario"            # 9 words
    ten = "Notes on home solar panels and batteries for Ontario homes"       # 10 words
    assert len(nine.split()) == 9 and len(ten.split()) == 10
    refused = _install(tmp_path, "--description", nine)
    assert refused.exit_code == 1 and "(9 words)" in refused.output
    assert not (tmp_path / "solar").exists()
    assert _install(tmp_path, "--description", ten).exit_code == 0


def test_a_short_answer_at_the_prompt_is_refused_too(tmp_path):
    with patch("synthadoc.cli.install._at_a_terminal", return_value=True):
        result = _install(tmp_path, input="Solar power\n")
    assert result.exit_code == 1 and "too short (2 words)" in result.output
    assert not (tmp_path / "solar").exists()


def test_leaving_the_description_out_is_still_fine_and_sets_no_scope(tmp_path):
    result = _install(tmp_path)
    assert result.exit_code == 0 and scope_is_unset(_purpose(tmp_path))


def test_a_domain_given_on_the_command_line_is_never_asked_about_the_scope(tmp_path):
    with patch("synthadoc.cli.install._at_a_terminal", return_value=True):
        result = _install(tmp_path, "--domain", "Home Solar")     # no input: a prompt would abort
    assert result.exit_code == 0, result.output
    assert "what is this wiki for" not in result.output
    assert scope_is_unset(_purpose(tmp_path))
    assert "No scope is set yet" in result.output          # the tip still says how to set one


def test_a_domain_given_alone_is_shown_as_the_title_but_is_not_a_scope(tmp_path):
    _install(tmp_path, "--domain", "Home Solar")
    text = _purpose(tmp_path)
    assert text.startswith("# Wiki Purpose — Home Solar\n") and scope_is_unset(text)


def test_a_name_derived_label_is_not_shown_in_a_no_scope_purpose(tmp_path):
    assert _purpose_after(tmp_path).startswith("# Wiki Purpose\n")


def _purpose_after(tmp_path):
    _install(tmp_path)
    return _purpose(tmp_path)

