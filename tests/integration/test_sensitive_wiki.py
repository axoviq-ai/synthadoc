# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""A sensitive wiki answers /retrieve and /epoch only to an allowlisted coordinator's peer key."""
from __future__ import annotations

import inspect
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from synthadoc.auth import keys, peers
from synthadoc.auth.store import AuthStore
from synthadoc.integration.http_server import create_app, retrieve_pages
from synthadoc.security import paths

BODY = {"question": "anything", "sub_questions": [], "top_k": 5}


def make_wiki(parent, name):
    root = parent / name
    (root / "wiki").mkdir(parents=True)
    (root / ".synthadoc").mkdir()
    return root


@pytest.fixture
def build(tmp_wiki, tmp_path, tmp_path_factory, monkeypatch):
    """build(auth_toml, allow=("a",)) -> (client, headers) for a peer wiki ``tmp_wiki``."""
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path_factory.mktemp("home") / "home"))
    coordinators = {n: make_wiki(tmp_path, n) for n in ("a", "c")}
    ids = {n: paths.ensure_wiki_id(r) for n, r in coordinators.items()}
    config = tmp_wiki / ".synthadoc" / "config.toml"
    opened = []

    def _build(auth_toml, link=("a", "c"), final_toml=None):
        config.write_text(auth_toml.format(**ids))
        for name in link:
            peers.link(coordinators[name], tmp_wiki)
        if final_toml is not None:
            config.write_text(final_toml.format(**ids))
        store = AuthStore.open(tmp_wiki)
        peer_id = paths.ensure_wiki_id(tmp_wiki)
        heads = {n: {"Authorization": "Bearer " + peers.load_keys(coordinators[n], [peer_id])[peer_id]
                     .reveal().decode()} for n in link}
        heads["viewer"] = {"Authorization": "Bearer " + store.create_key(
            "viewer", keys.scopes_for_role("viewer"), role="viewer").key}
        patcher = patch("synthadoc.core.orchestrator._make_query_provider", return_value=MagicMock())
        patcher.start()
        client = TestClient(create_app(wiki_root=tmp_wiki), base_url="http://localhost:7070")
        client.__enter__()
        opened.append((patcher, client))
        return client, heads

    yield _build
    for patcher, client in opened:
        client.__exit__(None, None, None)
        patcher.stop()


SENSITIVE = '[auth]\nenforce = true\nsensitive = true\ncross_wiki_allow = ["{a}", "{c}"]\n'
ONLY_A = '[auth]\nenforce = true\nsensitive = true\ncross_wiki_allow = ["{a}"]\n'


def test_retrieve_pages_is_a_function_of_the_orchestrator():
    params = list(inspect.signature(retrieve_pages).parameters)
    assert params == ["orch", "question", "sub_questions", "top_k"]


def test_retrieve_still_answers_on_an_ordinary_wiki(build):
    client, heads = build('[auth]\nenforce = true\n')
    res = client.post("/retrieve", json=BODY, headers=heads["viewer"])
    assert res.status_code == 200 and set(res.json()) >= {"wiki_name", "pages", "purpose_summary"}
    assert client.get("/epoch", headers=heads["viewer"]).status_code == 200


def test_a_peer_key_is_an_ordinary_read_key_on_a_non_sensitive_wiki(build):
    client, heads = build('[auth]\nenforce = true\n')
    assert client.post("/retrieve", json=BODY, headers=heads["a"]).status_code == 200
    assert client.get("/status", headers=heads["a"]).status_code == 200


def test_an_allowlisted_peer_key_is_answered(build):
    client, heads = build(SENSITIVE)
    assert client.post("/retrieve", json=BODY, headers=heads["a"]).status_code == 200
    assert client.get("/epoch", headers=heads["a"]).status_code == 200


def test_another_coordinators_peer_key_and_a_plain_read_key_are_refused_alike(build):
    client, heads = build(SENSITIVE, final_toml=ONLY_A)
    refused = []
    for who in ("c", "viewer"):
        for res in (client.post("/retrieve", json=BODY, headers=heads[who]),
                    client.get("/epoch", headers=heads[who])):
            assert res.status_code == 403
            refused.append(res.json())
    assert all(body == {"detail": "Not permitted"} for body in refused)
    assert "sensitive" not in str(refused)


def test_sensitive_with_enforcement_off_refuses_everything(build):
    client, _ = build("[auth]\nsensitive = true\n", link=())
    assert client.post("/retrieve", json=BODY).status_code == 403
    assert client.get("/epoch").status_code == 403


def test_sensitive_does_not_change_direct_reads(build):
    client, heads = build(SENSITIVE)
    assert client.get("/status", headers=heads["viewer"]).status_code == 200
