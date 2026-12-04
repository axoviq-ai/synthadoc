# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""No password, session token or CSRF token reaches a log line, an error, a URL or any
response header other than the one ``Set-Cookie`` that is meant to carry the token."""
from __future__ import annotations

import logging

import pytest
from fastapi.testclient import TestClient

from synthadoc.auth.session_token import parse_session_token
from synthadoc.auth.store import AuthStore
from synthadoc.integration.http_server import create_app

BASE = "http://localhost:7070"
GOOD = "correct horse battery staple"
NEW = "granite harbour velocity quartz"
WRONG = "an incorrect phrase entirely"
SAME = {"Sec-Fetch-Site": "same-origin"}


@pytest.fixture
def served(tmp_wiki, tmp_path_factory, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path_factory.mktemp("home") / "home"))
    config = tmp_wiki / ".synthadoc" / "config.toml"
    config.write_text((config.read_text() if config.exists() else "") + "\n[auth]\nenforce = true\n")
    AuthStore.open(tmp_wiki).create_user("alice", "operator", GOOD, rules="length")
    with TestClient(create_app(wiki_root=tmp_wiki), base_url=BASE, client=("127.0.0.1", 50000)) as client:
        yield client


def test_no_password_or_token_appears_in_logs_responses_or_urls(served, caplog, capsys):
    client = served
    caplog.set_level(logging.DEBUG)
    seen: list = []                                     # every response, in order

    def go(method, path, **kwargs):
        response = client.request(method, path, **kwargs)
        client.cookies.clear()
        seen.append(response)
        return response

    go("POST", "/auth/login", json={"username": "alice", "password": WRONG})         # a failure
    go("POST", "/auth/login", json={"username": "alice", "password": GOOD})          # throttled
    # a fresh pair, so the throttle lets the real sign-in through
    login = go("POST", "/auth/login", json={"username": "bob", "password": WRONG})
    assert login.status_code == 401
    ok = go("POST", "/auth/login", json={"username": "alice", "password": GOOD})
    if ok.status_code == 429:                            # the throttle held alice: wait it out
        import time
        time.sleep(int(ok.headers["retry-after"]) + 1)
        ok = go("POST", "/auth/login", json={"username": "alice", "password": GOOD})
    assert ok.status_code == 200
    token = ok.headers["set-cookie"].split(";", 1)[0].split("=", 1)[1]
    secret = parse_session_token(token)[1]
    csrf = ok.json()["csrf_token"]
    cookie = {"Cookie": ok.headers["set-cookie"].split(";", 1)[0]}

    go("GET", "/auth/me", headers={**cookie, **SAME})
    go("POST", "/jobs/lint", headers=cookie)                                              # no token or origin
    go("POST", "/auth/logout", headers={**cookie, "Origin": BASE})                        # no token
    go("GET", "/status", headers={"Cookie": "synthadoc_sid_x=sds_" + "1" * 12 + "_" + "2" * 64, **SAME})
    go("POST", "/auth/login", content=b"not json", headers={"Content-Type": "application/json"})
    go("POST", "/auth/login", content=b'{"username": "a\\ud800", "password": "x \\ud800"}',
       headers={"Content-Type": "application/json"})
    changed = go("POST", "/auth/password", headers={**cookie, "Origin": BASE, "X-CSRF-Token": csrf},
                 json={"current_password": GOOD, "new_password": NEW})
    assert changed.status_code == 200
    new_token = changed.headers["set-cookie"].split(";", 1)[0].split("=", 1)[1]
    go("POST", "/auth/password", headers={**cookie, "Origin": BASE, "X-CSRF-Token": csrf},
       json={"current_password": GOOD, "new_password": NEW})                              # the old session

    secrets_to_find = {"password": [GOOD, NEW, WRONG], "token": [token, secret, new_token,
                                                                parse_session_token(new_token)[1]]}
    logs = caplog.text + "".join(f"{r.getMessage()}{r.exc_text or ''}" for r in caplog.records)
    out = capsys.readouterr()
    for kind, values in secrets_to_find.items():
        for value in values:
            assert value not in logs, f"a {kind} is in the log"
            assert value not in out.out + out.err, f"a {kind} is in the output"
            for response in seen:
                assert value not in str(response.request.url), f"a {kind} is in a URL"
                assert all(value not in v for k, v in response.headers.items() if k.lower() != "set-cookie"), \
                    f"a {kind} is in a response header"
                if kind == "password":
                    assert value not in response.text, f"a {kind} is in a response body"
    assert csrf not in logs and csrf not in out.out + out.err
    for response in seen:
        assert csrf not in str(response.request.url)
        assert all(csrf not in v for k, v in response.headers.items())
        allowed = response.request.url.path in ("/auth/login", "/auth/password", "/auth/me")
        assert allowed or csrf not in response.text
    # the token is shown once, in Set-Cookie, and nowhere in a body
    assert all(token not in r.text and new_token not in r.text for r in seen)
