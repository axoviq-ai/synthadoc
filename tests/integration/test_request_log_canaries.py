# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""Nothing a caller sends as a credential reaches any log record, on either listener.

Canaries go in every place a credential travels (Authorization, Cookie, the CSRF header, an
API-key header, a body, a body that fails validation), and every record of every logger is
searched whole: message, arguments, traceback and extra fields. No redacting filter is
installed here, so this proves the values are never logged, not that they are masked.
"""
from __future__ import annotations

import logging

import pytest
from fastapi.testclient import TestClient

from synthadoc.auth.admin_key import ensure_admin_key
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


@pytest.mark.parametrize("listener", ["public", "admin"])
def test_no_credential_reaches_any_log_record(served, everything, listener):
    client, real_key = served[listener]
    responses = _send_everything(client, real_key)

    assert everything.records, "nothing was captured, so the test would prove nothing"
    logged = "\n".join(everything.records)
    secret = real_key.rsplit("_", 1)[-1]             # the secret part, without the key id
    for name, value in {"password": PASSWORD, "bearer": BEARER, "cookie": COOKIE, "csrf": CSRF,
                        "api-key header": APIKEY, "real key": real_key, "real secret": secret}.items():
        assert value not in logged, f"the {name} is in a log record"
        for response in responses:
            assert value not in response.text, f"the {name} came back from {response.request.url.path}"
