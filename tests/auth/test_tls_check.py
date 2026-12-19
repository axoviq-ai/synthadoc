# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Startup checks for ``[server] tls_cert`` / ``tls_key`` and the certificate date."""
from __future__ import annotations

import asyncio
import concurrent.futures
import os
import stat
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from synthadoc.auth import tls
from synthadoc.auth.tls import (TlsError, certificate_days_left, check_tls,
                                warn_expiring_certificate, watch_certificate)
from synthadoc.config import AgentConfig, AgentsConfig, AuthConfig, Config, ServerConfig
from tests.security.tls_fixtures import make_tls_pair

def _cfg(cert="", key="", enforce=True):
    return Config(agents=AgentsConfig(default=AgentConfig(provider="gemini", model="m")),
                  server=ServerConfig(tls_cert=str(cert), tls_key=str(key)),
                  auth=AuthConfig(enforce=enforce))


def _refused(cfg, *words):
    with pytest.raises(TlsError) as exc:
        check_tls(cfg)
    text = (exc.value.message + " " + exc.value.hint).lower()
    for w in words:
        assert w.lower() in text, (w, text)
    return exc.value


def test_off_is_silent():
    check_tls(_cfg())


def test_good_pair_passes(tmp_path):
    cert, key = make_tls_pair(tmp_path)
    check_tls(_cfg(cert, key))


def test_full_chain_file_passes(tmp_path):
    cert, key = make_tls_pair(tmp_path, chain=True)
    assert cert.read_text().count("BEGIN CERTIFICATE") == 2
    check_tls(_cfg(cert, key))


def test_path_with_spaces_and_non_ascii_passes(tmp_path):
    cert, key = make_tls_pair(tmp_path / "Zoë Lee certs")
    check_tls(_cfg(cert, key))


def test_enforcement_off_is_refused_and_names_both_fixes(tmp_path):
    cert, key = make_tls_pair(tmp_path)
    _refused(_cfg(cert, key, enforce=False), "[auth] enforce", "proxy")


def test_missing_file_is_refused(tmp_path):
    cert, key = make_tls_pair(tmp_path)
    _refused(_cfg(tmp_path / "nope.pem", key), "tls_cert", "nope.pem")
    _refused(_cfg(cert, tmp_path / "nope.key"), "tls_key", "nope.key")


# Each test below uses the real file system where it can honour the case (POSIX modes, symlinks,
# a user who is not root) and stands the case in otherwise, so none is skipped on any machine.
def _real_modes() -> bool:
    return os.name == "posix"


def _can_symlink(tmp_path) -> bool:
    try:
        (tmp_path / "probe-target").write_text("x")
        (tmp_path / "probe-link").symlink_to(tmp_path / "probe-target")
        return True
    except (OSError, NotImplementedError):
        return False


def test_unreadable_file_is_refused(tmp_path, monkeypatch):
    cert, key = make_tls_pair(tmp_path)
    if _real_modes():
        key.chmod(0)
    if not (_real_modes() and not os.access(key, os.R_OK)):      # Windows, or root: stand in
        real_open = open

        def deny(path, *a, **k):
            if str(path) == str(key):
                raise PermissionError(13, "Permission denied")
            return real_open(path, *a, **k)
        monkeypatch.setattr("builtins.open", deny)
    _refused(_cfg(cert, key), "tls_key", "read")


def test_world_readable_key_is_refused(tmp_path, monkeypatch):
    cert, key = make_tls_pair(tmp_path, key_mode=0o644)
    if not _real_modes():
        _fake_world(monkeypatch, key, mode=0o100644)
    _refused(_cfg(cert, key), "readable")


def test_group_readable_key_is_allowed(tmp_path, monkeypatch):
    cert, key = make_tls_pair(tmp_path, key_mode=0o640)
    if not _real_modes():
        _fake_world(monkeypatch, key, mode=0o100640)
    check_tls(_cfg(cert, key))


def test_symlinked_key_is_judged_by_its_target(tmp_path, monkeypatch):
    cert, key = make_tls_pair(tmp_path / "real", key_mode=0o644)
    if _real_modes() and _can_symlink(tmp_path):
        link = tmp_path / "link.key"
        link.symlink_to(key)
    else:                                  # no real links or modes here: the link is stood in
        link = tmp_path / "link.key"
        link.write_bytes(key.read_bytes())
        _fake_world(monkeypatch, link, resolved=str(key), mode=0o100644)
    _refused(_cfg(cert, link), "readable")


# The mode rules below run everywhere: the file mode and the platform are stood in for.
def _fake_world(monkeypatch, key, resolved=None, mode=0o100644):
    monkeypatch.setattr(tls, "_IS_POSIX", True)
    real_stat = os.stat
    monkeypatch.setattr(tls.os, "stat", lambda p, *a, **k: SimpleNamespace(st_mode=mode)
                        if str(p) == str(key) else real_stat(p, *a, **k))
    if resolved is not None:
        real_realpath = os.path.realpath
        monkeypatch.setattr(tls.os.path, "realpath", lambda p, *a, **k: resolved
                            if str(p) == str(key) else real_realpath(p, *a, **k))


def test_run_secrets_path_skips_the_mode_check(tmp_path, monkeypatch):
    cert, key = make_tls_pair(tmp_path)
    _fake_world(monkeypatch, key, resolved="/run/secrets/tls.key")
    check_tls(_cfg(cert, key))


def test_link_under_run_secrets_to_a_world_readable_file_elsewhere_is_refused(tmp_path, monkeypatch):
    cert, key = make_tls_pair(tmp_path)
    _fake_world(monkeypatch, key, resolved="/home/someone/tls.key")   # the link resolves outside
    _refused(_cfg(cert, key), "readable")


def test_world_readable_mode_is_refused_on_any_platform(tmp_path, monkeypatch):
    cert, key = make_tls_pair(tmp_path)
    _fake_world(monkeypatch, key, mode=0o100604)
    _refused(_cfg(cert, key), "readable")


def test_world_writable_mode_is_refused_on_any_platform(tmp_path, monkeypatch):
    cert, key = make_tls_pair(tmp_path)
    _fake_world(monkeypatch, key, mode=0o100602)          # rw- --- -w-: anyone can replace the key
    _refused(_cfg(cert, key), "writable")


def test_group_readable_mode_is_allowed_on_any_platform(tmp_path, monkeypatch):
    cert, key = make_tls_pair(tmp_path)
    _fake_world(monkeypatch, key, mode=0o100640)
    check_tls(_cfg(cert, key))


def test_passphrase_key_is_refused_without_prompting(tmp_path):
    cert, key = make_tls_pair(tmp_path, key_password=b"secret")
    with concurrent.futures.ThreadPoolExecutor(1) as pool:
        # A terminal prompt would hang here; the future times out instead of returning.
        exc = pool.submit(lambda: _refused(_cfg(cert, key), "passphrase")).result(timeout=10)
    assert isinstance(exc, TlsError)


def test_mismatched_pair_is_refused(tmp_path):
    cert, _ = make_tls_pair(tmp_path / "a")
    _, other_key = make_tls_pair(tmp_path / "b")
    _refused(_cfg(cert, other_key), "match")


def test_garbage_files_are_refused(tmp_path):
    cert, key = make_tls_pair(tmp_path)
    cert.write_text("not a certificate")
    _refused(_cfg(cert, key), "tls_cert")


def test_a_garbage_key_names_tls_key_not_tls_cert(tmp_path):
    """Python reports a bad cert file and a bad key file with the same message, so the
    setting named in our error must come from looking at the files."""
    cert, key = make_tls_pair(tmp_path)
    key.write_text("not a key")
    with pytest.raises(TlsError) as caught:
        check_tls(_cfg(cert, key))
    assert "tls_key" in caught.value.message and "tls_cert" not in caught.value.message


def test_a_key_file_in_the_cert_setting_names_tls_cert(tmp_path):
    cert, key = make_tls_pair(tmp_path)
    with pytest.raises(TlsError) as caught:
        check_tls(_cfg(key, key))                       # the key where the certificate belongs
    assert "tls_cert" in caught.value.message


def test_certificate_days_left(tmp_path):
    cert, _ = make_tls_pair(tmp_path / "ok", days=90)
    assert certificate_days_left(str(cert)) in (89, 90)
    old, _ = make_tls_pair(tmp_path / "old", days=-1)
    assert certificate_days_left(str(old)) < 0
    assert certificate_days_left(str(tmp_path / "missing.pem")) is None


def test_days_left_is_none_without_cryptography(tmp_path, monkeypatch):
    cert, _ = make_tls_pair(tmp_path)
    import builtins
    real = builtins.__import__

    def deny(name, *a, **k):
        if name.startswith("cryptography"):
            raise ImportError(name)
        return real(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", deny)
    assert certificate_days_left(str(cert)) is None


def test_warns_within_14_days_only(tmp_path, caplog):
    soon, skey = make_tls_pair(tmp_path / "soon", days=5)
    later, lkey = make_tls_pair(tmp_path / "later", days=90)
    with caplog.at_level("WARNING"):
        assert warn_expiring_certificate(_cfg(soon, skey)) is True
    assert any("restart" in m.lower() for m in caplog.messages)
    caplog.clear()
    with caplog.at_level("WARNING"):
        assert warn_expiring_certificate(_cfg(later, lkey)) is False
    assert not caplog.messages
    assert warn_expiring_certificate(_cfg()) is False           # TLS off


def test_an_expired_certificate_is_a_warning_not_a_refusal(tmp_path, caplog):
    cert, key = make_tls_pair(tmp_path, days=-2)
    check_tls(_cfg(cert, key))                                   # still starts
    with caplog.at_level("WARNING"):
        assert warn_expiring_certificate(_cfg(cert, key)) is True
    assert any("expired" in m.lower() for m in caplog.messages)


def test_watch_certificate_warns_now_and_daily(tmp_path, caplog):
    cert, key = make_tls_pair(tmp_path, days=5)
    cfg = _cfg(cert, key)
    waits = []

    async def fake_sleep(seconds):
        waits.append(seconds)
        if len(waits) == 3:
            raise asyncio.CancelledError

    with caplog.at_level("WARNING"), pytest.raises(asyncio.CancelledError):
        asyncio.run(watch_certificate(cfg, interval=86400, sleep=fake_sleep))
    assert waits == [86400, 86400, 86400]
    assert len([m for m in caplog.messages if "restart" in m.lower()]) == 3
