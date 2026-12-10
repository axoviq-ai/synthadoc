# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""A request the server rejects as malformed never echoes what was sent.

FastAPI's default 422 body returns each rejected value under ``input``. A URL with a token, a
password in the wrong field, or anything else a caller got wrong would be sent back, and into
any proxy or log that records responses. The body now carries where the error is and what kind
it is, and nothing the caller typed.
"""
from __future__ import annotations

import logging

import pytest
from fastapi.testclient import TestClient

from synthadoc.integration.http_server import create_app

SECRET_URL = "https://example.com/doc?token=abcSECRET123xyz"
PASSPHRASE = "hunter2 hunter3 hunter4"


@pytest.fixture
def client(tmp_wiki, tmp_path_factory, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path_factory.mktemp("home") / "home"))
    with TestClient(create_app(wiki_root=tmp_wiki), base_url="http://localhost:7070",
                    client=("127.0.0.1", 50000)) as c:
        yield c


def test_a_422_names_the_field_and_the_kind_of_error_but_not_the_value(client):
    r = client.post("/query", json={"question": [SECRET_URL]})
    assert r.status_code == 422
    body = r.text
    assert "abcSECRET123xyz" not in body and "token=" not in body
    errors = r.json()["detail"]
    assert errors[0]["loc"] == ["body", "question"]
    assert errors[0]["type"] == "string_type"
    assert "input" not in errors[0] and "ctx" not in errors[0]


def test_a_secret_in_an_unexpected_field_is_not_echoed(client):
    r = client.post("/jobs/ingest", json={"source": 5, "password": PASSPHRASE})
    assert r.status_code == 422
    assert "hunter" not in r.text


def test_free_text_in_a_value_error_message_is_not_passed_on(client):
    """A validator's own ValueError text may quote the input, so only built-in messages stay."""
    from synthadoc.integration import http_server
    shaped = http_server._validation_body([
        {"type": "value_error", "loc": ("body", "x"), "msg": f"Value error, bad {PASSPHRASE}",
         "input": PASSPHRASE, "ctx": {"error": ValueError(PASSPHRASE)}},
        {"type": "string_too_short", "loc": ("body", "y"), "msg": "String should have at least 3 characters",
         "input": PASSPHRASE},
    ])
    assert "hunter" not in str(shaped)
    assert shaped["detail"][1]["msg"] == "String should have at least 3 characters"
    assert shaped["detail"][0]["msg"] == "Invalid value"


def test_a_rejected_request_leaves_no_value_in_the_log(client, caplog):
    caplog.set_level(logging.DEBUG)
    client.post("/query", json={"question": [SECRET_URL]})
    logs = caplog.text + "".join(f"{r.getMessage()}{r.exc_text or ''}" for r in caplog.records)
    assert "abcSECRET123xyz" not in logs
