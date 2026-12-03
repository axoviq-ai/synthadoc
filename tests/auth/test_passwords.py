# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Password hashing: argon2id when its library is present, scrypt otherwise."""
from __future__ import annotations

import base64
import hashlib
import time

import pytest

from synthadoc.auth import passwords
from synthadoc.auth.passwords import AlgorithmUnavailable, Verdict

PASSWORD = "correct horse battery staple"


@pytest.fixture
def no_argon2(monkeypatch):
    monkeypatch.setattr(passwords, "_argon2", None)


def _scrypt_string(password: str, ln: int, r: int, p: int) -> str:
    salt = b"s" * 16
    digest = hashlib.scrypt(passwords.normalise(password).encode(), salt=salt, n=2 ** ln, r=r, p=p,
                            maxmem=256 * 1024 * 1024, dklen=32)
    enc = lambda raw: base64.b64encode(raw).decode().rstrip("=")  # noqa: E731
    return f"$scrypt$ln={ln},r={r},p={p}${enc(salt)}${enc(digest)}"


def test_scrypt_round_trip_and_wrong_password(no_argon2):
    stored = passwords.hash_password(PASSWORD)
    assert passwords.verify_password(PASSWORD, stored) == Verdict(True, False)
    assert passwords.verify_password(PASSWORD + "x", stored) == Verdict(False, False)


def test_argon2_round_trip():
    pytest.importorskip("argon2")
    stored = passwords.hash_password(PASSWORD)
    assert passwords.verify_password(PASSWORD, stored) == Verdict(True, False)
    assert passwords.verify_password("not " + PASSWORD, stored).ok is False


def test_hashes_have_the_documented_prefix_and_parameters(monkeypatch):
    monkeypatch.setattr(passwords, "_argon2", None)
    assert passwords.hash_password(PASSWORD).startswith("$scrypt$ln=16,r=8,p=2$")
    monkeypatch.undo()
    pytest.importorskip("argon2")
    assert passwords.hash_password(PASSWORD).startswith("$argon2id$v=19$m=19456,t=2,p=1$")


def test_salts_differ(no_argon2):
    assert passwords.hash_password(PASSWORD) != passwords.hash_password(PASSWORD)


def test_a_hash_from_either_algorithm_verifies_when_both_are_available(monkeypatch):
    pytest.importorskip("argon2")
    with monkeypatch.context() as m:
        m.setattr(passwords, "_argon2", None)
        scrypt_hash = passwords.hash_password(PASSWORD)
    argon_hash = passwords.hash_password(PASSWORD)
    assert passwords.verify_password(PASSWORD, scrypt_hash).ok
    assert passwords.verify_password(PASSWORD, argon_hash).ok


def test_argon2_hash_without_the_library_is_an_error_not_a_wrong_password(monkeypatch):
    pytest.importorskip("argon2")
    stored = passwords.hash_password(PASSWORD)
    monkeypatch.setattr(passwords, "_argon2", None)
    with pytest.raises(AlgorithmUnavailable):
        passwords.verify_password(PASSWORD, stored)


def test_needs_rehash_for_weaker_parameters_and_for_scrypt_when_argon2_exists(monkeypatch):
    weaker = _scrypt_string(PASSWORD, 14, 8, 2)
    with monkeypatch.context() as m:
        m.setattr(passwords, "_argon2", None)
        assert passwords.verify_password(PASSWORD, weaker) == Verdict(True, True)
        current = passwords.hash_password(PASSWORD)
        assert passwords.verify_password(PASSWORD, current).needs_rehash is False
    pytest.importorskip("argon2")
    assert passwords.verify_password(PASSWORD, current) == Verdict(True, True)
    lighter = passwords._argon2.PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash(PASSWORD)
    assert passwords.verify_password(PASSWORD, lighter) == Verdict(True, True)


@pytest.mark.parametrize("stored", [
    "",
    "plain text",
    "$scrypt$ln=40,r=8,p=2$c2FsdHNhbHRzYWx0c2FsdA$aGFzaGhhc2hoYXNoaGFzaGhhc2hoYXNoaGFzaGhhc2g",
    "$scrypt$ln=16,r=1000,p=1000$c2FsdHNhbHRzYWx0c2FsdA$aGFzaGhhc2hoYXNoaGFzaGhhc2hoYXNoaGFzaGhhc2g",
    "$scrypt$ln=16,r=8,p=2$!!!$???",
    "$scrypt$ln=16,r=8,p=2$c2FsdA$aGFzaA",
    "$argon2id$v=19$m=99999999,t=2,p=1$c2FsdHNhbHRzYWx0$aGFzaGhhc2hoYXNoaGFzaGhhc2g",
    "$argon2id$v=19$m=19456,t=2,p=1$truncated",
])
def test_malformed_and_out_of_bounds_hashes_are_refused_quickly(stored):
    started = time.perf_counter()
    assert passwords.verify_password(PASSWORD, stored) == Verdict(False, False)
    assert time.perf_counter() - started < 1.0


def test_unicode_forms_verify_the_same(no_argon2):
    stored = passwords.hash_password("café au lait 2026")
    assert passwords.verify_password("café au lait 2026", stored).ok


def test_verify_dummy_takes_time_comparable_to_a_real_verify(no_argon2):
    stored = passwords.hash_password(PASSWORD)
    started = time.perf_counter()
    passwords.verify_password(PASSWORD, stored)
    real = time.perf_counter() - started
    passwords.verify_dummy("anything")           # first call may build its hash
    started = time.perf_counter()
    passwords.verify_dummy("anything")
    dummy = time.perf_counter() - started
    assert real / 3 < dummy < real * 3
