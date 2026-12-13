# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""Uninstalling a wiki removes what it keeps outside its own folder."""
from __future__ import annotations

import shutil

import pytest
from typer.testing import CliRunner

from synthadoc.auth import peers
from synthadoc.auth.store import AuthStore
from synthadoc.cli import _wiki, install
from synthadoc.cli.main import app
from synthadoc.security import paths

runner = CliRunner()


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("SYNTHADOC_HOME", str(home))
    monkeypatch.setattr(install, "_REGISTRY", tmp_path / "wikis.json")
    monkeypatch.setattr(_wiki, "DEFAULT_WIKI_FILE", tmp_path / "default_wiki")
    monkeypatch.setattr(_wiki, "CROSS_WIKI_ROUTING_PATH", tmp_path / "CROSS_WIKI_ROUTING.md")

    def make(name):
        root = tmp_path / name
        (root / "wiki").mkdir(parents=True)
        (root / ".synthadoc").mkdir()
        registry = install._read_registry()
        registry[name] = {"path": str(root)}
        install._write_registry(registry)
        return root

    return home, make


def _with_users(root):
    AuthStore.open(root).create_key("ci", ("read",))
    wiki_id = paths.read_wiki_id(root)
    for area in ("live", "peers"):
        paths.secret_dir(area, wiki_id, wiki_root=root)
    return wiki_id


def _uninstall(name):
    result = runner.invoke(app, ["uninstall", name], input=f"y\n{name}\n")
    assert result.exit_code == 0, result.output
    return result.output


def _folders(home, wiki_id):
    return [a for a in ("auth", "live", "peers") if (home / a / wiki_id).exists()]


def test_removes_its_secret_folders_and_no_others(env):
    home, make = env
    gone, kept = make("gone"), make("kept")
    gone_id, kept_id = _with_users(gone), _with_users(kept)
    _uninstall("gone")
    assert not gone.exists()
    assert _folders(home, gone_id) == []
    assert _folders(home, kept_id) == ["auth", "live", "peers"]


def test_a_copied_wiki_does_not_take_the_originals_secrets(env):
    home, make = env
    original, copy = make("original"), make("copy")
    wiki_id = _with_users(original)
    shutil.copy(original / ".synthadoc" / "wiki_id", copy / ".synthadoc" / "wiki_id")
    output = _uninstall("copy")
    assert _folders(home, wiki_id) == ["auth", "live", "peers"]
    assert "belong to another folder" in output


def test_leftovers_of_an_earlier_wiki_at_the_same_path_are_named_not_deleted(env):
    home, make = env
    root = make("again")
    old_id = _with_users(root)
    shutil.rmtree(root)                          # removed by hand, then installed again
    make("again")
    new_id = _with_users(root)
    output = _uninstall("again")
    assert _folders(home, new_id) == []
    assert _folders(home, old_id) == ["auth", "live", "peers"]
    assert old_id in output


@pytest.mark.parametrize("removed", ["coordinator", "peer"])
def test_cross_wiki_keys_are_removed_on_both_sides(env, removed):
    home, make = env
    a, b = make("coordinator"), make("peer")
    link = peers.link(a, b)
    a_id = paths.read_wiki_id(a)
    secret = home / "peers" / a_id / link.peer_id
    assert secret.is_file()
    _uninstall(removed)
    assert not secret.exists()
    if removed == "coordinator":                 # nothing on the peer still accepts its key
        store = AuthStore.open(b, create=False)
        assert [k for k in store.list_keys() if not k.revoked_at] == []


def test_forgets_the_default_wiki_and_its_routing_entry(env):
    _home, make = env
    make("gone"), make("kept")
    _wiki.DEFAULT_WIKI_FILE.write_text("gone", encoding="utf-8")
    _wiki.CROSS_WIKI_ROUTING_PATH.write_text(
        "# Cross-Wiki Routing\n\n## default\nwikis: kept, gone\nkeywords:\n"
        "\n## money\nwikis: gone\nkeywords: gone\n", encoding="utf-8")
    _uninstall("gone")
    assert not _wiki.DEFAULT_WIKI_FILE.exists()
    assert _wiki.CROSS_WIKI_ROUTING_PATH.read_text(encoding="utf-8") == (
        "# Cross-Wiki Routing\n\n## default\nwikis: kept\nkeywords:\n"
        "\n## money\nwikis: \nkeywords: gone\n")


def test_another_default_wiki_is_kept(env):
    _home, make = env
    make("gone")
    _wiki.DEFAULT_WIKI_FILE.write_text("kept", encoding="utf-8")
    _uninstall("gone")
    assert _wiki.DEFAULT_WIKI_FILE.read_text(encoding="utf-8") == "kept"


def test_a_cleanup_failure_does_not_stop_the_uninstall(env, monkeypatch):
    _home, make = env
    a, b = make("gone"), make("peer")
    peers.link(a, b)

    def broken(*_args, **_kwargs):
        raise OSError("disk says no")

    monkeypatch.setattr(peers, "unlink", broken)
    output = _uninstall("gone")
    assert not a.exists() and "gone" not in install._read_registry()
    assert "disk says no" in output


def test_a_wiki_already_deleted_by_hand_is_forgotten_too(env, monkeypatch):
    _home, make = env
    root = make("gone")
    shutil.rmtree(root)
    monkeypatch.setattr(install, "_find_wiki_at_default_location", lambda _name: None)
    _wiki.DEFAULT_WIKI_FILE.write_text("gone", encoding="utf-8")
    result = runner.invoke(app, ["uninstall", "gone"])
    assert result.exit_code == 0, result.output
    assert not _wiki.DEFAULT_WIKI_FILE.exists()
