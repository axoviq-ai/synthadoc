# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""A folder the process cannot write is explained with both user ids and a fix, not a
traceback. Uses real permissions where the platform has them."""
import os
from pathlib import Path

from typer.testing import CliRunner

from synthadoc.cli import _ownership as own
from synthadoc.cli.main import app

runner = CliRunner()


def test_a_missing_folder_is_judged_by_its_closest_existing_parent(tmp_path):
    assert own.nearest_existing(tmp_path / "a" / "b") == tmp_path


def test_a_writable_folder_is_fine(tmp_path):
    assert own.cannot_write(tmp_path / "new") is False


def test_where_permissions_are_not_user_ids_nothing_is_blocked(monkeypatch, tmp_path):
    monkeypatch.delattr(own.os, "geteuid", raising=False)
    assert own.cannot_write(tmp_path) is False
    assert "permissions" in own.not_writable_hint(tmp_path)


def _as_other_user(monkeypatch, tmp_path, *, container, owner=1001):
    """A folder owned by someone else, as the kernel would report it. Real chown needs root,
    so the owner and the access check are stood in for."""
    monkeypatch.setattr(own.os, "geteuid", lambda: 1000, raising=False)
    monkeypatch.setattr(own.os, "access", lambda p, mode: False)
    monkeypatch.setattr(own, "_in_container", lambda: container)
    real_stat = Path.stat

    class _Stat:
        def __init__(self, st): self._st = st
        st_uid = owner
        def __getattr__(self, name): return getattr(self._st, name)

    monkeypatch.setattr(Path, "stat", lambda self, **kw: _Stat(real_stat(self, **kw)))


def test_the_hint_names_both_users_and_both_fixes_in_a_container(monkeypatch, tmp_path):
    _as_other_user(monkeypatch, tmp_path, container=True)
    text = own.not_writable_hint(tmp_path)
    assert "uid 1001" in text and "uid 1000" in text
    assert "--user $(id -u):$(id -g)" in text and "chown -R 1000:1000" in text
    assert "Docker Desktop" in text


def test_outside_a_container_the_hint_does_not_talk_about_docker(monkeypatch, tmp_path):
    _as_other_user(monkeypatch, tmp_path, container=False)
    text = own.not_writable_hint(tmp_path)
    assert "uid 1001" in text and "docker" not in text.lower() and "chown" in text


def test_install_into_a_folder_it_cannot_write_says_why_and_leaves_nothing(monkeypatch, tmp_path):
    _as_other_user(monkeypatch, tmp_path, container=True)
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path / "home"))
    # The registry path is fixed when the module is imported, so the setting above is too late:
    # without this the test reads the real registry and fails on a machine that has the wiki.
    monkeypatch.setattr("synthadoc.cli.install._REGISTRY", tmp_path / "home" / "wikis.json")
    result = runner.invoke(app, ["install", "history-of-computing", "--target", str(tmp_path),
                                 "--demo"])
    assert result.exit_code == 1
    assert "ERR-WIKI-003" in result.output and "--user" in result.output
    assert "Traceback" not in result.output
    assert not (tmp_path / "history-of-computing").exists()


def test_a_root_owned_folder_is_explained_as_one_docker_made_not_fixed_with_user(monkeypatch, tmp_path):
    """Docker makes a missing host folder as root; --user cannot help (it is already in effect)."""
    _as_other_user(monkeypatch, tmp_path, container=True, owner=0)
    monkeypatch.setattr(own.os, "geteuid", lambda: 1001, raising=False)
    text = own.not_writable_hint(tmp_path)
    assert "uid 0" in text and "uid 1001" in text
    assert "creates a missing host folder as root" in text           # says where the folder came from
    assert "mkdir" in text and "sudo chown -R 1001" in text
    assert "--user 0:0" in text and "rootless" in text.lower()
    assert "run the container as the folder's owner" not in text


def test_the_rootless_advice_comes_first_and_says_not_to_chown_there(monkeypatch, tmp_path):
    """Under rootless Docker the folder is the user's own: chowning it to uid 1000 would give it away."""
    _as_other_user(monkeypatch, tmp_path, container=True, owner=0)
    monkeypatch.setattr(own.os, "geteuid", lambda: 1001, raising=False)
    text = own.not_writable_hint(tmp_path)
    assert text.index("--user 0:0") < text.index("sudo chown")
    assert "do not chown" in text.lower()
