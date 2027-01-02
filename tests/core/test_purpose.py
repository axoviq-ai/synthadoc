# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026-2027 Paul Chen / axoviq.com
from synthadoc.core.purpose import (NO_SCOPE_MARKER, SHORT_DESCRIPTION_WORDS, no_scope_purpose, owner_scope_text,
                                    scope_is_unset, scoped_purpose)


def test_the_no_scope_text_is_recognised():
    assert scope_is_unset(no_scope_purpose())
    assert NO_SCOPE_MARKER in no_scope_purpose()


def test_a_scoped_text_is_not_unset():
    assert not scope_is_unset(scoped_purpose("Solar", "Notes on home solar panels and batteries."))


def test_removing_the_marker_turns_the_filter_on():
    assert not scope_is_unset(no_scope_purpose().replace(NO_SCOPE_MARKER, ""))


def test_an_empty_purpose_is_not_the_no_scope_text():
    assert not scope_is_unset("")


def test_scoped_text_carries_domain_and_description():
    text = scoped_purpose("Solar", "Notes on home solar panels.")
    assert "This wiki covers: Solar." in text and "Notes on home solar panels." in text


def test_short_means_fewer_than_the_threshold_of_words():
    assert SHORT_DESCRIPTION_WORDS == 10


def test_the_description_sits_above_the_scaffold_marker():
    from synthadoc.agents.scaffold_agent import SCAFFOLD_MARKER
    text = scoped_purpose("Solar", "Notes on home solar panels.")
    assert text.count(SCAFFOLD_MARKER) == 1
    assert "Notes on home solar panels." in text.split(SCAFFOLD_MARKER)[0]


def test_scaffold_keeps_the_description_and_replaces_the_rest():
    from synthadoc.agents.scaffold_agent import preserve_user_zone, SCAFFOLD_MARKER
    old = scoped_purpose("Solar", "Notes on home solar panels.")
    new = f"---\ntitle: x\n---\n\n# Wiki Purpose\n\n## Overview\n\n{SCAFFOLD_MARKER}\n\nGenerated.\n"
    merged = preserve_user_zone(old, new)
    assert "Notes on home solar panels." in merged and "Generated." in merged
    assert "Exclude: unrelated domains" not in merged
    assert "Notes on home solar panels." in preserve_user_zone(merged, new)   # and on the next run


def test_marker_text_inside_a_description_cannot_turn_the_scope_off():
    from synthadoc.agents.scaffold_agent import SCAFFOLD_MARKER
    text = scoped_purpose("Solar", f"Solar notes {NO_SCOPE_MARKER} and batteries {SCAFFOLD_MARKER} for homes.")
    assert not scope_is_unset(text)
    assert text.count(SCAFFOLD_MARKER) == 1


def test_only_the_marker_on_its_own_line_means_no_scope():
    assert not scope_is_unset(f"We say {NO_SCOPE_MARKER} in prose.")
    assert scope_is_unset(f"# Wiki Purpose\n\n{NO_SCOPE_MARKER}\n\nx")


def test_a_label_taken_from_the_wiki_name_is_not_put_in_the_scope():
    text = scoped_purpose(None, "Notes on home solar panels.")
    assert "This wiki covers" not in text and "Notes on home solar panels." in text


def test_the_owner_text_is_what_sits_above_the_marker():
    from synthadoc.core.purpose import owner_scope_text
    assert owner_scope_text(scoped_purpose("Solar", "Notes on home solar panels.")) == \
        "This wiki covers: Solar.\n\nNotes on home solar panels."
    assert owner_scope_text(no_scope_purpose()) == ""
    assert owner_scope_text("") == ""


_NEW_SCAFFOLD = "---\ntitle: x\n---\n\n# Wiki Purpose — X\n\n## Overview\n\n<!-- synthadoc:scaffold -->\n\nGenerated.\n"


def _follow_the_instructions(text: str, sentence: str) -> str:
    """What a person does: replace the two comment lines with their own sentence."""
    kept = [ln for ln in text.splitlines() if not ln.startswith("<!-- scope: not set") and not ln.startswith("<!-- Every source")]
    return "\n".join(kept).replace("# Wiki Purpose\n", f"# Wiki Purpose\n\n{sentence}\n", 1)


def test_a_scope_written_into_the_no_scope_text_survives_scaffold():
    from synthadoc.agents.scaffold_agent import preserve_user_zone
    sentence = "Home mortgages: rates, terms and renewals in Ontario, not commercial lending."
    written = _follow_the_instructions(no_scope_purpose(), sentence)
    assert not scope_is_unset(written)
    merged = preserve_user_zone(written, _NEW_SCAFFOLD)
    assert sentence in merged and "Generated." in merged
    assert sentence in preserve_user_zone(merged, _NEW_SCAFFOLD)
    assert owner_scope_text(merged) == sentence


def test_an_unset_scope_stays_unset_through_scaffold():
    from synthadoc.agents.scaffold_agent import preserve_user_zone
    merged = preserve_user_zone(no_scope_purpose(), _NEW_SCAFFOLD)
    assert scope_is_unset(merged) and "Generated." in merged


def test_the_no_scope_text_can_carry_the_label_as_a_title_only():
    assert no_scope_purpose("home mortgage").startswith("# Wiki Purpose — home mortgage\n")
    assert no_scope_purpose().startswith("# Wiki Purpose\n")
    assert scope_is_unset(no_scope_purpose("home mortgage"))
