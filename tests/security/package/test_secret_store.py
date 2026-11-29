# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""Acceptance tests for ``synthadoc.security.secret_store`` (interface spec section 2).

Stdlib, ``filelock`` and pytest only, so the lean CI job runs this on every supported
Python version and on Linux, macOS and Windows. Platform-specific assertions (POSIX modes,
the Windows ACL) are real tests on their own platform, not skips of a shared one.
"""
from __future__ import annotations

import copy
import os
import pickle
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from synthadoc.security import paths
from synthadoc.security import secret_store as S
from synthadoc.security.secret_store import (
    Secret, SecretRef, SecretStoreError, env_or_file, open_store,
)

WINDOWS = sys.platform == "win32"
REPO = Path(__file__).resolve().parents[3]
VALID_ID = "0123abcd-0123-4abc-8abc-0123456789ab"


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    h = tmp_path / "home"
    monkeypatch.setenv("SYNTHADOC_HOME", str(h))
    return h


@pytest.fixture
def wiki(tmp_path) -> Path:
    w = tmp_path / "wikis" / "w1"
    w.mkdir(parents=True)
    return w


@pytest.fixture
def wiki_id(wiki, home) -> str:
    return paths.ensure_wiki_id(wiki)


@pytest.fixture
def store(wiki, home, wiki_id):
    return open_store(wiki_root=wiki)


def ref(wiki_id: str, name: str = "token", area: str = "peers") -> SecretRef:
    return SecretRef(area, wiki_id, name)


# ----------------------------------------------------------------------------- Secret

def test_a_secret_never_shows_its_value():
    s = Secret(b"hunter2-very-secret")
    for text in (repr(s), str(s), f"{s}", f"{s!r}", format(s, ""), repr([s]), repr({"k": s})):
        assert "hunter2" not in text
    assert repr(s) == "Secret(***)" and str(s) == "Secret(***)"


def test_reveal_returns_the_bytes():
    assert Secret(b"\x00\xffabc").reveal() == b"\x00\xffabc"
    assert Secret(bytearray(b"abc")).reveal() == b"abc"


@pytest.mark.parametrize("bad", ["text", 5, None, ["a"]])
def test_a_secret_holds_bytes_only(bad):
    with pytest.raises(TypeError):
        Secret(bad)


def test_a_secret_cannot_be_pickled_or_dumped_through_its_attributes():
    s = Secret(b"hunter2-very-secret")
    with pytest.raises(TypeError):
        pickle.dumps(s)
    assert not hasattr(s, "__dict__")
    assert "hunter2" not in repr(copy.copy(s)) + repr(copy.deepcopy(s))


def test_secrets_compare_by_value_and_are_not_hashable():
    assert Secret(b"abc") == Secret(b"abc")
    assert Secret(b"abc") != Secret(b"abd")
    assert Secret(b"abc") != b"abc"
    with pytest.raises(TypeError):
        hash(Secret(b"abc"))


# ---------------------------------------------------------------------------- SecretRef

@pytest.mark.parametrize("name", ["a", "token", "admin-key", "a.b_c-d", "0" * 64, "peer.v2"])
def test_valid_names_are_accepted(name):
    assert SecretRef("peers", VALID_ID, name).name == name


@pytest.mark.parametrize("name", [
    "", "A", "Token", ".hidden", "-x", "_x", "a/b", "a\\b", "..", "a" * 65, "a b", "a\n",
    "tok\u00e9n", "a\x00b", "x.lock", "binding.json", "auth.db", "auth.db-wal", "auth.db-shm",
    "auth.db.bak",
])
def test_unsafe_or_reserved_names_are_refused(name):
    with pytest.raises(SecretStoreError):
        SecretRef("peers", VALID_ID, name)


@pytest.mark.parametrize("area", ["", "other", "AUTH", "../auth", "auth/x", None])
def test_unknown_areas_are_refused(area):
    with pytest.raises(SecretStoreError):
        SecretRef(area, VALID_ID, "token")


def test_wiki_scoped_areas_need_a_valid_wiki_id():
    for area in ("auth", "live", "peers"):
        for bad in (None, "", "not-an-id", VALID_ID.upper(), "../x", VALID_ID + "\n"):
            with pytest.raises(SecretStoreError):
                SecretRef(area, bad, "token")


def test_the_providers_area_has_no_wiki_id():
    assert SecretRef("providers", None, "groq-key").wiki_id is None
    with pytest.raises(SecretStoreError):
        SecretRef("providers", VALID_ID, "groq-key")


def test_a_ref_is_immutable():
    r = SecretRef("peers", VALID_ID, "token")
    with pytest.raises(Exception):
        r.name = "other"


# ----------------------------------------------------------------------- SecretStoreError

def test_the_error_message_is_generic_and_the_detail_is_separate():
    err = SecretStoreError("cannot read C:\\Users\\bob\\secret")
    assert "bob" not in str(err) and "bob" not in err.public_message
    assert "bob" in err.detail
    assert isinstance(err.hint, str)


# ------------------------------------------------------------------------ env_or_file

@pytest.fixture
def clean_env(monkeypatch):
    for name in ("MY_KEY", "MY_KEY_FILE"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_a_plain_variable_is_read(clean_env):
    clean_env.setenv("MY_KEY", "plain-value")
    assert env_or_file("MY_KEY").reveal() == b"plain-value"


def test_nothing_set_is_none(clean_env):
    assert env_or_file("MY_KEY") is None


def test_the_file_variable_wins_over_the_plain_one(clean_env, tmp_path):
    f = tmp_path / "secret"
    f.write_bytes(b"from-file")
    clean_env.setenv("MY_KEY", "plain-value")
    clean_env.setenv("MY_KEY_FILE", str(f))
    assert env_or_file("MY_KEY").reveal() == b"from-file"


@pytest.mark.parametrize("content, expected", [
    (b"value\n", b"value"), (b"value\r\n", b"value"), (b"value", b"value"),
    (b"val\nue\n", b"val\nue"), (b"  spaced  \n", b"  spaced  "),
])
def test_one_trailing_newline_is_removed_from_a_secret_file(clean_env, tmp_path, content, expected):
    f = tmp_path / "secret"
    f.write_bytes(content)
    clean_env.setenv("MY_KEY_FILE", str(f))
    assert env_or_file("MY_KEY").reveal() == expected


def test_an_unreadable_file_variable_fails_closed(clean_env, tmp_path):
    clean_env.setenv("MY_KEY", "plain-value")                     # no silent fallback
    clean_env.setenv("MY_KEY_FILE", str(tmp_path / "missing"))
    with pytest.raises(SecretStoreError) as info:
        env_or_file("MY_KEY")
    assert "missing" not in str(info.value) and "missing" in info.value.detail


def test_a_directory_or_oversized_file_is_refused(clean_env, tmp_path):
    clean_env.setenv("MY_KEY_FILE", str(tmp_path))
    with pytest.raises(SecretStoreError):
        env_or_file("MY_KEY")
    big = tmp_path / "big"
    big.write_bytes(b"x" * (S.MAX_SECRET_BYTES + 1))
    clean_env.setenv("MY_KEY_FILE", str(big))
    with pytest.raises(SecretStoreError):
        env_or_file("MY_KEY")


@pytest.mark.parametrize("env", ["", "   "])
def test_empty_values_count_as_not_set(clean_env, tmp_path, env):
    clean_env.setenv("MY_KEY", env)
    assert env_or_file("MY_KEY") is None
    clean_env.setenv("MY_KEY_FILE", "")                            # Compose leaves these empty
    assert env_or_file("MY_KEY") is None
    empty = tmp_path / "empty"
    empty.write_bytes(b"\n")
    clean_env.setenv("MY_KEY_FILE", str(empty))
    assert env_or_file("MY_KEY") is None


@pytest.mark.parametrize("name", ["", "1ABC", "A-B", "A B", "A=B", "a\x00b", "X" * 129, None])
def test_a_bad_variable_name_is_refused(name):
    with pytest.raises(SecretStoreError):
        env_or_file(name)


def test_env_or_file_never_returns_the_value_in_text(clean_env):
    clean_env.setenv("MY_KEY", "hunter2-very-secret")
    assert "hunter2" not in repr(env_or_file("MY_KEY"))


# ----------------------------------------------------------------------- file backend

def test_the_default_backend_is_the_file_backend(store):
    assert store.writable is True


def test_a_secret_round_trips_exactly(store, wiki_id):
    value = bytes(range(256)) + b"\x00end"
    store.put(ref(wiki_id), value)
    assert store.get(ref(wiki_id)).reveal() == value


def test_a_missing_secret_is_none(store, wiki_id):
    assert store.get(ref(wiki_id, "nothing")) is None


def test_put_replaces_and_delete_removes(store, wiki_id):
    store.put(ref(wiki_id), b"one")
    store.put(ref(wiki_id), b"two")
    assert store.get(ref(wiki_id)).reveal() == b"two"
    store.delete(ref(wiki_id))
    assert store.get(ref(wiki_id)) is None
    store.delete(ref(wiki_id))                                    # idempotent


def test_the_value_sits_at_home_area_wiki_id_name(store, home, wiki_id):
    store.put(ref(wiki_id, "admin-key", "auth"), b"abc")
    assert (home / "auth" / wiki_id / "admin-key").read_bytes() == b"abc"


def test_areas_do_not_share_names(store, wiki_id):
    store.put(ref(wiki_id, "k", "auth"), b"a")
    store.put(ref(wiki_id, "k", "peers"), b"p")
    assert store.get(ref(wiki_id, "k", "auth")).reveal() == b"a"
    assert store.get(ref(wiki_id, "k", "peers")).reveal() == b"p"


def test_list_names_only_secrets(store, home, wiki_id):
    store.put(ref(wiki_id, "b", "peers"), b"1")
    store.put(ref(wiki_id, "a", "peers"), b"2")
    (home / "peers" / wiki_id / "a.lock").write_bytes(b"")        # what a lock leaves behind
    (home / "peers" / wiki_id / "subdir").mkdir()
    (home / "peers" / wiki_id / ".tmp-leftover").write_bytes(b"x")
    names = [r.name for r in store.list("peers", wiki_id)]
    assert names == ["a", "b"]                                    # not binding.json, locks, dirs
    assert all(r.area == "peers" and r.wiki_id == wiki_id for r in store.list("peers", wiki_id))
    assert store.list("live", wiki_id) == []


def test_list_refuses_an_unknown_area_or_another_wiki(store, wiki_id):
    with pytest.raises(SecretStoreError):
        store.list("other", wiki_id)
    with pytest.raises(SecretStoreError):
        store.list("peers", VALID_ID)


def test_a_store_serves_only_its_own_wiki(store, home, wiki_id):
    stranger = SecretRef("peers", VALID_ID, "token")
    with pytest.raises(SecretStoreError):
        store.put(stranger, b"x")
    with pytest.raises(SecretStoreError):
        store.get(stranger)
    assert not (home / "peers" / VALID_ID).exists()               # nothing was created for it


@pytest.mark.parametrize("value", ["text", None, 5, ["a"]])
def test_put_takes_bytes_only(store, wiki_id, value):
    with pytest.raises(SecretStoreError):
        store.put(ref(wiki_id), value)


def test_put_refuses_empty_and_oversized_values(store, wiki_id):
    with pytest.raises(SecretStoreError):
        store.put(ref(wiki_id), b"")
    with pytest.raises(SecretStoreError):
        store.put(ref(wiki_id), b"x" * (S.MAX_SECRET_BYTES + 1))
    store.put(ref(wiki_id), b"x" * S.MAX_SECRET_BYTES)            # the limit itself is fine
    assert store.get(ref(wiki_id)) is not None


def test_the_temporary_file_is_unpredictable_and_beside_the_target(store, home, wiki_id, monkeypatch):
    seen = []
    real = os.replace
    monkeypatch.setattr(S.os, "replace", lambda src, dst: (seen.append((Path(src), Path(dst))),
                                                           real(src, dst))[1])
    store.put(ref(wiki_id, "admin-key", "auth"), b"abc")
    (src, dst), = seen
    assert src.parent == dst.parent == home / "auth" / wiki_id
    assert src.name.startswith(".tmp-") and src.name != "admin-key.tmp"


def test_a_failed_write_keeps_the_old_value_and_leaves_no_temp_file(store, home, wiki_id, monkeypatch):
    store.put(ref(wiki_id), b"old")

    def boom(src, dst):
        raise OSError("disk full")

    real = os.replace
    monkeypatch.setattr(S.os, "replace", boom)
    with pytest.raises(SecretStoreError) as info:
        store.put(ref(wiki_id), b"new")
    assert "disk full" not in str(info.value)
    monkeypatch.setattr(S.os, "replace", real)
    assert store.get(ref(wiki_id)).reveal() == b"old"
    leftovers = [p.name for p in (home / "peers" / wiki_id).iterdir() if p.name.startswith(".tmp-")]
    assert leftovers == []


def test_concurrent_writers_never_produce_a_mixed_value(store, wiki_id):
    values = [bytes([65 + i]) * 4000 for i in range(4)]
    store.put(ref(wiki_id), values[0])
    stop = threading.Event()
    bad = []

    def writer(v):
        while not stop.is_set():
            with store.lock(ref(wiki_id)):                 # writers coordinate; readers do not
                store.put(ref(wiki_id), v)

    def reader():
        while not stop.is_set():
            try:
                got = store.get(ref(wiki_id))
            except SecretStoreError as exc:               # a read must not fail mid-replace
                bad.append(exc.detail)
                continue
            if got is not None and got.reveal() not in values:
                bad.append(got.reveal()[:20])

    threads = [threading.Thread(target=writer, args=(v,)) for v in values] + \
              [threading.Thread(target=reader)]
    for t in threads:
        t.start()
    time.sleep(1.0)
    stop.set()
    for t in threads:
        t.join(10)
    assert bad == []


# ------------------------------------------------------- file backend: permissions

def test_a_secret_file_is_created_owner_only(store, home, wiki_id):
    store.put(ref(wiki_id), b"abc")
    target = home / "peers" / wiki_id / "token"
    if not WINDOWS:                                  # the Windows ACL is asserted just below
        assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert _is_private_file(target)


def _loosen_file(path: Path) -> None:
    if WINDOWS:
        subprocess.run(["icacls", str(path), "/inheritance:e", "/grant", "*S-1-1-0:(R)"],
                       check=True, capture_output=True)
    else:
        os.chmod(path, 0o666)


def _is_private_file(path: Path) -> bool:
    if WINDOWS:
        from synthadoc.security import _winacl
        try:
            _winacl.verify_current_user_only(str(path))
            return True
        except _winacl.AclError:
            return False
    return stat.S_IMODE(path.stat().st_mode) & 0o077 == 0


def test_a_secret_file_is_private_to_the_current_user(store, home, wiki_id):
    store.put(ref(wiki_id), b"abc")
    assert _is_private_file(home / "peers" / wiki_id / "token")


def test_a_widened_secret_file_is_repaired_and_still_read(store, home, wiki_id, caplog):
    store.put(ref(wiki_id), b"abc")
    target = home / "peers" / wiki_id / "token"
    _loosen_file(target)
    assert not _is_private_file(target)
    with caplog.at_level("WARNING", logger="synthadoc.security.secret_store"):
        assert store.get(ref(wiki_id)).reveal() == b"abc"
    assert _is_private_file(target)
    assert any("repaired" in r.getMessage() for r in caplog.records)
    assert "abc" not in caplog.text


def test_a_lock_file_is_private_too(store, home, wiki_id):
    with store.lock(ref(wiki_id)):        # some platforms remove the file on release
        assert _is_private_file(home / "peers" / wiki_id / "token.lock")


def test_taking_a_lock_logs_no_repair_warning(store, wiki_id, caplog):
    """A fresh lock file inherits its permissions from the private folder; fixing that is
    routine, not a sign that something widened it, so it must not warn on every acquire."""
    with caplog.at_level("DEBUG", logger="synthadoc.security.secret_store"):
        for _ in range(3):
            with store.lock(ref(wiki_id)):
                pass
    assert [r.getMessage() for r in caplog.records if r.levelname == "WARNING"] == []


def test_a_lock_file_owned_by_someone_else_or_a_link_is_still_refused(store, home, wiki_id, tmp_path):
    store.put(ref(wiki_id, "other"), b"x")                         # creates the directory
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    _link_to_directory(home / "peers" / wiki_id / "token.lock", elsewhere)
    with pytest.raises(SecretStoreError):
        with store.lock(ref(wiki_id), timeout=1):
            pass


def _link_to_directory(link: Path, target: Path) -> None:
    """A symlink on POSIX, a junction on Windows (needs no privilege)."""
    if WINDOWS:
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                       check=True, capture_output=True)
    else:
        link.symlink_to(target, target_is_directory=True)


def test_a_link_in_place_of_a_secret_is_refused(store, home, wiki_id, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    _link_to_directory(home / "peers" / wiki_id / "token", elsewhere) \
        if (home / "peers" / wiki_id).exists() else None
    store.put(ref(wiki_id, "other"), b"x")                         # creates the directory
    _link_to_directory(home / "peers" / wiki_id / "token", elsewhere)
    with pytest.raises(SecretStoreError):
        store.get(ref(wiki_id))
    with pytest.raises(SecretStoreError):
        store.put(ref(wiki_id), b"abc")
    assert list(elsewhere.iterdir()) == []                         # nothing written through it


def test_a_directory_in_place_of_a_secret_is_refused(store, home, wiki_id):
    store.put(ref(wiki_id, "other"), b"x")
    (home / "peers" / wiki_id / "token").mkdir()
    with pytest.raises(SecretStoreError):
        store.get(ref(wiki_id))


# ------------------------------------------------------------ file backend: opening

def test_open_store_needs_a_wiki_root_for_the_file_backend(home):
    with pytest.raises(SecretStoreError):
        open_store()


def test_an_unknown_backend_is_refused(wiki, home):
    for backend in ("nope", "", "KEYRING ", None):
        with pytest.raises(SecretStoreError):
            open_store(backend=backend, wiki_root=wiki)


def test_the_keyring_backend_is_not_available_yet(wiki, home):
    with pytest.raises(SecretStoreError):
        open_store(backend="keyring", wiki_root=wiki)


def test_a_home_inside_the_wiki_folder_is_refused_at_open(wiki, tmp_path, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(wiki / "secrets"))
    with pytest.raises(SecretStoreError) as info:
        open_store(wiki_root=wiki)
    assert "SYNTHADOC_HOME" in info.value.hint
    assert not (wiki / "secrets").exists()


def test_a_home_inside_a_git_work_tree_is_refused_at_open(wiki, tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    monkeypatch.setenv("SYNTHADOC_HOME", str(repo / "h"))
    with pytest.raises(SecretStoreError):
        open_store(wiki_root=wiki)


def test_an_explicit_home_beats_the_environment(wiki, home, tmp_path):
    other = tmp_path / "other-home"
    wid = paths.ensure_wiki_id(wiki)
    s = open_store(wiki_root=wiki, home=other)
    s.put(ref(wid), b"abc")
    assert (other / "peers" / wid / "token").exists()
    assert not (home / "peers").exists()


def test_the_providers_area_is_not_kept_in_the_file_backend(store):
    with pytest.raises(SecretStoreError):
        store.get(SecretRef("providers", None, "groq-key"))


def test_a_copied_wiki_folder_cannot_reach_the_secrets(store, home, wiki, wiki_id, tmp_path):
    store.put(ref(wiki_id), b"abc")
    copy_of_wiki = tmp_path / "copy"
    import shutil
    shutil.copytree(wiki, copy_of_wiki)                            # carries .synthadoc/wiki_id
    clone = open_store(wiki_root=copy_of_wiki)
    with pytest.raises(SecretStoreError) as info:
        clone.get(ref(wiki_id))
    assert "copy" not in str(info.value)                           # paths stay out of the message


def test_path_errors_are_wrapped_with_the_hint_kept(wiki, home, wiki_id, tmp_path):
    s = open_store(wiki_root=wiki)
    s.put(ref(wiki_id), b"abc")
    other = tmp_path / "moved"
    wiki.rename(other)
    moved = open_store(wiki_root=other)
    with pytest.raises(SecretStoreError) as info:
        moved.get(ref(wiki_id))
    assert "rebind" in info.value.hint


# ---------------------------------------------------------------------------------- lock

def _holder(home: Path, wiki: Path, wiki_id: str, name: str = "token") -> subprocess.Popen:
    code = (
        "import sys\n"
        "from synthadoc.security.secret_store import SecretRef, open_store\n"
        f"s = open_store(wiki_root=r'{wiki}')\n"
        f"with s.lock(SecretRef('peers', '{wiki_id}', '{name}')):\n"
        "    print('held', flush=True)\n"
        "    sys.stdin.read()\n"
    )
    env = dict(os.environ, SYNTHADOC_HOME=str(home), PYTHONPATH=str(REPO))
    child = subprocess.Popen([sys.executable, "-c", code], cwd=REPO, env=env,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                             encoding="utf-8")
    assert child.stdout.readline().strip() == "held"
    return child


def _release(child: subprocess.Popen) -> None:
    child.stdin.close()
    assert child.wait(20) == 0
    child.stdout.close()


def test_the_lock_excludes_another_process(store, home, wiki, wiki_id):
    child = _holder(home, wiki, wiki_id)
    try:
        started = time.monotonic()
        with pytest.raises(SecretStoreError) as info:
            with store.lock(ref(wiki_id), timeout=0.3):
                pass
        assert time.monotonic() - started < 5
        assert "token" not in str(info.value)
    finally:
        _release(child)
    with store.lock(ref(wiki_id), timeout=5):                      # free again once it exits
        pass


def test_locks_on_different_names_do_not_block_each_other(store, home, wiki, wiki_id):
    child = _holder(home, wiki, wiki_id, name="token")
    try:
        with store.lock(ref(wiki_id, "other"), timeout=2):
            pass
    finally:
        _release(child)


def test_the_lock_excludes_another_thread(store, wiki_id):
    inside, overlaps = [], []

    def work():
        for _ in range(20):
            with store.lock(ref(wiki_id), timeout=20):
                inside.append(1)
                if len(inside) > 1:
                    overlaps.append(1)
                time.sleep(0.002)
                inside.pop()

    threads = [threading.Thread(target=work) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert overlaps == []


def test_a_crashed_holder_does_not_leave_the_lock_stuck(store, home, wiki, wiki_id):
    child = _holder(home, wiki, wiki_id)
    child.kill()
    child.wait(20)
    child.stdin.close()
    child.stdout.close()
    with store.lock(ref(wiki_id), timeout=5):
        pass


def test_a_lock_does_not_need_the_secret_to_exist_and_is_released_on_error(store, wiki_id):
    with pytest.raises(RuntimeError):
        with store.lock(ref(wiki_id, "fresh")):
            raise RuntimeError("boom")
    with store.lock(ref(wiki_id, "fresh"), timeout=1):
        pass


def test_the_lock_is_not_reentrant_across_stores(wiki, home, wiki_id):
    one, two = open_store(wiki_root=wiki), open_store(wiki_root=wiki)
    with one.lock(ref(wiki_id)):
        with pytest.raises(SecretStoreError):
            with two.lock(ref(wiki_id), timeout=0.2):
                pass


# ---------------------------------------------------------------------- env backend

@pytest.fixture
def env_store(monkeypatch):
    for key in [k for k in os.environ if k.startswith("SYNTHADOC_SECRET_")]:
        monkeypatch.delenv(key)
    return open_store(backend="env")


def test_the_env_backend_is_read_only(env_store, wiki_id):
    assert env_store.writable is False
    with pytest.raises(SecretStoreError):
        env_store.put(ref(wiki_id), b"x")
    with pytest.raises(SecretStoreError):
        env_store.delete(ref(wiki_id))


def test_env_values_are_found_by_area_and_name(env_store, wiki_id, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_SECRET_PEERS_PEER_ONE", "abc")
    assert env_store.get(ref(wiki_id, "peer-one")).reveal() == b"abc"
    assert env_store.get(ref(wiki_id, "peer.one")).reveal() == b"abc"
    assert env_store.get(ref(wiki_id, "peer-two")) is None
    assert env_store.get(ref(wiki_id, "peer-one", "auth")) is None


def test_the_env_backend_reads_a_file_variable_first(env_store, wiki_id, monkeypatch, tmp_path):
    f = tmp_path / "s"
    f.write_bytes(b"from-file\n")
    monkeypatch.setenv("SYNTHADOC_SECRET_PEERS_TOKEN", "plain")
    monkeypatch.setenv("SYNTHADOC_SECRET_PEERS_TOKEN_FILE", str(f))
    assert env_store.get(ref(wiki_id)).reveal() == b"from-file"


def test_the_env_backend_serves_providers_without_a_wiki_id(env_store, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_SECRET_PROVIDERS_GROQ_KEY", "gsk")
    assert env_store.get(SecretRef("providers", None, "groq-key")).reveal() == b"gsk"


def test_listed_env_names_are_the_normalised_form_that_get_accepts(env_store, wiki_id, monkeypatch):
    """The variable name cannot tell `a-b`, `a.b` and `a_b` apart, so the list returns one
    canonical form; callers compare with `normalize_name`, and `get` takes either."""
    monkeypatch.setenv("SYNTHADOC_SECRET_PEERS_PEER_0123_ABCD", "v")
    listed = env_store.list("peers", wiki_id)
    assert [r.name for r in listed] == [S.normalize_name("peer-0123.abcd")] == ["peer_0123_abcd"]
    assert env_store.get(listed[0]).reveal() == b"v"
    assert env_store.get(ref(wiki_id, "peer-0123-abcd")).reveal() == b"v"
    assert S.normalize_name("A-b.C_d") == "a_b_c_d"


def test_the_env_backend_lists_what_is_set(env_store, wiki_id, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_SECRET_PEERS_ZETA", "1")
    monkeypatch.setenv("SYNTHADOC_SECRET_PEERS_ALPHA", "2")
    monkeypatch.setenv("SYNTHADOC_SECRET_PEERS_ALPHA_FILE", "")
    monkeypatch.setenv("SYNTHADOC_SECRET_AUTH_OTHER", "3")
    assert [r.name for r in env_store.list("peers", wiki_id)] == ["alpha", "zeta"]


def test_the_env_backend_lock_does_nothing_but_works(env_store, wiki_id):
    with env_store.lock(ref(wiki_id)):
        with env_store.lock(ref(wiki_id)):
            pass
