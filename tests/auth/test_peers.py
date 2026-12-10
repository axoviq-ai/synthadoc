# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""link, unlink, loading peer keys, and the sensitive-wiki policy."""
from __future__ import annotations

import shutil

import pytest

from synthadoc.auth import peers
from synthadoc.auth.store import AuthStore
from synthadoc.security import paths
from synthadoc.security.secret_store import SecretStoreError, open_store

BASE = '[agents]\ndefault = { provider = "anthropic", model = "claude-opus-4-6" }\n'


@pytest.fixture
def home(tmp_path_factory, monkeypatch):
    path = tmp_path_factory.mktemp("home") / "home"
    monkeypatch.setenv("SYNTHADOC_HOME", str(path))
    return path


def make_wiki(parent, name, config=None):
    root = parent / name
    (root / "wiki").mkdir(parents=True)
    (root / ".synthadoc").mkdir()
    if config is not None:
        (root / ".synthadoc" / "config.toml").write_text(config)
    return root


@pytest.fixture
def pair(tmp_path, home):
    return make_wiki(tmp_path, "a"), make_wiki(tmp_path, "b")


def active_peer_keys(root):
    store = AuthStore.open(root, create=False)
    return [] if store is None else [k for k in store.list_keys() if peers.coordinator_of(k.name)]


def stored(coordinator, peer):
    ref = peers.SecretRef("peers", paths.ensure_wiki_id(coordinator), paths.ensure_wiki_id(peer))
    secret = open_store(wiki_root=coordinator).get(ref)
    return None if secret is None else secret.reveal().decode("ascii")


def test_link_creates_a_read_only_key_and_stores_it_under_the_peers_id(pair):
    a, b = pair
    result = peers.link(a, b)
    keys_on_b = active_peer_keys(b)
    assert len(keys_on_b) == 1
    rec = keys_on_b[0]
    assert rec.scopes == ("read",) and rec.expires_at is None and rec.created_by.startswith("cli:")
    assert rec.key_id == result.key_id and rec.name == result.key_name
    assert peers.coordinator_of(rec.name) == paths.ensure_wiki_id(a)
    b_id = paths.ensure_wiki_id(b)
    secret = peers.load_keys(a, [b_id])[b_id].reveal().decode("ascii")
    assert AuthStore.open(b, create=False).verify_key(secret).key_id == rec.key_id
    for root in (a, b):                                   # the key is nowhere in a wiki folder
        for f in root.rglob("*"):
            if f.is_file():
                assert secret.encode() not in f.read_bytes()


def test_relink_leaves_one_active_key_and_the_stored_one_is_live(pair):
    a, b = pair
    first = peers.link(a, b)
    first_secret = stored(a, b)
    second = peers.link(a, b)
    assert second.replaced is True and first.replaced is False
    assert len(active_peer_keys(b)) == 1 and active_peer_keys(b)[0].key_id == second.key_id
    store = AuthStore.open(b, create=False)
    assert store.verify_key(stored(a, b)) is not None
    assert store.verify_key(first_secret) is None


def test_a_failed_store_write_keeps_the_old_link_and_leaves_no_orphan_key(pair):
    a, b = pair
    peers.link(a, b)
    old_secret = stored(a, b)
    real = open_store(wiki_root=a)

    class FailingPut:
        def __getattr__(self, name):
            return getattr(real, name)

        def put(self, ref, value):
            raise SecretStoreError("disk full")

    with pytest.raises(SecretStoreError):
        peers.link(a, b, store=FailingPut())
    assert stored(a, b) == old_secret
    assert AuthStore.open(b, create=False).verify_key(old_secret) is not None
    assert len(active_peer_keys(b)) == 1


def test_link_refuses_self_and_a_clone(pair, tmp_path):
    a, b = pair
    with pytest.raises(peers.PeerLinkError):
        peers.link(a, a)
    clone = tmp_path / "clone"
    shutil.copytree(b, clone)
    paths.ensure_wiki_id(b)
    shutil.copy(b / ".synthadoc" / "wiki_id", clone / ".synthadoc" / "wiki_id")
    with pytest.raises(peers.PeerLinkError):
        peers.link(b, clone)
    assert active_peer_keys(a) == [] and active_peer_keys(clone) == [] and active_peer_keys(b) == []


def test_link_refuses_a_sensitive_peer_that_does_not_allow_the_coordinator(tmp_path, home):
    a = make_wiki(tmp_path, "a")
    a_id = paths.ensure_wiki_id(a)
    b = make_wiki(tmp_path, "b", BASE + "[auth]\nsensitive = true\n")
    with pytest.raises(peers.PeerLinkError) as err:
        peers.link(a, b)
    assert "cross_wiki_allow" in str(err.value) and a_id in str(err.value)
    assert active_peer_keys(b) == []
    (b / ".synthadoc" / "config.toml").write_text(
        BASE + f'[auth]\nsensitive = true\ncross_wiki_allow = ["{a_id}"]\n')
    assert peers.link(a, b).replaced is False


def test_unlink_revokes_every_peer_key_and_deletes_the_secret(pair):
    a, b = pair
    peers.link(a, b)
    assert peers.unlink(a, b) is True
    assert active_peer_keys(b) == [] and stored(a, b) is None
    assert peers.unlink(a, b) is False


def test_linked_reports_stored_and_key_id(pair):
    a, b = pair
    assert peers.linked(a, b) == peers.LinkedPeer(paths.ensure_wiki_id(b), None, False)
    result = peers.link(a, b)
    assert peers.linked(a, b) == peers.LinkedPeer(paths.ensure_wiki_id(b), result.key_id, True)


def test_load_keys_skips_unlinked_ids_and_honours_the_environment_backend(pair, monkeypatch):
    a, b = pair
    b_id, other = paths.ensure_wiki_id(b), "11111111-2222-3333-4444-555555555555"
    assert peers.load_keys(a, [b_id, other]) == {}
    monkeypatch.setenv("SYNTHADOC_SECRET_PEERS_" + b_id.replace("-", "_").upper(), "sd_x")
    loaded = peers.load_keys(a, [b_id, other], store=open_store(backend="env"))
    assert list(loaded) == [b_id] and loaded[b_id].reveal() == b"sd_x"


def test_read_policy_cases(tmp_path):
    none = make_wiki(tmp_path, "none")
    assert peers.read_policy(none) == peers.PeerPolicy(False, frozenset(), False)
    assert peers.read_policy(tmp_path / "gone") == peers.PeerPolicy(False, frozenset(), False)
    bad = make_wiki(tmp_path, "bad", "this is = not [valid toml")
    assert peers.read_policy(bad) == peers.PeerPolicy(True, frozenset(), True)
    wrong = make_wiki(tmp_path, "wrong", BASE + "[auth]\nsensitive = \"yes\"\n")
    assert peers.read_policy(wrong).unreadable is True
    cid = "0b6f3d1e-5c0a-4b7e-9d2a-1f3c5e7a9b11"
    ok = make_wiki(tmp_path, "ok", BASE + f'[auth]\nsensitive = true\ncross_wiki_allow = ["{cid}"]\n')
    assert peers.read_policy(ok) == peers.PeerPolicy(True, frozenset({cid}), False)


def test_admits_truth_table():
    cid = "0b6f3d1e-5c0a-4b7e-9d2a-1f3c5e7a9b11"
    open_ = peers.PeerPolicy(False, frozenset(), False)
    closed = peers.PeerPolicy(True, frozenset({cid}), False)
    broken = peers.PeerPolicy(True, frozenset(), True)
    assert peers.admits(open_, cid) and peers.admits(open_, None)
    assert peers.admits(closed, cid) and not peers.admits(closed, "x") and not peers.admits(closed, None)
    assert not peers.admits(broken, cid)


@pytest.mark.parametrize("entry,expected", [
    ({}, True), ({"host": "127.0.0.1"}, True), ({"host": "localhost"}, True),
    ({"host": "::1"}, True), ({"host": "192.0.2.1"}, False), ({"host": "example.com"}, False),
])
def test_is_same_machine(entry, expected):
    assert peers.is_same_machine(entry) is expected
