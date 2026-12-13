# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Sign in, sign out, who am I, change my password: over HTTP, with a real app."""
from __future__ import annotations

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from synthadoc.auth.passwords import AlgorithmUnavailable
from synthadoc.auth.store import AuthStore
from synthadoc.integration.http_server import create_app

BASE = "http://localhost:7070"
LOOPBACK = ("127.0.0.1", 50000)
GOOD = "correct horse battery staple"
OTHER = "tangerine velocity harbour lamp"
THIRD = "granite harbour velocity quartz"
BAD = {"detail": "Invalid user name or password"}
JSON = {"Content-Type": "application/json"}


def _enforce(wiki, extra=""):
    config = wiki / ".synthadoc" / "config.toml"
    existing = config.read_text() if config.exists() else ""
    config.write_text(existing + f"\n[auth]\nenforce = true\n{extra}")


@pytest.fixture
def home(tmp_path_factory, monkeypatch):
    home = tmp_path_factory.mktemp("synthadoc-home") / "home"
    monkeypatch.setenv("SYNTHADOC_HOME", str(home))
    return home


@pytest.fixture
def setup(tmp_wiki, home):
    _enforce(tmp_wiki)
    store = AuthStore.open(tmp_wiki)
    store.create_user("alice", "operator", GOOD, rules="length")
    store.create_user("dan", "viewer", OTHER, rules="length")
    store.create_user("temp", "viewer", THIRD, rules="length", temporary=True)
    store.create_user("gone", "viewer", OTHER, rules="length")
    store.disable_user("gone")
    key = store.create_key("ci", ("read", "write", "operate", "admin"), role="admin").key
    return tmp_wiki, store, key


def _client(wiki, *, base=BASE, client=LOOPBACK):
    return TestClient(create_app(wiki_root=wiki), base_url=base, client=client)


def _login(client, name="alice", password=GOOD):
    response = client.post("/auth/login", json={"username": name, "password": password})
    client.cookies.clear()                       # the tests send the cookie explicitly
    return response


def _cookie(response):
    raw = response.headers.get("set-cookie", "")
    return raw.split(";", 1)[0] if raw else None


def _signed_in(client, name="alice", password=GOOD):
    response = _login(client, name, password)
    assert response.status_code == 200, response.text
    return {"Cookie": _cookie(response)}, response.json()["csrf_token"]


def _write(headers, csrf):
    return {**headers, "Origin": BASE, "X-CSRF-Token": csrf}


SAME = {"Sec-Fetch-Site": "same-origin"}


def test_login_sets_a_cookie_with_the_right_attributes_and_returns_the_csrf_token(setup):
    wiki, _, _ = setup
    with _client(wiki) as client:
        response = _login(client)
    assert response.status_code == 200
    raw = response.headers["set-cookie"]
    attributes = [a.strip().lower() for a in raw.split(";")[1:]]
    assert raw.startswith("synthadoc_sid_") and "=sds_" in raw
    assert "httponly" in attributes and "samesite=strict" in attributes and "path=/" in attributes
    assert "secure" not in attributes
    assert not any(a.startswith(("domain", "max-age", "expires")) for a in attributes)
    body = response.json()
    assert body["user"] == {"name": "alice", "role": "operator",
                            "scopes": ["operate", "read", "write"], "must_change_password": False}
    assert len(body["csrf_token"]) == 64
    assert "no-store" in response.headers["cache-control"]
    assert GOOD not in response.text and "sds_" not in response.text


def test_the_cookie_is_secure_over_https(setup):
    wiki, _, _ = setup
    with _client(wiki, base="https://localhost:7070") as client:
        response = _login(client)
    assert "secure" in [a.strip().lower() for a in response.headers["set-cookie"].split(";")[1:]]


def test_every_failure_looks_the_same(setup):
    wiki, _, _ = setup
    with _client(wiki) as client:
        wrong = _login(client, "alice", "not the password at all")
        unknown = _login(client, "nobody", GOOD)
        disabled = _login(client, "gone", OTHER)
    assert [r.status_code for r in (wrong, unknown, disabled)] == [401, 401, 401]
    assert wrong.json() == unknown.json() == disabled.json() == BAD
    assert not any(r.headers.get("set-cookie") for r in (wrong, unknown, disabled))


def test_a_new_session_each_time_and_an_old_cookie_is_ended(setup):
    wiki, _, _ = setup
    with _client(wiki) as client:
        first, _ = _signed_in(client)
        second = client.post("/auth/login", json={"username": "alice", "password": GOOD}, headers=first)
        client.cookies.clear()
        assert _cookie(second) != first["Cookie"]
        assert client.get("/auth/me", headers={**first, **SAME}).status_code == 401


def test_me_for_a_session_and_for_a_key(setup):
    wiki, _, key = setup
    with _client(wiki) as client:
        headers, csrf = _signed_in(client)
        mine = client.get("/auth/me", headers={**headers, **SAME})
        via_key = client.get("/auth/me", headers={"Authorization": f"Bearer {key}"})
    assert mine.json() == {"type": "user", "name": "alice", "role": "operator",
                           "scopes": ["operate", "read", "write"], "must_change_password": False,
                           "csrf_token": csrf}
    assert via_key.json()["type"] == "api_key" and "csrf_token" not in via_key.json()


def test_logout_needs_the_token_and_origin_ends_the_session_and_clears_the_cookie(setup):
    wiki, _, _ = setup
    with _client(wiki) as client:
        headers, csrf = _signed_in(client)
        assert client.post("/auth/logout", headers=headers).status_code == 403          # no token
        out = client.post("/auth/logout", headers=_write(headers, csrf))
        assert out.status_code == 200
        assert "max-age=0" in out.headers["set-cookie"].lower()
        assert client.get("/auth/me", headers={**headers, **SAME}).status_code == 401


def test_change_password_ends_every_session_and_issues_a_new_one(setup):
    wiki, _, _ = setup
    with _client(wiki) as client:
        headers, csrf = _signed_in(client)
        other, _ = _signed_in(client)
        response = client.post("/auth/password", headers=_write(headers, csrf),
                               json={"current_password": GOOD, "new_password": THIRD})
        assert response.status_code == 200
        fresh = {"Cookie": _cookie(response)}
        assert fresh != headers
        assert client.get("/auth/me", headers={**headers, **SAME}).status_code == 401
        assert client.get("/auth/me", headers={**other, **SAME}).status_code == 401
        assert client.get("/auth/me", headers={**fresh, **SAME}).status_code == 200
        assert _login(client, "alice", THIRD).status_code == 200          # the new password works
        assert _login(client, "alice", GOOD).status_code == 401           # and the old one no longer does


def test_change_password_refusals(setup):
    wiki, _, key = setup
    with _client(wiki) as client:
        headers, csrf = _signed_in(client, "dan", OTHER)

        def send(body):
            return client.post("/auth/password", headers=_write(headers, csrf), json=body)

        weak = send({"current_password": OTHER, "new_password": "short"})
        assert weak.status_code == 400 and "at least 12" in weak.json()["detail"]
        same = send({"current_password": OTHER, "new_password": OTHER})
        assert same.status_code == 400 and "different" in same.json()["detail"]
        wrong = send({"current_password": "not my password", "new_password": THIRD})
        assert wrong.status_code == 400 and "current password" in wrong.json()["detail"]
        by_key = client.post("/auth/password", headers={"Authorization": f"Bearer {key}"},
                             json={"current_password": GOOD, "new_password": THIRD})
        assert by_key.status_code == 400 and "signed-in users" in by_key.json()["detail"]
        assert OTHER not in weak.text + same.text + wrong.text


def test_a_temporary_password_can_only_be_changed(setup):
    wiki, _, _ = setup
    with _client(wiki) as client:
        headers, csrf = _signed_in(client, "temp", THIRD)
        assert client.get("/auth/me", headers={**headers, **SAME}).json()["must_change_password"] is True
        blocked = client.get("/status", headers={**headers, **SAME})
        assert blocked.status_code == 403 and blocked.json() == {"detail": "Password change required"}
        changed = client.post("/auth/password", headers=_write(headers, csrf),
                              json={"current_password": THIRD, "new_password": GOOD + " now"})
        assert changed.status_code == 200 and changed.json()["user"]["must_change_password"] is False
        assert client.get("/status", headers={"Cookie": _cookie(changed), **SAME}).status_code == 200


@pytest.mark.usefixtures("still_throttle_clock")
def test_failures_are_throttled_without_checking_the_password(setup):
    wiki, _, _ = setup
    with _client(wiki) as client:
        assert _login(client, "alice", "wrong one").status_code == 401
        with patch.object(AuthStore, "verify_user") as check:
            throttled = _login(client, "alice", GOOD)
            assert throttled.status_code == 429 and int(throttled.headers["retry-after"]) >= 1
            assert check.call_count == 0                       # not even the right password is tried
        assert _login(client, "dan", OTHER).status_code == 200  # another user is unaffected


def test_plain_http_from_another_machine_is_refused_and_sets_no_cookie(setup):
    wiki, _, _ = setup
    with _client(wiki, client=("10.0.0.9", 50000)) as client:
        response = _login(client)
    assert response.status_code == 403 and "set-cookie" not in response.headers
    assert "HTTPS" in response.json()["detail"]


@pytest.mark.parametrize("raw", [
    b'{"username": "alice", "password": "good phrase \\ud800 battery staple"}',
    b'{"username": "al\\ud800ice", "password": "correct horse battery staple"}',
])
def test_a_lone_surrogate_in_the_body_is_a_wrong_password_never_an_error(setup, raw):
    wiki, _, _ = setup
    with _client(wiki) as client:
        response = client.post("/auth/login", content=raw, headers=JSON)
    assert response.status_code == 401 and response.json() == BAD
    assert "ud800" not in response.text


@pytest.mark.parametrize("raw", [
    b"", b"not json", b"[]", b'"text"', b'{"username": "alice"}', b'{"password": "x"}',
    b'{"username": 5, "password": "x"}', b'{"username": "alice", "password": ["x"]}',
    b'{"username": null, "password": null}', b'\xff\xfe{"username"',
])
def test_a_malformed_body_is_400_and_never_echoed(setup, raw):
    wiki, _, _ = setup
    with _client(wiki) as client:
        response = client.post("/auth/login", content=raw, headers=JSON)
    assert response.status_code == 400 and response.json() == {"detail": "Invalid request"}
    assert "alice" not in response.text


def test_an_oversized_body_is_refused(setup):
    wiki, _, _ = setup
    with _client(wiki) as client:
        response = client.post("/auth/login", content=b'{"username": "' + b"a" * 70_000 + b'"}',
                               headers=JSON)
    assert response.status_code == 413


def test_a_stored_hash_that_cannot_be_checked_is_503_not_a_wrong_password(setup):
    wiki, _, _ = setup
    with patch.object(AuthStore, "verify_user", side_effect=AlgorithmUnavailable("needs argon2")):
        with _client(wiki) as client:
            response = _login(client)
    assert response.status_code == 503 and response.json() == {"detail": "Sign-in unavailable"}
    assert "argon2" not in response.text


def test_enforcement_off_answers_409_everywhere(tmp_wiki, home):
    with TestClient(create_app(wiki_root=tmp_wiki), base_url=BASE, client=LOOPBACK) as client:
        for method, path in (("POST", "/auth/login"), ("POST", "/auth/logout"),
                             ("GET", "/auth/me"), ("POST", "/auth/password")):
            response = client.request(method, path, json={})
            assert response.status_code == 409, (method, path)
            assert response.json() == {"detail": "Sign-in is not enabled"}


def test_two_wikis_use_two_cookie_names(tmp_path_factory, home):
    names = []
    for index in range(2):
        wiki = tmp_path_factory.mktemp(f"wiki{index}")
        for sub in ("wiki", "raw_sources", "hooks", "skills", ".synthadoc"):
            (wiki / sub).mkdir(exist_ok=True)
        _enforce(wiki)
        AuthStore.open(wiki).create_user("alice", "viewer", GOOD, rules="length")
        with _client(wiki) as client:
            names.append(_cookie(_login(client)).split("=", 1)[0])
    assert names[0] != names[1] and all(n.startswith("synthadoc_sid_") for n in names)


@pytest.mark.parametrize("raw", [
    b'{"current_password": "dan has \\ud800 here", "new_password": "tangerine harbour quartz lamp"}',
    b'{"current_password": "tangerine velocity harbour lamp", "new_password": "good \\ud800 phrase here ok"}',
])
def test_a_lone_surrogate_when_changing_the_password_is_a_clean_400_without_an_echo(setup, raw):
    wiki, _, _ = setup
    with _client(wiki) as client:
        headers, csrf = _signed_in(client, "dan", OTHER)
        response = client.post("/auth/password", headers={**_write(headers, csrf), **JSON}, content=raw)
    assert response.status_code == 400
    assert "ud800" not in response.text


@pytest.mark.parametrize("headers", [
    {"Origin": "http://localhost:3000"},                 # a dev server CORS allows
    {"Origin": "http://localhost:5173"},
    {"Origin": "app://obsidian.md"},
    {"Origin": "http://evil.example"},
    {"Sec-Fetch-Site": "same-site"},
    {"Sec-Fetch-Site": "cross-site"},
])
def test_login_from_another_origin_is_refused_and_sets_no_cookie(setup, headers):
    wiki, _, _ = setup
    with _client(wiki) as client:
        response = client.post("/auth/login", json={"username": "alice", "password": GOOD},
                               headers=headers)
    assert response.status_code == 403 and "set-cookie" not in response.headers


@pytest.mark.parametrize("headers", [{}, {"Origin": BASE}, {"Sec-Fetch-Site": "same-origin"}])
def test_login_from_its_own_origin_or_a_non_browser_client_works(setup, headers):
    wiki, _, _ = setup
    with _client(wiki) as client:
        response = client.post("/auth/login", json={"username": "alice", "password": GOOD},
                               headers=headers)
    assert response.status_code == 200 and "set-cookie" in response.headers


@pytest.mark.parametrize("content_type", ["text/plain", "application/x-www-form-urlencoded", None])
def test_login_needs_a_json_content_type(setup, content_type):
    wiki, _, _ = setup
    body = b'{"username": "alice", "password": "correct horse battery staple"}'
    headers = {"Content-Type": content_type} if content_type else {}
    with _client(wiki) as client:
        response = client.post("/auth/login", content=body, headers=headers)
    assert response.status_code == 415 and "set-cookie" not in response.headers


def test_the_attempt_is_reserved_before_the_password_is_checked(setup):
    from synthadoc.auth.throttle import SignInThrottle
    wiki, _, _ = setup
    order = []
    begin, check = SignInThrottle.begin, AuthStore.verify_user

    def spy_begin(self, *a, **k):
        order.append("reserve")
        return begin(self, *a, **k)

    def spy_check(self, *a, **k):
        order.append("check")
        return check(self, *a, **k)

    with patch.object(SignInThrottle, "begin", spy_begin), patch.object(AuthStore, "verify_user", spy_check):
        with _client(wiki) as client:
            assert _login(client).status_code == 200
    assert order == ["reserve", "check"]



def test_a_current_password_longer_than_any_stored_one_is_refused_without_hashing(setup):
    wiki, _, _ = setup
    with _client(wiki) as client:
        headers, csrf = _signed_in(client, "dan", OTHER)
        with patch.object(AuthStore, "verify_user") as check:
            long = client.post("/auth/password", headers=_write(headers, csrf),
                               json={"current_password": "x" * 257, "new_password": THIRD})
            assert long.status_code == 400 and check.call_count == 0
        fits = client.post("/auth/password", headers=_write(headers, csrf),
                           json={"current_password": "x" * 256, "new_password": THIRD})
        assert fits.status_code == 400 and "current password" in fits.json()["detail"]


def test_with_the_plain_http_opt_out_sign_in_works_from_another_machine_and_the_cookie_is_not_secure(tmp_wiki, home):
    _enforce(tmp_wiki)
    config = tmp_wiki / ".synthadoc" / "config.toml"
    config.write_text(config.read_text() + "\n[server]\nallow_plain_http = true\n")
    AuthStore.open(tmp_wiki).create_user("alice", "operator", GOOD, rules="length")
    with _client(tmp_wiki, base="http://wiki.lan:7070", client=("10.0.0.9", 50000)) as client:
        response = _login(client)
    assert response.status_code == 200
    cookie = response.headers["set-cookie"].lower()
    assert "secure" not in cookie and "httponly" in cookie


def _proxied(client, forwarded, name, password, host="wiki.example.com"):
    response = client.post("/auth/login", json={"username": name, "password": password},
                           headers={"Host": host, "X-Forwarded-For": forwarded,
                                    "X-Forwarded-Proto": "https"})
    client.cookies.clear()
    return response


@pytest.mark.usefixtures("still_throttle_clock")
def test_sign_ins_behind_a_same_host_proxy_are_counted_per_forwarded_client(setup):
    wiki, _, _ = setup
    config = wiki / ".synthadoc" / "config.toml"
    config.write_text(config.read_text() + '\n[server]\nallowed_hosts = ["wiki.example.com"]\n')
    with _client(wiki) as client:
        for n in range(11):                                  # the 11th failure starts the wait
            assert _proxied(client, "198.51.100.7", f"nobody{n}", "x").status_code == 401
        assert _proxied(client, "198.51.100.7", "alice", GOOD).status_code == 429
        # a different client behind the same proxy is not slowed by that one
        assert _proxied(client, "203.0.113.50", "alice", GOOD).status_code == 200


@pytest.mark.usefixtures("still_throttle_clock")
def test_the_address_throttle_still_slows_a_plain_loopback_sign_in(setup):
    wiki, _, _ = setup
    with _client(wiki) as client:
        for n in range(11):
            assert _login(client, f"nobody{n}", "x").status_code == 401
        assert _login(client, "alice", GOOD).status_code == 429
