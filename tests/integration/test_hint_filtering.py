# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Suggestions leave the server filtered by what the caller may run (v1.6.0 step 11)."""
from __future__ import annotations

import json

import pytest

from synthadoc.agents.hint_engine import HintEngine
from tests.integration.test_auth_routes import (GOOD, OTHER, SAME, _client, _signed_in, _write,
                                                home, setup)  # noqa: F401 - fixtures

PATCHED = ["Re-ingest stale pages", "Show wiki status", "Run orphan resolver"]
PRE_PROMPT = "Fix 2 orphan pages — run the orphan resolver?"


@pytest.fixture(autouse=True)
def fixed_hints(monkeypatch):
    monkeypatch.setattr(HintEngine, "initial_hints",
                        staticmethod(lambda mode, *, context=None: list(PATCHED)))
    monkeypatch.setattr(HintEngine, "after_response_windowed",
                        staticmethod(lambda *a, **k: (list(PATCHED), 0)))


def _fake_stream(calls):
    async def stream(question, **kwargs):
        calls.append(question)
        yield {"event": "token", "data": {"text": "Turing was a mathematician."}}
        yield {"event": "done", "data": {"cacheable": True, "pre_prompt": PRE_PROMPT}}
    return stream


def _done(client, headers, question="who was alan turing"):
    response = client.get("/query/stream", params={"q": question}, headers={**headers, **SAME})
    assert response.status_code == 200, response.text
    blocks = [b for b in response.text.split("\n\n") if b.startswith("event: done")]
    return json.loads(blocks[0].split("data: ", 1)[1])


def _without_operate(hints):
    return len(hints) == 3 and "Show wiki status" in hints and not set(hints) & {
        "Re-ingest stale pages", "Run orphan resolver"}


def test_a_viewer_is_not_offered_maintenance(setup):
    wiki, _store, _key = setup
    calls: list[str] = []
    with _client(wiki) as client:
        client.app.state.orch.query_stream = _fake_stream(calls)
        headers, csrf = _signed_in(client, "dan", OTHER)
        created = client.post("/sessions", headers=_write(headers, csrf)).json()
        assert _without_operate(created["initial_hints"])
        listed = client.get("/hints", headers={**headers, **SAME}).json()["hints"]
        assert _without_operate(listed)
        done = _done(client, headers)
        assert _without_operate(done["next_hints"]) and "pre_prompt" not in done


def test_an_operator_sees_everything(setup):
    wiki, _store, _key = setup
    calls: list[str] = []
    with _client(wiki) as client:
        client.app.state.orch.query_stream = _fake_stream(calls)
        headers, csrf = _signed_in(client, "alice", GOOD)
        created = client.post("/sessions", headers=_write(headers, csrf)).json()
        assert created["initial_hints"] == PATCHED
        assert client.get("/hints", headers={**headers, **SAME}).json()["hints"] == PATCHED
        done = _done(client, headers)
        assert done["next_hints"] == PATCHED and done["pre_prompt"] == PRE_PROMPT


def test_a_cached_answer_is_filtered_for_the_one_asking_now(setup):
    wiki, _store, _key = setup
    calls: list[str] = []
    with _client(wiki) as client:
        client.app.state.orch.query_stream = _fake_stream(calls)
        viewer, _ = _signed_in(client, "dan", OTHER)
        _done(client, viewer)
        done = _done(client, viewer)
        assert calls == ["who was alan turing"], "the second answer did not come from the cache"
        assert _without_operate(done["next_hints"])


def test_nothing_is_filtered_with_enforcement_off(tmp_wiki, home):
    calls: list[str] = []
    with _client(tmp_wiki) as client:
        client.app.state.orch.query_stream = _fake_stream(calls)
        assert client.post("/sessions").json()["initial_hints"] == PATCHED
        assert client.get("/hints").json()["hints"] == PATCHED
        done = _done(client, {})
        assert done["next_hints"] == PATCHED and done["pre_prompt"] == PRE_PROMPT


def test_suggestions_an_action_made_are_not_replaced(setup):
    """A workflow's own chips (run it again, token limit) must reach the browser."""
    wiki, _store, _key = setup
    own = ["Show wiki status", "Re-ingest stale pages", "How do I run a lint check?"]

    async def stream(question, **kwargs):
        yield {"event": "token", "data": {"text": "Stopped part way."}}
        yield {"event": "done", "data": {"cacheable": False, "next_hints": list(own)}}

    with _client(wiki) as client:
        client.app.state.orch.query_stream = stream
        operator, _ = _signed_in(client, "alice", GOOD)
        assert _done(client, operator)["next_hints"] == own
        viewer, _ = _signed_in(client, "dan", OTHER)
        assert "Re-ingest stale pages" not in _done(client, viewer)["next_hints"]


def test_a_reader_is_not_served_an_answer_cached_for_an_operator(setup):
    """The answer is written for the asker's role."""
    wiki, _store, _key = setup
    calls: list[str] = []
    with _client(wiki) as client:
        client.app.state.orch.query_stream = _fake_stream(calls)
        operator, _ = _signed_in(client, "alice", GOOD)
        viewer, _ = _signed_in(client, "dan", OTHER)
        _done(client, operator)
        _done(client, viewer)
        assert len(calls) == 2


def test_a_readers_replacements_move_with_the_conversation(setup, monkeypatch):
    wiki, _store, _key = setup
    turns = iter((3, 6, 9, 12))
    monkeypatch.setattr(HintEngine, "after_response_windowed",
                        staticmethod(lambda *a, **k: (["Re-ingest stale pages"] * 3, next(turns))))
    calls: list[str] = []
    with _client(wiki) as client:
        client.app.state.orch.query_stream = _fake_stream(calls)
        headers, csrf = _signed_in(client, "dan", OTHER)
        session = client.post("/sessions", headers=_write(headers, csrf)).json()["session_id"]
        shown = []
        for question in ("one", "two"):
            response = client.get("/query/stream", params={"q": question, "session_id": session},
                                  headers={**headers, **SAME})
            block = [b for b in response.text.split("\n\n") if b.startswith("event: done")][0]
            shown.append(json.loads(block.split("data: ", 1)[1])["next_hints"])
        assert shown[0] != shown[1]
