# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""The owner string of a principal."""
from __future__ import annotations

from synthadoc.auth.principal import LOCAL, Principal


def _p(type_: str, id_: str) -> Principal:
    return Principal(id_, type_, "n", None, frozenset(), None)


def test_subject_is_type_and_id():
    assert _p("api_key", "k1").subject == "api_key:k1"


def test_local_subject():
    assert LOCAL.subject == "local:local"


def test_a_key_and_a_user_with_the_same_id_differ():
    assert _p("api_key", "a").subject != _p("user", "a").subject
