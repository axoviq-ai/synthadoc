# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""A file the owner locked down (config.toml at mode 600) must not come back readable by other
accounts after a restore. Modes only exist on POSIX systems."""
from __future__ import annotations

import os
import stat
import sys
import zipfile

import pytest

from synthadoc.core.backup_engine import extract_backup

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="no POSIX file modes")


def _zip(path, entries):
    """entries: name -> (bytes, mode or None). None leaves the mode out, as a Windows zip does."""
    with zipfile.ZipFile(path, "w") as zf:
        for name, (data, mode) in entries.items():
            info = zipfile.ZipInfo(name)
            if mode is not None:
                info.create_system = 3
                info.external_attr = (stat.S_IFREG | mode) << 16
            else:
                info.create_system = 0      # made on Windows: the zip carries no POSIX mode
            zf.writestr(info, data)
    return path


def _mode(path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


def test_an_owner_only_file_comes_back_owner_only(tmp_path):
    z = _zip(tmp_path / "b.zip", {".synthadoc/config.toml": (b"port = 1\n", 0o600)})
    old = os.umask(0o022)
    try:
        root = extract_backup(z, tmp_path / "out", "w")
    finally:
        os.umask(old)
    assert _mode(root / ".synthadoc" / "config.toml") == 0o600


def test_restoring_over_a_file_narrows_it_to_the_backed_up_mode(tmp_path):
    target = tmp_path / "out" / "w" / ".synthadoc"
    target.mkdir(parents=True)
    (target / "config.toml").write_text("old", encoding="utf-8")
    os.chmod(target / "config.toml", 0o644)
    z = _zip(tmp_path / "b.zip", {".synthadoc/config.toml": (b"port = 1\n", 0o600)})
    extract_backup(z, tmp_path / "out", "w")
    assert _mode(target / "config.toml") == 0o600


def test_a_file_is_never_made_wider_than_a_new_file_would_be(tmp_path):
    """A zip made on Windows, or with a loose mode, must not make a file world-writable."""
    z = _zip(tmp_path / "b.zip", {"wiki/a.md": (b"# a", 0o666), "wiki/b.md": (b"# b", 0o777)})
    old = os.umask(0o022)
    try:
        root = extract_backup(z, tmp_path / "out", "w")
    finally:
        os.umask(old)
    assert _mode(root / "wiki" / "a.md") == 0o644
    assert _mode(root / "wiki" / "b.md") == 0o644


def test_a_zip_without_modes_restores_as_before(tmp_path):
    z = _zip(tmp_path / "b.zip", {"wiki/a.md": (b"# a", None)})
    old = os.umask(0o022)
    try:
        root = extract_backup(z, tmp_path / "out", "w")
    finally:
        os.umask(old)
    assert _mode(root / "wiki" / "a.md") == 0o644


def test_setuid_and_other_special_bits_are_not_restored(tmp_path):
    z = _zip(tmp_path / "b.zip", {"hooks/run.sh": (b"#!/bin/sh\n", 0o4755)})
    root = extract_backup(z, tmp_path / "out", "w")
    assert not (os.stat(root / "hooks" / "run.sh").st_mode & (stat.S_ISUID | stat.S_ISGID))
