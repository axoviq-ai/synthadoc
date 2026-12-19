# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""A chat session belongs to the principal that made it; others get the same 404 as for an
unknown id."""
from __future__ import annotations

import asyncio
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from synthadoc.auth import keys
from synthadoc.auth.store import AuthStore
from synthadoc.core.orchestrator import Orchestrator
from synthadoc.integration.http_server import create_app

UNKNOWN = {"detail": "Unknown session"}


async def _done_stream(self, question, **kwargs):
    yield {"event": "token", "data": {"text": "ok"}}
    yield {"event": "done", "data": {"citations": [], "hints": [], "cacheable": False,
                                     "gap": False}}


def _bearer(store, name, role):
    return {"Authorization": "Bearer " + store.create_key(
        name, keys.scopes_for_role(role), role=role).key}


@pytest.fixture
def two_keys(tmp_wiki, tmp_path_factory, monkeypatch):
    """(client, a, b, admin, audit): two contributors, one administrator, enforcement on."""
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path_factory.mktemp("home") / "home"))
    config = tmp_wiki / ".synthadoc" / "config.toml"
    config.write_text((config.read_text() if config.exists() else "") + "\n[auth]\nenforce = true\n")
    store = AuthStore.open(tmp_wiki)
    heads = [_bearer(store, "a", "contributor"), _bearer(store, "b", "contributor"),
             _bearer(store, "root", "admin")]
    with patch("synthadoc.core.orchestrator._make_query_provider", return_value=MagicMock()), \
         patch.object(Orchestrator, "query_stream", new=_done_stream), \
         TestClient(create_app(wiki_root=tmp_wiki), base_url="http://localhost:7070") as client:
        yield (client, *heads, client.app.state.orch._audit)


def _new_session(client, headers):
    response = client.post("/sessions", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["session_id"]


def _chat(audit, session_id, text="a question"):
    asyncio.run(audit.append_message(session_id, "user", text))


def test_a_new_session_belongs_to_its_creator(two_keys):
    client, a, b, _admin, audit = two_keys
    sid = _new_session(client, a)
    owner = asyncio.run(audit.get_session_owner(sid))[1]
    assert owner and owner.startswith("api_key:")
    _chat(audit, sid)
    assert [s["session_id"] for s in client.get("/sessions", headers=a).json()] == [sid]
    assert client.get("/sessions", headers=b).json() == []


def test_a_foreign_session_looks_like_an_unknown_one(two_keys):
    client, a, b, _admin, audit = two_keys
    sid = _new_session(client, a)
    _chat(audit, sid)
    foreign = client.get(f"/sessions/{sid}/messages", headers=b)
    unknown = client.get("/sessions/does-not-exist/messages", headers=b)
    assert foreign.status_code == unknown.status_code == 404
    assert foreign.json() == unknown.json() == UNKNOWN
    assert client.get(f"/sessions/{sid}/messages", headers=a).status_code == 200


@pytest.mark.parametrize("path", ["/query/stream", "/cross-wiki/query/stream"])
def test_a_foreign_session_cannot_be_continued_and_is_not_written_to(two_keys, path):
    client, a, b, _admin, audit = two_keys
    sid = _new_session(client, a)
    _chat(audit, sid, "mine")
    response = client.get(path, params={"q": "hello", "session_id": sid}, headers=b)
    assert response.status_code == 404 and response.json() == UNKNOWN
    assert [m["content"] for m in asyncio.run(audit.get_all_messages(sid))] == ["mine"]


def test_an_unused_id_chosen_by_the_client_becomes_the_callers(two_keys):
    client, a, b, _admin, audit = two_keys
    ok = client.get("/query/stream", params={"q": "hi", "session_id": "chosen-1"}, headers=a)
    assert ok.status_code == 200
    assert asyncio.run(audit.get_session_owner("chosen-1"))[1].startswith("api_key:")
    taken = client.get("/query/stream", params={"q": "hi", "session_id": "chosen-1"}, headers=b)
    assert taken.status_code == 404


def test_an_administrator_lists_all_and_reads_but_does_not_continue(two_keys):
    client, a, _b, admin, audit = two_keys
    sid = _new_session(client, a)
    _chat(audit, sid)
    rows = client.get("/sessions", headers=admin).json()
    assert [(r["session_id"], bool(r["owner"])) for r in rows] == [(sid, True)]
    assert client.get(f"/sessions/{sid}/messages", headers=admin).status_code == 200
    stream = client.get("/query/stream", params={"q": "hi", "session_id": sid}, headers=admin)
    assert stream.status_code == 404


def test_the_session_list_says_which_runs_the_caller_may_continue(two_keys):
    """The web UI opens a run the caller cannot continue as read-only, so it must be told."""
    client, a, _b, admin, audit = two_keys
    theirs = _new_session(client, a)
    _chat(audit, theirs)
    own = _new_session(client, admin)
    _chat(audit, own)
    mine = {r["session_id"]: r["mine"] for r in client.get("/sessions", headers=admin).json()}
    assert mine == {theirs: False, own: True}
    assert {r["session_id"]: r["mine"] for r in client.get("/sessions", headers=a).json()} == {theirs: True}


def test_sessions_that_predate_owners_are_for_administrators(two_keys):
    client, a, _b, admin, audit = two_keys
    asyncio.run(audit.create_session("old", "POWER_USER"))
    _chat(audit, "old", "from before")
    asyncio.run(audit.append_message("loose", "user", "no session row"))
    for sid in ("old", "loose"):
        assert client.get(f"/sessions/{sid}/messages", headers=a).status_code == 404
        assert client.get(f"/sessions/{sid}/messages", headers=admin).status_code == 200
    assert [r["session_id"] for r in client.get("/sessions", headers=a).json()] == []


def test_with_enforcement_off_everything_works_as_before(tmp_wiki):
    with patch("synthadoc.core.orchestrator._make_query_provider", return_value=MagicMock()), \
         patch.object(Orchestrator, "query_stream", new=_done_stream), \
         TestClient(create_app(wiki_root=tmp_wiki), base_url="http://localhost:7070") as client:
        audit = client.app.state.orch._audit
        asyncio.run(audit.create_session("old", "POWER_USER"))
        _chat(audit, "old")
        sid = _new_session(client, {})
        _chat(audit, sid)
        listed = {r["session_id"] for r in client.get("/sessions").json()}
        assert listed >= {sid}
        assert client.get(f"/sessions/{sid}/messages").status_code == 200
        assert client.get("/query/stream", params={"q": "hi", "session_id": "old"}).status_code == 200
        assert client.get("/query/stream", params={"q": "hi", "session_id": "new-id"}).status_code == 200


def test_with_enforcement_off_a_session_owned_from_an_earlier_enforced_period_still_works(tmp_wiki):
    """A session can be stamped with a real owner (e.g. "user:abc123") during a period when
    enforcement was briefly on. Turning enforcement back off must not strand it: the local
    caller is the only one who can possibly be asking, regardless of who owned it before."""
    with patch("synthadoc.core.orchestrator._make_query_provider", return_value=MagicMock()), \
         patch.object(Orchestrator, "query_stream", new=_done_stream), \
         TestClient(create_app(wiki_root=tmp_wiki), base_url="http://localhost:7070") as client:
        audit = client.app.state.orch._audit
        asyncio.run(audit.create_session("owned-elsewhere", "POWER_USER", "user:107ed896ad71"))
        _chat(audit, "owned-elsewhere", "from when auth was briefly on")
        assert client.get("/sessions/owned-elsewhere/messages").status_code == 200
        assert client.get(
            "/query/stream", params={"q": "hi", "session_id": "owned-elsewhere"}
        ).status_code == 200


async def test_losing_a_race_to_create_a_session_id_is_refused():
    """Two callers name the same unused id at once: only the one whose insert won owns it."""
    from fastapi import HTTPException

    from synthadoc.auth.principal import Principal
    from synthadoc.auth.sessions import authorize_session

    class Racing:
        def __init__(self):
            self.reads = 0

        async def get_session_owner(self, session_id):
            self.reads += 1
            return (False, None) if self.reads == 1 else (True, "api_key:winner")

        async def create_session(self, session_id, mode, owner):
            pass  # INSERT OR IGNORE: the other caller's row stays

    loser = Principal("loser", "api_key", "n", None, frozenset({"read"}), None)
    with pytest.raises(HTTPException) as refused:
        await authorize_session(Racing(), loser, "same-id", create_mode="POWER_USER")
    assert refused.value.status_code == 404


BAD_IDS = ["a%0Ab", "a%20b", "x" * 65, "..%2Fetc", "id;drop", "%E2%82%AC"]


@pytest.mark.parametrize("bad", BAD_IDS)
def test_a_session_id_must_be_plain_and_short(two_keys, bad):
    client, a, *_rest, audit = two_keys
    for path in ("/query/stream", "/cross-wiki/query/stream"):
        r = client.get(f"{path}?q=hi&session_id={bad}", headers=a)
        assert r.status_code == 400, (path, r.status_code)
    assert client.get(f"/sessions/{bad}/messages", headers=a).status_code in (400, 403, 404)  # 403: refused earlier by the request-safety layer
    decoded = __import__("urllib.parse", fromlist=["unquote"]).unquote(bad)
    assert asyncio.run(audit.get_session_owner(decoded)) == (False, None)


def test_the_ids_the_server_issues_and_simple_client_ids_are_accepted(two_keys):
    client, a, *_rest = two_keys
    sid = _new_session(client, a)
    assert client.get("/query/stream", params={"q": "hi", "session_id": sid}, headers=a).status_code == 200
    assert client.get("/query/stream", params={"q": "hi", "session_id": "s_1-A"}, headers=a).status_code == 200


def test_an_administrator_sees_masked_text_in_every_field_of_every_view(two_keys):
    client, a, _b, admin, audit = two_keys
    sid = _new_session(client, a)
    secret = "sk-ant-api03-" + "A1b2C3d4E5" * 5
    asyncio.run(audit.append_message(sid, "user", f"my key is {secret}"))
    asyncio.run(audit.append_message(sid, "assistant", "ok", citations=[f"see {secret}"],
                                     gap_suggestions=[f"search {secret}"]))
    for view in (client.get("/sessions", headers=admin).text,
                 client.get(f"/sessions/{sid}/messages", headers=admin).text):
        assert secret not in view and "[REDACTED]" in view
    mine = client.get("/sessions", headers=a).text + client.get(f"/sessions/{sid}/messages", headers=a).text
    assert secret in mine
