# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Is this request over HTTPS, and is it safe to sign in over it?"""
from __future__ import annotations

import pytest

from synthadoc.auth.transport import request_is_https, sign_in_transport_ok


def scope(*, scheme="http", client="127.0.0.1", host="localhost:7070", **headers):
    items = [(b"host", host.encode())] if host is not None else []
    items += [(k.replace("_", "-").encode(), v.encode()) for k, v in headers.items()]
    return {"type": "http", "scheme": scheme, "client": (client, 5000) if client else None,
            "headers": items, "method": "POST", "path": "/auth/login"}


def test_https_directly():
    assert request_is_https(scope(scheme="https", client="10.0.0.9", host="wiki.example.org"),
                            proxy_names=[])


def test_plain_http_is_not_https():
    assert not request_is_https(scope(), proxy_names=[])


@pytest.mark.parametrize("client,host,proxy_names,forwarded,expected", [
    ("127.0.0.1", "wiki.example.org", ["wiki.example.org"], "https", True),      # a local proxy, a listed name
    ("::1", "wiki.example.org", ["WIKI.example.org"], "https", True),             # case does not matter
    ("10.0.0.9", "wiki.example.org", ["wiki.example.org"], "https", False),       # not from loopback
    ("127.0.0.1", "other.example.org", ["wiki.example.org"], "https", False),     # an unlisted name
    ("127.0.0.1", "wiki.example.org", [], "https", False),                        # nothing configured
    ("127.0.0.1", "wiki.example.org", ["wiki.example.org"], "http", False),
    ("127.0.0.1", "wiki.example.org", ["wiki.example.org"], "https, http", False),  # not exactly one value
    ("127.0.0.1", "wiki.example.org", ["wiki.example.org"], None, False),
])
def test_forwarded_protocol_is_trusted_only_from_loopback_for_a_listed_name(
        client, host, proxy_names, forwarded, expected):
    extra = {"x_forwarded_proto": forwarded} if forwarded is not None else {}
    assert request_is_https(scope(client=client, host=host, **extra), proxy_names=proxy_names) is expected


@pytest.mark.parametrize("client,host,expected", [
    ("127.0.0.1", "localhost:7070", True),
    ("127.0.0.1", "127.0.0.1:7070", True),
    ("::1", "[::1]:7070", True),
    ("::ffff:127.0.0.1", "localhost", True),
    ("10.0.0.9", "localhost:7070", False),            # another machine claiming a local name
    ("127.0.0.1", "wiki.example.org", False),          # a local proxy forwarding a public name
    ("127.0.0.1", None, False),
    (None, "localhost", False),
])
def test_plain_http_sign_in_is_for_this_machine_only(client, host, expected):
    assert sign_in_transport_ok(scope(client=client, host=host), proxy_names=[]) is expected


def test_sign_in_over_https_is_fine_from_anywhere():
    assert sign_in_transport_ok(scope(scheme="https", client="10.0.0.9", host="wiki.example.org"),
                                proxy_names=[])


@pytest.mark.parametrize("extra", [
    {"x_forwarded_for": "203.0.113.5"},
    {"x_forwarded_host": "wiki.example.org"},
    {"forwarded": "for=203.0.113.5;proto=https"},
    {"x_forwarded_proto": "http"},
])
def test_any_forwarding_header_means_a_proxy_so_a_local_host_name_is_not_enough(extra):
    # a proxy that rewrites Host to 127.0.0.1 must not make the request look local
    assert not sign_in_transport_ok(scope(host="127.0.0.1:7070", **extra), proxy_names=[])


def test_a_listed_proxy_that_says_https_is_accepted_whatever_else_it_forwards():
    assert sign_in_transport_ok(
        scope(host="wiki.example.org", x_forwarded_for="203.0.113.5", x_forwarded_proto="https"),
        proxy_names=["wiki.example.org"])


def test_a_proxy_that_rewrites_host_to_loopback_is_refused_even_with_https_forwarded():
    assert not sign_in_transport_ok(
        scope(host="127.0.0.1:7070", x_forwarded_for="203.0.113.5", x_forwarded_proto="https"),
        proxy_names=["wiki.example.org"])


def test_the_operator_opt_out_accepts_plain_http_from_anywhere_even_through_a_proxy():
    assert sign_in_transport_ok(scope(client="10.0.0.9", host="wiki.example.org"),
                                proxy_names=[], allow_plain_http=True)
    assert sign_in_transport_ok(scope(host="127.0.0.1:7070", x_forwarded_for="203.0.113.5"),
                                proxy_names=[], allow_plain_http=True)
    assert not sign_in_transport_ok(scope(client="10.0.0.9", host="wiki.example.org"), proxy_names=[])
