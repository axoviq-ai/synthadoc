# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Sign-in, sign-out, password change and admin reads leave rows in the wiki audit log."""
from __future__ import annotations

import asyncio
import json
import sqlite3
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from synthadoc.auth import keys
from synthadoc.auth.store import AuthStore
from synthadoc.integration.http_server import create_app

BASE = "http://localhost:7070"
LOOPBACK = ("127.0.0.1", 50000)
GOOD = "correct horse battery staple"
NEW = "tangerine velocity harbour lamp"


@pytest.fixture
def cheap_hashing(monkeypatch):
    """The flood tests count audit rows from about a hundred refused sign-ins, and each one
    pays for a full password hash (even for a name that does not exist, by design). The
    hash is not what they check, and on a slow Windows runner a hundred of them passed the
    60 second limit. A wrong password still fails; it just fails quickly."""
    from synthadoc.auth.passwords import Verdict
    monkeypatch.setattr("synthadoc.auth.passwords.verify_password",
                        lambda *args, **kwargs: Verdict(ok=False, needs_rehash=False))


@pytest.fixture
def served(tmp_wiki, tmp_path_factory, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path_factory.mktemp("home") / "home"))
    config = tmp_wiki / ".synthadoc" / "config.toml"
    config.write_text((config.read_text() if config.exists() else "") + "\n[auth]\nenforce = true\n")
    store = AuthStore.open(tmp_wiki)
    user = store.create_user("alice", "operator", GOOD, rules="length")
    with patch("synthadoc.core.orchestrator._make_query_provider", return_value=MagicMock()), \
         TestClient(create_app(wiki_root=tmp_wiki), base_url=BASE, client=LOOPBACK) as client:
        yield client, tmp_wiki, store, user


def rows(wiki, event=None):
    with sqlite3.connect(wiki / ".synthadoc" / "audit.db") as db:
        sql = "SELECT event, actor, metadata FROM audit_events"
        found = db.execute(sql + (" WHERE event = ?" if event else ""), (event,) if event else ()).fetchall()
    return [(e, a, json.loads(m or "{}")) for e, a, m in found]


def login(client, name="alice", password=GOOD):
    response = client.post("/auth/login", json={"username": name, "password": password})
    client.cookies.clear()
    return response


def test_a_successful_sign_in_is_recorded_with_the_user_as_actor(served):
    client, wiki, _, user = served
    assert login(client).status_code == 200
    [(event, actor, meta)] = rows(wiki, "signin_ok")
    assert actor == f"user:{user.user_id}" and meta["address"] == "127.0.0.1"


def test_a_failed_sign_in_has_no_actor_and_a_masked_name_and_address(served):
    client, wiki, _, _ = served
    assert login(client, "alice", "wrong one").status_code == 401
    [(event, actor, meta)] = rows(wiki, "signin_failed")
    assert actor is None and meta == {"name": "alice", "address": "127.0.0.1"}


def test_a_name_that_could_forge_a_line_is_not_written_as_given(served):
    client, wiki, _, _ = served
    login(client, "evil\nname\x1b[31m", "x")
    [(_, _, meta)] = rows(wiki, "signin_failed")
    assert meta["name"] == "<invalid>"


@pytest.mark.usefixtures("still_throttle_clock")
def test_a_throttled_sign_in_writes_no_row(served):
    client, wiki, _, _ = served
    for n in range(11):
        login(client, f"nobody{n}", "x")
    before = len(rows(wiki, "signin_failed"))
    assert login(client, "alice", GOOD).status_code == 429
    assert len(rows(wiki, "signin_failed")) == before


def test_many_failures_write_at_most_sixty_rows_and_one_summary(served, cheap_hashing):
    client, wiki, _, _ = served
    app_gate_clients = [(f"198.51.100.{n}", 50000) for n in range(1, 100)]
    for peer in app_gate_clients:                 # not entered: the app is already running
        other = TestClient(client.app, base_url="https://localhost:7070", client=peer)
        other.post("/auth/login", json={"username": "ghost", "password": "x"})
    assert len(rows(wiki, "signin_failed")) == 60
    assert len(rows(wiki, "signin_failed_suppressed")) == 1


def test_sign_out_and_password_change_are_recorded(served):
    client, wiki, _, user = served
    signed = client.post("/auth/login", json={"username": "alice", "password": GOOD})
    cookie = {"Cookie": signed.headers["set-cookie"].split(";", 1)[0]}
    csrf = signed.json()["csrf_token"]
    client.cookies.clear()
    headers = {**cookie, "Origin": BASE, "X-CSRF-Token": csrf}
    changed = client.post("/auth/password", headers=headers,
                          json={"current_password": GOOD, "new_password": NEW})
    assert changed.status_code == 200
    assert [a for _, a, _ in rows(wiki, "password_changed")] == [f"user:{user.user_id}"]
    out = client.post("/auth/logout", headers={"Cookie": changed.headers["set-cookie"].split(";", 1)[0],
                                               "Origin": BASE, "X-CSRF-Token": changed.json()["csrf_token"]})
    assert out.status_code == 200
    assert [a for _, a, _ in rows(wiki, "signout")] == [f"user:{user.user_id}"]


def test_an_admin_reading_someone_elses_session_is_recorded(served):
    client, wiki, store, _ = served
    owner = store.create_key("a", keys.scopes_for_role("operator"), role="operator")
    admin = store.create_key("root", keys.scopes_for_role("admin"), role="admin")
    sid = client.post("/sessions", headers={"Authorization": "Bearer " + owner.key}).json()["session_id"]
    asyncio.run(client.app.state.orch._audit.append_message(sid, "user", "hello"))
    assert client.get(f"/sessions/{sid}/messages",
                      headers={"Authorization": "Bearer " + admin.key}).status_code == 200
    [(event, actor, meta)] = rows(wiki, "session_admin_read")
    assert actor == f"api_key:{admin.record.key_id}" and meta["session_id"] == sid


def test_the_hour_summary_row_carries_the_real_count(tmp_wiki, tmp_path_factory, monkeypatch,
                                                     cheap_hashing):
    from synthadoc.auth.audit_mirror import SignInAuditGate
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path_factory.mktemp("home") / "home"))
    config = tmp_wiki / ".synthadoc" / "config.toml"
    config.write_text((config.read_text() if config.exists() else "") + "\n[auth]\nenforce = true\n")
    AuthStore.open(tmp_wiki).create_user("alice", "operator", GOOD, rules="length")
    now = [1000.0]
    monkeypatch.setattr("synthadoc.integration.auth_routes.SignInAuditGate",
                        lambda: SignInAuditGate(clock=lambda: now[0]))

    def fail_from(address, name):
        # Not entered as a context: only the address differs, and starting the app for each
        # of a hundred of them took the test past the time limit on a slow runner.
        other = TestClient(app, base_url="https://localhost:7070", client=(address, 50000))
        other.post("/auth/login", json={"username": name, "password": "x"})

    app = create_app(wiki_root=tmp_wiki)
    with patch("synthadoc.core.orchestrator._make_query_provider", return_value=MagicMock()), \
            TestClient(app, base_url="https://localhost:7070"):
        for n in range(1, 100):
            fail_from(f"198.51.100.{n}", "ghost")           # 60 rows, then 39 left out
        now[0] += 3601
        fail_from("203.0.113.77", "ghost2")
    finals = [m for _, _, m in rows(tmp_wiki, "signin_failed_suppressed") if m.get("final")]
    assert [f["count"] for f in finals] == [39]


def test_the_hour_total_is_written_even_when_no_failure_follows(tmp_wiki, tmp_path_factory,
                                                                monkeypatch, cheap_hashing):
    import asyncio
    import time as _time
    from synthadoc.auth.audit_mirror import SignInAuditGate
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path_factory.mktemp("home") / "home"))
    config = tmp_wiki / ".synthadoc" / "config.toml"
    config.write_text((config.read_text() if config.exists() else "") +
                      '\n[auth]\nenforce = true\n[server]\nallowed_hosts = ["wiki.example.com"]\n')
    now, all_failures_in = [1000.0], []
    monkeypatch.setattr("synthadoc.integration.auth_routes.SignInAuditGate",
                        lambda: SignInAuditGate(clock=lambda: now[0]))

    async def hour_passes(seconds):               # waits for the test, then the hour is over
        while not all_failures_in:
            await asyncio.sleep(0.01)
        now[0] += seconds + 1

    monkeypatch.setattr("synthadoc.integration.auth_routes._wait", hour_passes)
    app = create_app(wiki_root=tmp_wiki)
    with patch("synthadoc.core.orchestrator._make_query_provider", return_value=MagicMock()):
        with TestClient(app, base_url="http://wiki.example.com", client=LOOPBACK) as client:
            for n in range(1, 100):               # 60 rows, then 39 left out; no failure after
                client.post("/auth/login", json={"username": "ghost", "password": "x"},
                            headers={"X-Forwarded-For": f"198.51.100.{n}",
                                     "X-Forwarded-Proto": "https"})
            all_failures_in.append(True)
            deadline = _time.time() + 5
            finals = []
            while _time.time() < deadline and not finals:
                finals = [m for _, _, m in rows(tmp_wiki, "signin_failed_suppressed")
                          if m.get("final")]
                _time.sleep(0.1)
    assert [f["count"] for f in finals] == [39]
