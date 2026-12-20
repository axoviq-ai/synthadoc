# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""The local admin key: made once, kept outside the wiki, compared in constant time."""
from __future__ import annotations

import re
import stat
import sys
from unittest.mock import patch

import pytest

from synthadoc.auth import admin_key
from synthadoc.auth.admin_key import (ADMIN_KEY_NAME, PREFIX, AdminKeyAuthenticator,
                                      ensure_admin_key, generate_admin_key)
from synthadoc.auth.keys import SCOPES
from synthadoc.security import paths
from synthadoc.security.secret_store import Secret, SecretStoreError

SHAPE = re.compile(r"^sda_[A-Za-z0-9_-]{43}$")


@pytest.fixture
def wiki(tmp_wiki, tmp_path_factory, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path_factory.mktemp("home") / "home"))
    monkeypatch.delenv("SYNTHADOC_SECRET_AUTH_ADMIN_KEY", raising=False)
    monkeypatch.delenv("SYNTHADOC_SECRET_AUTH_ADMIN_KEY_FILE", raising=False)
    return tmp_wiki


def test_a_new_key_has_the_documented_shape():
    key = generate_admin_key()
    assert SHAPE.match(key) and key.startswith(PREFIX)
    assert generate_admin_key() != key


def test_ensure_creates_once_owner_only_and_never_overwrites(wiki):
    first = ensure_admin_key(wiki)
    assert first.created and first.path is not None and first.path.name == ADMIN_KEY_NAME
    assert wiki not in first.path.parents                       # outside the wiki folder
    if sys.platform != "win32":
        assert stat.S_IMODE(first.path.stat().st_mode) == 0o600
    again = ensure_admin_key(wiki)
    assert not again.created and again.path == first.path
    assert again.secret.reveal() == first.secret.reveal()
    assert SHAPE.match(first.secret.reveal().decode())


def test_the_value_is_never_in_repr_or_the_status_path(wiki):
    status = ensure_admin_key(wiki)
    value = status.secret.reveal().decode()
    assert value not in repr(status) and value not in str(status) and value not in str(status.path)


def _authenticator(value: bytes | None, wiki_id="w1"):
    return AdminKeyAuthenticator(wiki_id, None if value is None else Secret(value))


@pytest.mark.asyncio
async def test_authenticate_right_wrong_empty_and_unset():
    key = generate_admin_key()
    auth = _authenticator(key.encode())
    assert await auth.authenticate(key, "127.0.0.1") is not None
    for bad in ("", "sda_wrong", key[:-1], key + "x", "sd_0123456789ab_" + "e" * 64):
        assert await auth.authenticate(bad, None) is None
    assert await _authenticator(None).authenticate(key, None) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", [b"\n", b"\r\n", b"  \r\n"])
async def test_a_hand_edited_file_with_newline_crlf_or_bom_still_matches(suffix):
    key = generate_admin_key()
    for stored in (key.encode() + suffix, b"\xef\xbb\xbf" + key.encode() + suffix):
        assert await _authenticator(stored).authenticate(key, None) is not None


@pytest.mark.asyncio
async def test_the_principal_holds_every_scope_and_its_subject_is_local_admin_admin():
    key = generate_admin_key()
    principal = await _authenticator(key.encode(), "wiki-9").authenticate(key, None)
    assert principal.type == "local_admin" and principal.role == "admin"
    assert principal.scopes == frozenset(SCOPES) and principal.wiki_id == "wiki-9"
    assert principal.subject == "local_admin:admin"


@pytest.mark.asyncio
async def test_wrong_and_missing_cost_about_the_same():
    key = generate_admin_key()
    calls = []
    real = admin_key.hmac.compare_digest

    def counting(a, b):
        calls.append(1)
        return real(a, b)

    with patch.object(admin_key.hmac, "compare_digest", counting):
        await _authenticator(key.encode()).authenticate("sda_wrong", None)
        wrong = len(calls)
        calls.clear()
        await _authenticator(None).authenticate("sda_wrong", None)
        assert len(calls) == wrong >= 1


def test_env_backend_reads_and_creates_nothing(wiki, monkeypatch):
    key = generate_admin_key()
    monkeypatch.setenv("SYNTHADOC_SECRET_AUTH_ADMIN_KEY", key)
    status = ensure_admin_key(wiki)
    assert status.path is None and not status.created and status.secret.reveal().decode() == key
    assert not (paths.secret_dir("auth", paths.ensure_wiki_id(wiki), wiki_root=wiki) / ADMIN_KEY_NAME).exists()


def test_a_malformed_env_key_is_a_startup_error_not_a_401(wiki, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_SECRET_AUTH_ADMIN_KEY", "not-a-key")
    with pytest.raises(SecretStoreError):
        ensure_admin_key(wiki)


def test_an_unusable_home_is_an_error_not_a_silent_skip(wiki, tmp_path, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", "relative/home")
    with pytest.raises(SecretStoreError):
        ensure_admin_key(wiki)


# ------------------------------------------------------------- read_admin_key (the CLI's reader)

def test_read_admin_key_never_creates_anything(wiki):
    from synthadoc.auth.admin_key import read_admin_key
    home = paths.synthadoc_home()
    assert read_admin_key(wiki) is None
    assert not (wiki / ".synthadoc" / "wiki_id").exists()
    assert not home.exists() or not any(home.rglob("*"))


def test_read_admin_key_returns_the_made_key(wiki):
    from synthadoc.auth.admin_key import read_admin_key
    made = ensure_admin_key(wiki)
    assert read_admin_key(wiki).reveal() == made.secret.reveal()


def test_read_admin_key_prefers_the_environment(wiki, monkeypatch):
    from synthadoc.auth.admin_key import read_admin_key
    ensure_admin_key(wiki)
    supplied = generate_admin_key()
    monkeypatch.setenv("SYNTHADOC_SECRET_AUTH_ADMIN_KEY", supplied)
    assert read_admin_key(wiki).reveal().decode() == supplied


def test_read_admin_key_ignores_a_malformed_key(wiki, monkeypatch):
    from synthadoc.auth.admin_key import read_admin_key
    monkeypatch.setenv("SYNTHADOC_SECRET_AUTH_ADMIN_KEY", "not-an-admin-key")
    assert read_admin_key(wiki) is None


# ------------------------------------- the server proves it holds the key (challenge-response)

CHALLENGE = "ab" * 32


def test_the_proof_is_a_keyed_hash_that_depends_on_both_key_and_challenge():
    key = generate_admin_key()
    proof = admin_key.proof(key, CHALLENGE)
    assert re.fullmatch(r"[0-9a-f]{64}", proof) and proof == admin_key.proof(key, CHALLENGE)
    assert proof != admin_key.proof(generate_admin_key(), CHALLENGE)
    assert proof != admin_key.proof(key, "cd" * 32)
    assert key not in proof


def test_the_authenticator_proves_only_with_a_key_and_a_well_formed_challenge():
    from synthadoc.security.secret_store import Secret
    key = generate_admin_key()
    auth = AdminKeyAuthenticator("w", Secret(key.encode()))
    assert auth.prove(CHALLENGE) == admin_key.proof(key, CHALLENGE)
    for bad in ("", "xyz", "AB" * 32, "ab" * 31, "ab" * 33, None):
        assert auth.prove(bad) is None
    assert AdminKeyAuthenticator("w", None).prove(CHALLENGE) is None


def test_a_key_that_cannot_be_used_is_logged_with_the_fix_not_just_the_failure(wiki, caplog):
    """The operator reads this line in `docker logs`; "Secret storage failed." alone names nothing."""
    paths.ensure_wiki_id(wiki)
    failure = SecretStoreError("cannot create it", "Give the folder to uid 1001: sudo chown -R 1001 <folder>")
    with patch.object(admin_key, "open_store", side_effect=failure), \
            caplog.at_level("ERROR", logger=admin_key.__name__):
        admin_key.load_admin_authenticator(wiki)
    assert "the local admin key cannot be used" in caplog.text
    assert "sudo chown -R 1001" in caplog.text
