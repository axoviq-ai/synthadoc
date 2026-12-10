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


# ------------------------------------------------ the marker that says the admin listener is up

def test_marker_round_trip_and_liveness(tmp_path):
    marker = tmp_path / "admin.pid"
    assert admin_key.marker_path(tmp_path) == tmp_path / ".synthadoc" / "admin.pid"
    admin_key.write_marker(marker)
    assert marker.read_text().strip().isdigit()
    (tmp_path / ".synthadoc").mkdir()
    admin_key.write_marker(admin_key.marker_path(tmp_path))
    assert admin_key.listener_running(tmp_path) is True          # this very process
    admin_key.remove_marker(admin_key.marker_path(tmp_path))
    admin_key.remove_marker(admin_key.marker_path(tmp_path))     # idempotent
    assert admin_key.listener_running(tmp_path) is False


def test_a_finished_process_and_garbage_are_not_a_running_listener(tmp_path):
    import subprocess
    done = subprocess.Popen([sys.executable, "-c", "pass"])
    done.wait()
    (tmp_path / ".synthadoc").mkdir()
    marker = admin_key.marker_path(tmp_path)
    marker.write_text(str(done.pid))
    assert admin_key.listener_running(tmp_path) is False
    for junk in ("", "abc", "-5", "0", "99999999999999999999"):
        marker.write_text(junk)
        assert admin_key.listener_running(tmp_path) is False


def test_pid_alive_never_signals_the_process():
    """On Windows os.kill(pid, 0) would terminate it: the check must only query."""
    import os
    assert admin_key.pid_alive(os.getpid()) is True
