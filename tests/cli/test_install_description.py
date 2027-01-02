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
    _install(tmp_path, "--description", "  Solar panels\n  and   batteries for homes.  ")
    assert "Solar panels and batteries for homes." in _purpose(tmp_path)


def test_no_domain_template_or_description_sets_no_scope(tmp_path):
    result = _install(tmp_path)
    assert result.exit_code == 0, result.output
    text = _purpose(tmp_path)
    assert NO_SCOPE_MARKER in text and scope_is_unset(text)
    assert "No scope has been set yet" in text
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
    assert "Home Solar" not in text               # a label is too thin to filter on
    config = (tmp_path / "solar" / ".synthadoc" / "config.toml").read_text(encoding="utf-8")
    assert 'domain = "Home Solar"' in config      # it is still the wiki's label


def test_a_very_short_description_is_kept_with_a_hint(tmp_path):
    result = _install(tmp_path, "--description", "Solar power")
    assert result.exit_code == 0, result.output
    assert "Solar power" in _purpose(tmp_path)
    assert "short" in result.output.lower()


def test_nine_words_is_still_short_and_ten_is_enough(tmp_path):
    nine = "Notes on home solar panels and batteries for Ontario"            # 9 words
    ten = "Notes on home solar panels and batteries for Ontario homes"       # 10 words
    assert len(nine.split()) == 9 and len(ten.split()) == 10
    assert "short" in _install(tmp_path, "--description", nine).output.lower()
    import shutil; shutil.rmtree(tmp_path / "solar")
    import synthadoc.cli.install as install_mod
    install_mod._REGISTRY.unlink()
    assert "short" not in _install(tmp_path, "--description", ten).output.lower()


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


def test_at_a_terminal_a_short_description_can_be_extended_or_kept(tmp_path):
    with patch("synthadoc.cli.install._at_a_terminal", return_value=True):
        _install(tmp_path, "--description", "Solar power", input=DESCRIPTION + "\n")
    assert DESCRIPTION in _purpose(tmp_path)


def test_at_a_terminal_a_short_description_is_kept_on_enter(tmp_path):
    with patch("synthadoc.cli.install._at_a_terminal", return_value=True):
        _install(tmp_path, "--description", "Solar power", input="\n")
    assert "Solar power" in _purpose(tmp_path)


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


def test_the_prompt_for_a_short_description_says_replace_not_add(tmp_path):
    seen = []
    def ask(question, **kw):
        seen.append(question); return ""
    with patch("synthadoc.cli.install._at_a_terminal", return_value=True), \
         patch("synthadoc.cli.install.typer.prompt", side_effect=ask):
        _install(tmp_path, "--description", "Solar notes")
    assert seen and "replace" in seen[0] and "Add" not in seen[0]


def test_the_short_prompt_and_hint_say_how_short_and_how_long_it_should_be(tmp_path):
    seen = []
    def ask(question, **kw):
        seen.append(question); return ""
    with patch("synthadoc.cli.install._at_a_terminal", return_value=True), \
         patch("synthadoc.cli.install.typer.prompt", side_effect=ask):
        _install(tmp_path, "--description", "abcd")
    assert "too short" in seen[0] and "(1 word)" in seen[0] and "needs at least 10 words" in seen[0]


def test_the_hint_without_a_terminal_says_how_short_and_how_long(tmp_path):
    result = _install(tmp_path, "--description", "one two three")
    assert "(3 words)" in result.output and "needs at least 10 words" in result.output
