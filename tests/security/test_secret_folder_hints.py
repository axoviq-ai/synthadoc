# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""When the secret folder is refused, the message must say which folder, which users, and the fix.

Found on a real Linux host: a root-owned ``/state`` with sign-in on gave only "Secret storage
failed." and "Secret storage location is not permitted.", naming nothing. The user ids are
stood in with monkeypatching, so these run on every platform with no skips.
"""
from __future__ import annotations

import os
import sys

import pytest

from synthadoc.security import paths as P

WINDOWS = sys.platform == "win32"


@pytest.fixture
def wiki(tmp_path):
    w = tmp_path / "wikis" / "w1"
    w.mkdir(parents=True)
    return w


def _as_uid(monkeypatch, uid):
    monkeypatch.setattr(os, "getuid", lambda: uid, raising=False)


def test_hint_for_a_folder_another_user_owns_names_both_users_and_the_fix(tmp_path):
    hint = P.uid_hint(tmp_path / "auth", owner=1000, me=0, in_container=True)
    assert str(tmp_path / "auth") in hint
    assert "uid 1000" in hint and "uid 0" in hint
    assert "docker exec --user 1000" in hint and "chown" in hint


def test_hint_for_a_folder_this_user_cannot_write_says_who_must_own_it(tmp_path):
    hint = P.uid_hint(tmp_path, owner=1000, me=1001, in_container=True)
    assert "uid 1000" in hint and "uid 1001" in hint
    assert "chown -R 1001" in hint and "docker exec --user 1000" in hint


def test_hint_outside_a_container_does_not_mention_docker(tmp_path):
    hint = P.uid_hint(tmp_path, owner=0, me=1001, in_container=False)
    assert "docker" not in hint.lower() and "chown -R 1001" in hint


def test_a_state_folder_that_cannot_be_written_explains_itself(tmp_path, wiki, monkeypatch):
    """The home exists (a mounted volume) but cannot hold the ``auth`` folder."""
    home = tmp_path / "state"
    home.mkdir()
    monkeypatch.setenv("SYNTHADOC_HOME", str(home))
    _as_uid(monkeypatch, 1001)
    real_mkdir = type(home).mkdir

    def refuse(self, *a, **k):
        if self.name == "auth":
            raise PermissionError(13, "Permission denied", str(self))
        return real_mkdir(self, *a, **k)

    monkeypatch.setattr(type(home), "mkdir", refuse)
    with pytest.raises(P.SecretPathError) as err:
        P.secret_dir("auth", P.ensure_wiki_id(wiki), wiki_root=wiki)
    assert str(home) in err.value.hint
    if not WINDOWS:                                 # Windows has no user ids to name
        assert "uid 1001" in err.value.hint
    assert "Permission denied" not in err.value.hint          # the raw detail stays in the log
    assert str(err.value) == P.SecretPathError.public_message  # the public message is unchanged


def test_a_folder_owned_by_someone_else_explains_itself(tmp_path, wiki, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path / "home"))
    wid = P.ensure_wiki_id(wiki)
    folder = P.secret_dir("auth", wid, wiki_root=wiki)
    if WINDOWS:
        from synthadoc.security import _winacl
        system_sid = bytes([1, 1, 0, 0, 0, 0, 0, 5, 18, 0, 0, 0])      # S-1-5-18, LocalSystem
        monkeypatch.setattr(_winacl, "_owner_sid", lambda path: system_sid)
    else:
        real = os.getuid()
        _as_uid(monkeypatch, real + 1)
    with pytest.raises(P.SecretPathError) as err:
        P.secret_dir("auth", wid, wiki_root=wiki)
    assert str(folder.parent) in err.value.hint or str(folder) in err.value.hint
    if not WINDOWS:
        assert f"uid {real}" in err.value.hint and f"uid {real + 1}" in err.value.hint


@pytest.mark.parametrize("owner", [0, 65534])      # root, or the unmapped "nobody" Podman shows
def test_a_folder_a_container_engine_made_is_fixed_with_chown_not_by_running_as_its_owner(tmp_path, owner):
    hint = P.uid_hint(tmp_path / "state", owner=owner, me=1001, in_container=True)
    assert f"uid {owner}" in hint and "uid 1001" in hint and "chown -R 1001" in hint
    assert "docker exec --user" not in hint and "Run the command as that user" not in hint


def test_a_real_other_user_is_still_offered_running_as_that_user(tmp_path):
    hint = P.uid_hint(tmp_path / "state", owner=1000, me=0, in_container=True)
    assert "docker exec --user 1000" in hint
