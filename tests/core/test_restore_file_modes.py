# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""A file the owner locked down (config.toml at mode 600) must not come back readable by other
accounts after a restore.

The rule is plain arithmetic on mode numbers (`narrowed_mode`), so it is tested on every system.
What a restore does with the result depends on the system: where files have owner, group and other
access bits it applies them; where they do not (Windows) it changes nothing. Each test states the
outcome for the system it runs on instead of skipping."""
from __future__ import annotations

import os
import stat
import zipfile

import pytest

from synthadoc.core import backup_engine
from synthadoc.core.backup_engine import extract_backup, narrowed_mode


def _info(mode: int | None, name: str = "f") -> zipfile.ZipInfo:
    """A zip entry as made on Linux or macOS (mode) or on Windows (None: no POSIX mode)."""
    info = zipfile.ZipInfo(name)
    if mode is None:
        info.create_system = 0
    else:
        info.create_system = 3
        info.external_attr = (stat.S_IFREG | mode) << 16
    return info


def _zip(path, entries):
    """entries: name -> (bytes, mode or None)."""
    with zipfile.ZipFile(path, "w") as zf:
        for name, (data, mode) in entries.items():
            zf.writestr(_info(mode, name), data)
    return path


# ── the rule, on every system ────────────────────────────────────────────────

@pytest.mark.parametrize("current, stored, expected", [
    (0o644, 0o600, 0o600),     # an owner-only file comes back owner-only
    (0o600, 0o644, 0o600),     # a file is never made wider than it is
    (0o644, 0o666, 0o644),     # a loose stored mode does not widen a new file
    (0o644, 0o777, 0o644),
    (0o755, 0o755, 0o755),
    (0o4755, 0o4755, 0o755),   # setuid, setgid and sticky are never restored
    (0o777, 0o7777, 0o777),
])
def test_narrowed_mode(current, stored, expected):
    assert narrowed_mode(current, _info(stored)) == expected


def test_a_zip_with_no_mode_leaves_the_file_as_it_is():
    assert narrowed_mode(0o644, _info(None)) is None


def test_an_entry_with_an_empty_mode_leaves_the_file_as_it_is():
    info = zipfile.ZipInfo("f")
    info.create_system = 3          # made on Linux, but no mode recorded
    assert narrowed_mode(0o644, info) is None


# ── what a restore does with it ──────────────────────────────────────────────

def _spy_chmod(monkeypatch):
    calls = []
    monkeypatch.setattr(backup_engine.os, "chmod", lambda path, mode: calls.append((path, mode)))
    return calls


def test_on_a_system_with_modes_a_restore_applies_the_narrowed_mode(monkeypatch, tmp_path):
    monkeypatch.setattr(backup_engine, "_has_posix_modes", lambda: True)
    calls = _spy_chmod(monkeypatch)
    z = _zip(tmp_path / "b.zip", {".synthadoc/config.toml": (b"port = 1\n", 0o600)})
    root = extract_backup(z, tmp_path / "out", "w")
    assert (root / ".synthadoc" / "config.toml").read_bytes() == b"port = 1\n"
    assert [(p.name, m) for p, m in calls] == [("config.toml", 0o600)]


def test_on_a_system_without_modes_a_restore_changes_no_mode(monkeypatch, tmp_path):
    monkeypatch.setattr(backup_engine, "_has_posix_modes", lambda: False)
    calls = _spy_chmod(monkeypatch)
    z = _zip(tmp_path / "b.zip", {".synthadoc/config.toml": (b"port = 1\n", 0o600)})
    root = extract_backup(z, tmp_path / "out", "w")
    assert (root / ".synthadoc" / "config.toml").read_bytes() == b"port = 1\n"
    assert calls == []


def test_a_real_restore_keeps_an_owner_only_file_owner_only(tmp_path):
    z = _zip(tmp_path / "b.zip", {".synthadoc/config.toml": (b"port = 1\n", 0o600),
                                  "wiki/a.md": (b"# a", 0o666)})
    root = extract_backup(z, tmp_path / "out", "w")
    config = root / ".synthadoc" / "config.toml"
    assert config.read_bytes() == b"port = 1\n"
    if backup_engine._has_posix_modes():
        assert stat.S_IMODE(os.stat(config).st_mode) & 0o077 == 0
        assert stat.S_IMODE(os.stat(root / "wiki" / "a.md").st_mode) & 0o022 == 0
    else:
        assert (root / "wiki" / "a.md").read_bytes() == b"# a"   # Windows: nothing to narrow


def test_a_real_restore_over_a_wider_file_narrows_it(tmp_path):
    target = tmp_path / "out" / "w" / ".synthadoc"
    target.mkdir(parents=True)
    (target / "config.toml").write_text("old", encoding="utf-8")
    if backup_engine._has_posix_modes():
        os.chmod(target / "config.toml", 0o644)
    z = _zip(tmp_path / "b.zip", {".synthadoc/config.toml": (b"port = 1\n", 0o600)})
    extract_backup(z, tmp_path / "out", "w")
    assert (target / "config.toml").read_bytes() == b"port = 1\n"
    if backup_engine._has_posix_modes():
        assert stat.S_IMODE(os.stat(target / "config.toml").st_mode) == 0o600
