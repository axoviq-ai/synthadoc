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
    (0o644, 0o400, 0o600),     # never read-only: the next restore has to write it again
    (0o644, 0o444, 0o644),
    (0o400, 0o644, 0o600),     # a read-only file on disk becomes writable for its owner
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


# ── a restore must not fail or leave a file read-only ────────────────────────

def test_a_read_only_backed_up_file_can_be_restored_twice(tmp_path):
    z = _zip(tmp_path / "b.zip", {"wiki/ro.md": (b"# one", 0o400), "wiki/b.md": (b"# b", 0o444)})
    root = extract_backup(z, tmp_path / "out", "w")
    z2 = _zip(tmp_path / "b2.zip", {"wiki/ro.md": (b"# two", 0o400), "wiki/b.md": (b"# b2", 0o444)})
    extract_backup(z2, tmp_path / "out", "w")          # must not raise PermissionError
    assert (root / "wiki" / "ro.md").read_bytes() == b"# two"
    if backup_engine._has_posix_modes():
        assert stat.S_IMODE(os.stat(root / "wiki" / "ro.md").st_mode) & 0o200, "owner can write"


def test_no_chmod_is_made_when_the_mode_would_not_change(monkeypatch, tmp_path):
    monkeypatch.setattr(backup_engine, "_has_posix_modes", lambda: True)
    calls = _spy_chmod(monkeypatch)
    z = _zip(tmp_path / "b.zip", {"wiki/a.md": (b"# a", 0o644)})
    root = extract_backup(z, tmp_path / "out", "w")
    current = stat.S_IMODE(os.stat(root / "wiki" / "a.md").st_mode)
    calls.clear()
    z2 = _zip(tmp_path / "b2.zip", {"wiki/a.md": (b"# a2", current | 0o600)})
    extract_backup(z2, tmp_path / "out", "w")
    assert calls == [] or calls[0][1] != current        # unchanged mode: nothing to do


def test_a_refused_chmod_warns_and_the_restore_goes_on(monkeypatch, tmp_path):
    """A file owned by another account can be written (group access) but not chmod-ed."""
    monkeypatch.setattr(backup_engine, "_has_posix_modes", lambda: True)

    def refuse(path, mode):
        raise PermissionError(1, "Operation not permitted")
    monkeypatch.setattr(backup_engine.os, "chmod", refuse)
    z = _zip(tmp_path / "b.zip", {"wiki/a.md": (b"# a", 0o600), "wiki/b.md": (b"# b", 0o600)})
    warnings: list[str] = []
    root = extract_backup(z, tmp_path / "out", "w", on_warning=warnings.append)
    assert (root / "wiki" / "a.md").read_bytes() == b"# a"
    assert (root / "wiki" / "b.md").read_bytes() == b"# b"     # both files restored
    assert len(warnings) == 2 and "a.md" in warnings[0] and "mode" in warnings[0].lower()


# ── folders ──────────────────────────────────────────────────────────────────

def test_restored_folders_are_made_without_write_access_for_others(monkeypatch, tmp_path):
    """Under umask 0000 (docker exec) a plain mkdir gives 777. The mode is asked for explicitly."""
    modes = []
    real_mkdir = backup_engine.Path.mkdir

    def spy(self, mode=0o777, parents=False, exist_ok=False):
        modes.append(mode)
        return real_mkdir(self, mode=mode, parents=parents, exist_ok=exist_ok)
    monkeypatch.setattr(backup_engine.Path, "mkdir", spy)
    z = _zip(tmp_path / "b.zip", {".synthadoc/extracted/deep/a.txt": (b"x", 0o644)})
    root = extract_backup(z, tmp_path / "out" / "nested", "w")
    assert modes and all(m == 0o755 for m in modes), modes
    assert (root / ".synthadoc" / "extracted" / "deep" / "a.txt").exists()


def test_restored_folders_come_back_755_under_umask_zero(tmp_path):
    z = _zip(tmp_path / "b.zip", {"wiki/sub/a.md": (b"x", 0o644)})
    old = os.umask(0)
    try:
        root = extract_backup(z, tmp_path / "out", "w")
    finally:
        os.umask(old)
    if backup_engine._has_posix_modes():
        for d in (root, root / "wiki", root / "wiki" / "sub"):
            assert stat.S_IMODE(os.stat(d).st_mode) == 0o755, d
    else:
        assert (root / "wiki" / "sub").is_dir()


# ── a file that is read-only where it is restored ────────────────────────────

def _read_only(path):
    os.chmod(path, stat.S_IREAD)         # 400 on POSIX; the read-only attribute on Windows


def test_a_restore_over_a_file_that_is_still_read_only_replaces_it(tmp_path):
    """--force onto the wiki the backup came from, where the file is still 400."""
    target = tmp_path / "out" / "w" / "wiki"
    target.mkdir(parents=True)
    (target / "ro.md").write_text("old", encoding="utf-8")
    (target / "also.md").write_text("old", encoding="utf-8")
    _read_only(target / "ro.md")
    z = _zip(tmp_path / "b.zip", {"wiki/ro.md": (b"new", 0o400), "wiki/also.md": (b"new", 0o644)})
    extract_backup(z, tmp_path / "out", "w")            # must not raise, or stop half way
    assert (target / "ro.md").read_bytes() == b"new"
    assert (target / "also.md").read_bytes() == b"new"


def test_a_read_only_file_that_cannot_be_chmoded_is_replaced_instead(monkeypatch, tmp_path):
    """A read-only file of another account: its mode cannot be changed, but the folder is ours."""
    target = tmp_path / "out" / "w" / "wiki"
    target.mkdir(parents=True)
    (target / "ro.md").write_text("old", encoding="utf-8")
    _read_only(target / "ro.md")
    real_chmod, real_unlink = os.chmod, backup_engine.Path.unlink

    def refuse(path, mode):
        raise PermissionError(1, "Operation not permitted")

    def unlink_readonly(self, *a, **kw):                 # Windows refuses to delete a read-only file
        real_chmod(self, stat.S_IWRITE | stat.S_IREAD)
        return real_unlink(self, *a, **kw)
    monkeypatch.setattr(backup_engine.os, "chmod", refuse)
    monkeypatch.setattr(backup_engine.Path, "unlink", unlink_readonly)
    z = _zip(tmp_path / "b.zip", {"wiki/ro.md": (b"new", 0o644)})
    extract_backup(z, tmp_path / "out", "w")
    assert (target / "ro.md").read_bytes() == b"new"
