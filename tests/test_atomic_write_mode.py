# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""atomic_write_text must not widen who can write a file.

It writes a new file and swaps it in, so the result used to follow the process umask. Under
``docker exec`` the umask can be 0000, which turned a 644 ``config.toml`` into 666 and let any
local account edit ``[auth] enforce`` or ``tls_cert`` for the next start.
"""
from synthadoc import utils


def test_an_existing_file_keeps_its_mode():
    assert utils._new_file_mode(existing_mode=0o600, created_mode=0o666) == 0o600
    assert utils._new_file_mode(existing_mode=0o644, created_mode=0o666) == 0o644


def test_a_new_file_is_never_group_or_other_writable_whatever_the_umask():
    assert utils._new_file_mode(existing_mode=None, created_mode=0o666) == 0o644  # umask 0000
    assert utils._new_file_mode(existing_mode=None, created_mode=0o644) == 0o644  # umask 0022


def test_a_new_file_still_honours_a_stricter_umask():
    assert utils._new_file_mode(existing_mode=None, created_mode=0o600) == 0o600  # umask 0077


def test_the_write_applies_the_mode_to_the_file_it_swaps_in(tmp_path, monkeypatch):
    target = tmp_path / "config.toml"
    target.write_text("old", encoding="utf-8")
    applied = []
    monkeypatch.setattr(utils, "_apply_mode", lambda path, mode: applied.append((path.name, mode)))
    monkeypatch.setattr(utils, "_existing_mode", lambda path: 0o640 if path.name == "config.toml" else 0o666)
    utils.atomic_write_text(target, "new")
    assert target.read_text(encoding="utf-8") == "new"
    assert applied == [("config.tmp", 0o640)]
