# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Checks for a request authenticated by cookie: nothing ambient may act for the user."""
from __future__ import annotations

import hmac
from unittest.mock import patch

import pytest

from synthadoc.auth.csrf import cookie_request_refusal, own_origin
from synthadoc.auth.session_token import csrf_token, generate_session

SECRET = generate_session().secret
TOKEN = csrf_token(SECRET)


def scope(method="POST", host="localhost:7070", scheme="http", **headers):
    items = [(b"host", host.encode())] if host else []
    items += [(k.replace("_", "-").encode(), v.encode()) for k, v in headers.items()]
    return {"type": "http", "method": method, "scheme": scheme, "headers": items,
            "client": ("127.0.0.1", 1), "path": "/jobs/lint"}


def refusal(**kwargs):
    proxy_names = kwargs.pop("proxy_names", ())
    return cookie_request_refusal(scope(**kwargs), SECRET, proxy_names=proxy_names)


def test_the_own_origin_is_built_from_the_scheme_and_host():
    assert own_origin(scope()) == "http://localhost:7070"
    assert own_origin(scope(scheme="https", host="wiki.example.org")) == "https://wiki.example.org"
    assert own_origin(scope(host=None)) is None


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_a_state_changing_request_needs_the_token_and_the_own_origin(method):
    good = dict(method=method, origin="http://localhost:7070", x_csrf_token=TOKEN)
    assert refusal(**good) is None
    assert refusal(**{k: v for k, v in good.items() if k != "x_csrf_token"})       # no token
    assert refusal(**{**good, "x_csrf_token": "0" * 64})
    assert refusal(**{**good, "x_csrf_token": TOKEN[:-1]})
    assert refusal(**{k: v for k, v in good.items() if k != "origin"})            # no Origin at all
    assert refusal(**{**good, "origin": "http://evil.example"})
    assert refusal(**{**good, "origin": "https://localhost:7070"})                # other scheme
    assert refusal(**{**good, "origin": "http://localhost:7071"})                 # another wiki's port


@pytest.mark.parametrize("origin", ["http://localhost:3000", "http://localhost:5173",
                                    "http://127.0.0.1:5173", "app://obsidian.md"])
def test_the_origins_cors_allows_for_development_do_not_count_for_cookies(origin):
    assert refusal(method="POST", origin=origin, x_csrf_token=TOKEN)


def test_a_listed_proxy_name_counts_as_the_own_origin():
    request = dict(method="POST", host="127.0.0.1:7070", origin="https://wiki.example.org",
                   x_csrf_token=TOKEN)
    assert refusal(**request)
    assert refusal(**request, proxy_names=["wiki.example.org"]) is None
    assert refusal(**{**request, "origin": "https://other.example.org"}, proxy_names=["wiki.example.org"])


def test_a_state_changing_request_marked_cross_site_is_refused_even_with_a_valid_token():
    assert refusal(method="POST", origin="http://localhost:7070", x_csrf_token=TOKEN,
                   sec_fetch_site="same-site")
    assert refusal(method="POST", origin="http://localhost:7070", x_csrf_token=TOKEN,
                   sec_fetch_site="same-origin") is None


def test_the_token_comparison_is_constant_time():
    with patch("synthadoc.auth.csrf.hmac.compare_digest", wraps=hmac.compare_digest) as compare:
        refusal(method="POST", origin="http://localhost:7070", x_csrf_token=TOKEN)
    assert compare.called


@pytest.mark.parametrize("method", ["GET", "HEAD", "OPTIONS"])
def test_a_read_needs_to_come_from_the_page_itself(method):
    assert refusal(method=method, sec_fetch_site="same-origin") is None
    assert refusal(method=method, sec_fetch_site="none") is None                  # typed or bookmarked
    assert refusal(method=method, sec_fetch_site="same-site")                     # another local port
    assert refusal(method=method, sec_fetch_site="cross-site")
    assert refusal(method=method, origin="http://localhost:7070") is None         # old browsers
    assert refusal(method=method, origin="http://localhost:5173")
    assert refusal(method=method, origin="http://evil.example")
    assert refusal(method=method) is None                                         # not a browser


def test_a_read_marked_same_origin_but_carrying_a_foreign_origin_is_still_refused():
    assert refusal(method="GET", sec_fetch_site="same-origin", origin="http://evil.example")
