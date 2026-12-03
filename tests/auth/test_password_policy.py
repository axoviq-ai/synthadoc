# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""The password policy: what is refused, and what the refusal says."""
from __future__ import annotations

import pytest

from synthadoc.auth.password_policy import PolicyError, common_passwords, validate_password

GOOD = "correct horse battery staple"


def _scrambled(length: int) -> str:
    import random
    pool = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    rng = random.Random(7)
    return "".join(rng.choice(pool) for _ in range(length))


def refusal(password, username="alice", **kwargs) -> PolicyError:
    with pytest.raises(PolicyError) as caught:
        validate_password(password, username, **kwargs)
    return caught.value


def test_length_boundaries():
    assert refusal("x7Kq-m2Rv9z").rule == "short"                  # 11
    validate_password("x7Kq-m2Rv9zT", "alice")                      # 12
    long = _scrambled(128)
    validate_password(long, "alice")                                # 128
    assert refusal(long + "x").rule == "long"                       # 129


def test_a_passphrase_with_spaces_is_accepted():
    validate_password(GOOD, "alice")


def test_non_ascii_letters_count_as_code_points():
    validate_password("Grüße aus München 2026", "alice")
    assert refusal("üäößüäöß").rule == "short"   # 8 code points


def test_the_username_inside_the_password_is_refused_ignoring_case():
    assert refusal("my-ALICE-secret-9x", "alice").rule == "username"
    assert refusal("bob", "bob").rule == "short"


@pytest.mark.parametrize("password", [
    "aaaaaaaaaaaa", "123456789012", "abcdefghijkl", "qwertyuiopas", "abababababab", "zyxwvutsrqpo",
])
def test_repetition_sequences_and_keyboard_walks_are_refused(password):
    assert refusal(password).rule == "repetitive"


@pytest.mark.parametrize("password", [
    "Password123456", "P@ssw0rd2024!", "letmein2024!!!", "Qwerty123456!", "iloveyou2024!!!!",
])
def test_common_passwords_are_refused_after_the_usual_tricks(password):
    assert refusal(password).rule == "common"


def test_the_common_list_is_packaged_and_has_the_obvious_entries():
    words = common_passwords()
    assert {"password", "qwerty", "letmein"} <= words
    assert all(w == w.lower() and len(w) >= 4 for w in words)


def test_complexity_is_asked_for_only_when_enabled():
    validate_password(GOOD, "alice")                                # rules="length" by default
    err = refusal(GOOD, rules="complexity")
    assert err.rule == "complexity"
    assert "uppercase" in str(err) and "digit" in str(err) and "symbol" in str(err)
    validate_password("Correct horse 7 battery!", "alice", rules="complexity")


def test_an_unknown_rules_value_is_a_programming_error():
    with pytest.raises(ValueError):
        validate_password(GOOD, "alice", rules="strict")


@pytest.mark.parametrize("password", ["Password123456", "x7Kq-m2Rv9z", "abcdefghijkl", "aaaaaaaaaaaa"])
def test_messages_never_contain_the_password(password):
    assert password not in str(refusal(password))


def test_a_password_that_cannot_be_stored_is_refused():
    err = refusal("correct horse \ud800 battery staple")
    assert err.rule == "encoding"
    assert "\ud800" not in str(err)


def test_the_list_ships_with_its_source_and_licence_notice():
    from importlib import resources
    data = resources.files("synthadoc.auth").joinpath("data")
    notice = data.joinpath("common_passwords.NOTICE.txt").read_text(encoding="utf-8")
    assert data.joinpath("common_passwords.txt").is_file()
    assert "SecLists" in notice and "MIT License" in notice and "Copyright" in notice
    assert "10k-most-common.txt" in notice and "SHA-256" in notice
