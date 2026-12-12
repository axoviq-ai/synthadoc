# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""Nothing a caller sends as a credential reaches any log record, on either listener.

Canaries go in every place a credential travels (Authorization, Cookie, the CSRF header, an
API-key header, a body, a body that fails validation), and every record of every logger is
searched whole: message, arguments, traceback and extra fields. No redacting filter is
installed here, so this proves the values are never logged, not that they are masked.

The session and CSRF tokens the server issues are searched for too: they do not exist until
sign-in, so they are not canaries, and each is used again before the search.
"""
from __future__ import annotations

import logging

import pytest
from fastapi.testclient import TestClient

from synthadoc.auth.admin_key import ensure_admin_key
from synthadoc.auth.session_token import parse_session_token
from synthadoc.auth.store import AuthStore
from synthadoc.integration.http_server import create_app
from synthadoc.integration.listeners import ListenerMark

ADMIN = "http://127.0.0.1:17070"
PUBLIC = "http://localhost:7070"
LOOPBACK = ("127.0.0.1", 50000)
PASSWORD = "CANARY-password-zebra-7731"
BEARER = "CANARY-bearer-otter-1189"
COOKIE = "CANARY-cookie-heron-5502"
CSRF = "CANARY-csrf-lynx-9043"
APIKEY = "CANARY-apikey-ibis-6620"


class _Everything(logging.Handler):
    """Keeps each record as one string holding everything a formatter could print."""

    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.records: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        parts = [repr(record.__dict__)]                      # msg, args and every extra
        try:
            parts.append(record.getMessage())
        except Exception:                                    # noqa: BLE001
            pass
        if record.exc_info and record.exc_info[0] is not None:
            parts.append(logging.Formatter().formatException(record.exc_info))
        self.records.append("\n".join(parts))


@pytest.fixture
def everything():
    handler = _Everything()
    loggers = [logging.getLogger()] + [
        logger for logger in logging.Logger.manager.loggerDict.values()
        if isinstance(logger, logging.Logger) and not logger.propagate]
    saved = [(logger, logger.level) for logger in loggers]
    for logger in loggers:
        logger.addHandler(handler)
        logger.setLevel(logging.DEBUG)
    yield handler
    for logger, level in saved:
        logger.removeHandler(handler)
        logger.setLevel(level)


@pytest.fixture
def served(tmp_wiki, tmp_path_factory, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path_factory.mktemp("home") / "home"))
    for name in ("SYNTHADOC_SECRET_AUTH_ADMIN_KEY", "SYNTHADOC_SECRET_AUTH_ADMIN_KEY_FILE"):
        monkeypatch.delenv(name, raising=False)
    config = tmp_wiki / ".synthadoc" / "config.toml"
    config.write_text("[auth]\nenforce = true\n")
    store = AuthStore.open(tmp_wiki)
    store.create_user("alice", "operator", PASSWORD, rules="length")
    api_key = store.create_key("reader", ("read",)).key
    admin_key = ensure_admin_key(tmp_wiki).secret.reveal().decode()
    app = create_app(wiki_root=tmp_wiki)
    with TestClient(ListenerMark(app, "admin"), base_url=ADMIN, client=LOOPBACK) as admin, \
            TestClient(ListenerMark(app, "public"), base_url=PUBLIC, client=LOOPBACK) as public:
        yield {"admin": (admin, admin_key), "public": (public, api_key)}


def _send_everything(client, real_key) -> list:
    json_type = {"Content-Type": "application/json"}
    responses = []

    def go(method, path, **kwargs):
        responses.append(client.request(method, path, **kwargs))
        client.cookies.clear()

    auth = {"Authorization": f"Bearer {real_key}"}
    go("GET", "/status", headers=auth)                                  # a good key
    go("GET", "/status", headers={"Authorization": f"Bearer {BEARER}"})  # a bad one
    go("GET", "/status", headers={"Authorization": f"Basic {BEARER}"})
    go("GET", "/status", headers={"Cookie": f"synthadoc_sid_x={COOKIE}"})
    go("GET", "/status", headers={"X-API-Key": APIKEY})
    go("POST", "/jobs/lint", headers={"X-CSRF-Token": CSRF, "Cookie": f"synthadoc_sid_x={COOKIE}"},
       json={})
    go("POST", "/auth/login", json={"username": "alice", "password": PASSWORD})
    go("POST", "/auth/login", json={"username": "alice", "password": PASSWORD + "-wrong"})
    go("POST", "/auth/login", content=f'{{"password": "{PASSWORD}"'.encode(), headers=json_type)
    # Bodies that fail validation, from a caller that is allowed to reach the route.
    go("POST", "/query", headers=auth, json={"question": {"password": PASSWORD}})
    go("POST", "/query", headers=auth, content=f'{{"password": "{PASSWORD}"'.encode())
    go("POST", "/query", headers={**auth, **json_type}, content=f'["{PASSWORD}"]'.encode())
    go("POST", "/jobs/lint", headers={**auth, "X-CSRF-Token": CSRF}, json={"scope": [PASSWORD]})
    return responses


def _sign_in_and_use_the_session(public, client) -> dict:
    """Sign in (only the public listener offers it), then send the issued session and CSRF
    token to *client*. Returns the issued values, which no log record may hold."""
    signed_in = public.post("/auth/login", json={"username": "alice", "password": PASSWORD})
    public.cookies.clear()
    assert signed_in.status_code == 200, signed_in.text
    cookie = signed_in.headers["set-cookie"].split(";", 1)[0]
    token = cookie.split("=", 1)[1]
    csrf = signed_in.json()["csrf_token"]
    session = {"Cookie": cookie, "Sec-Fetch-Site": "same-origin"}

    me = client.get("/auth/me", headers=session)
    client.cookies.clear()
    if client is public:
        assert me.status_code == 200, "the session was not accepted, so its use proves nothing"
    unsafe = {**session, "Origin": str(client.base_url).rstrip("/"), "X-CSRF-Token": csrf}
    client.post("/query", headers=unsafe, json={"question": [token]})   # fails validation
    client.post("/auth/logout", headers=unsafe)
    client.cookies.clear()
    return {"issued session token": token, "issued session secret": parse_session_token(token)[1],
            "issued CSRF token": csrf}


def _secret_part(key: str) -> str:
    """The secret of a key, without its prefix and id: ``sd_<id>_<secret>`` or ``sda_<secret>``.

    Not "after the last underscore": an admin key's body is url-safe base64, which can contain
    ``_`` itself, and a one-character "secret" is found in every log line.
    """
    return key.split("_", 2)[2] if key.startswith("sd_") else key.split("_", 1)[1]


def test_the_secret_part_of_a_key_is_all_of_it_whatever_characters_it_has():
    admin = "sda_lXQGExMZAfTY4-WgtNQIXHyTKTnlcS3WEocqYpYew_I"
    assert _secret_part(admin) == "lXQGExMZAfTY4-WgtNQIXHyTKTnlcS3WEocqYpYew_I"
    assert _secret_part("sda__a_b_") == "_a_b_"
    assert _secret_part("sd_" + "ab" * 6 + "_" + "cd" * 32) == "cd" * 32


@pytest.mark.parametrize("listener", ["public", "admin"])
def test_no_credential_reaches_any_log_record(served, everything, listener):
    client, real_key = served[listener]
    issued = _sign_in_and_use_the_session(served["public"][0], client)
    responses = _send_everything(client, real_key)

    assert everything.records, "nothing was captured, so the test would prove nothing"
    logged = "\n".join(everything.records)
    secret = _secret_part(real_key)
    assert len(secret) >= 40, "a short secret would match ordinary log text"
    # Issued values come back from sign-in by design, so only the log is searched for them.
    for name, value in issued.items():
        assert value not in logged, f"the {name} is in a log record"
    for name, value in {"password": PASSWORD, "bearer": BEARER, "cookie": COOKIE, "csrf": CSRF,
                        "api-key header": APIKEY, "real key": real_key, "real secret": secret}.items():
        assert value not in logged, f"the {name} is in a log record"
        for response in responses:
            assert value not in response.text, f"the {name} came back from {response.request.url.path}"
