# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""``synthadoc cross-wiki link | unlink | peers``."""
from __future__ import annotations

import re
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from synthadoc.auth import peers
from synthadoc.auth.store import AuthStore
from synthadoc.cli.main import app
from synthadoc.security import paths

runner = CliRunner()
BASE = '[agents]\ndefault = { provider = "anthropic", model = "claude-opus-4-6" }\n'
KEY_RE = re.compile(r"sd_[0-9a-f]{12}_")


def make_wiki(parent, name, config=None):
    root = parent / name
    (root / "wiki").mkdir(parents=True)
    (root / ".synthadoc").mkdir()
    if config is not None:
        (root / ".synthadoc" / "config.toml").write_text(config)
    return root


@pytest.fixture
def world(tmp_path, tmp_path_factory, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path_factory.mktemp("home") / "home"))
    roots = {n: make_wiki(tmp_path, n) for n in ("a", "b", "c")}
    registry = {n: {"path": str(r), "port": 7070 + i} for i, (n, r) in enumerate(roots.items())}
    with patch("synthadoc.cli.cross_wiki.read_registry_all", lambda: registry):
        yield roots, registry


def run(*args):
    return runner.invoke(app, ["cross-wiki", *args])


def active(root):
    store = AuthStore.open(root, create=False)
    return [] if store is None else [k for k in store.list_keys() if peers.coordinator_of(k.name)]


def test_link_prints_names_and_ids_but_never_the_key(world):
    roots, _ = world
    res = run("link", "a", "b")
    assert res.exit_code == 0, res.output
    assert "a" in res.output and paths.ensure_wiki_id(roots["a"]) in res.output
    assert paths.ensure_wiki_id(roots["b"]) in res.output
    assert not KEY_RE.search(res.output)
    assert len(active(roots["b"])) == 1


def test_link_refuses_an_unregistered_name_and_a_remote_host_peer(world):
    roots, registry = world
    res = run("link", "a", "nope")
    assert res.exit_code != 0 and "nope" in res.output
    registry["b"]["host"] = "192.0.2.1"
    res = run("link", "a", "b")
    assert res.exit_code != 0 and "same machine" in res.output
    assert active(roots["b"]) == []


def test_link_to_a_sensitive_peer_prints_the_line_to_add(world):
    roots, _ = world
    (roots["b"] / ".synthadoc" / "config.toml").write_text(BASE + "[auth]\nsensitive = true\n")
    res = run("link", "a", "b")
    assert res.exit_code != 0
    assert f'cross_wiki_allow = ["{paths.ensure_wiki_id(roots["a"])}"]' in res.output
    assert active(roots["b"]) == []


def test_link_all_links_every_other_wiki_and_skips_sensitive_ones_with_a_line_each(world):
    roots, _ = world
    (roots["c"] / ".synthadoc" / "config.toml").write_text(BASE + "[auth]\nsensitive = true\n")
    res = run("link", "a", "--all")
    assert res.exit_code == 0, res.output
    assert len(active(roots["b"])) == 1 and active(roots["c"]) == []
    assert "skipped" in res.output and "c" in res.output


def test_link_needs_a_peer_or_all(world):
    assert run("link", "a").exit_code != 0


def test_unlink_and_peers(world):
    roots, _ = world
    assert "not linked" in run("peers", "a").output
    run("link", "a", "b")
    out = run("peers", "a").output
    assert "linked" in out and paths.ensure_wiki_id(roots["b"]) in out and not KEY_RE.search(out)
    assert run("unlink", "a", "b").exit_code == 0
    assert active(roots["b"]) == []
    assert "nothing to unlink" in run("unlink", "a", "b").output


def test_commands_are_listed_in_help():
    res = run("--help")
    plain = re.sub(r"\x1b\[[0-9;]*m", "", res.output)       # CI colours the help; a laptop does not
    assert res.exit_code == 0 and "routing" in plain
    for word in ("link", "unlink", "peers"):
        assert re.search(r"\b" + word + r"\b", plain)


def test_peers_is_read_only_and_shows_a_dash_for_a_wiki_without_an_id(world):
    roots, _ = world
    paths.ensure_wiki_id(roots["a"])
    out = run("peers", "a").output
    assert run("peers", "a").exit_code == 0
    assert not (roots["b"] / ".synthadoc" / "wiki_id").exists()
    assert not (roots["c"] / ".synthadoc" / "wiki_id").exists()
    assert "not linked" in out


def test_link_all_skips_a_stale_registry_entry_and_keeps_going(world, tmp_path):
    roots, registry = world
    stale = {"path": str(tmp_path / "deleted-wiki"), "port": 7099}
    ordered = {"gone": stale, **{k: v for k, v in registry.items()}}   # the stale entry sorts first
    registry.clear()
    registry.update(ordered)
    registry["zzz-gone"] = dict(stale)                                   # and once more at the end
    res = run("link", "a", "--all")
    assert res.exit_code == 0, res.output
    assert len(active(roots["b"])) == 1 and len(active(roots["c"])) == 1
    assert "gone" in res.output and "skipped" in res.output
