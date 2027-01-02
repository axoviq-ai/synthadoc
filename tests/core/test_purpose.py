# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026-2027 Paul Chen / axoviq.com
from synthadoc.core.purpose import (NO_SCOPE_MARKER, SHORT_DESCRIPTION_WORDS, no_scope_purpose,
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
