# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Which address a request counts under: the peer's, or a same-host proxy's last entry."""
from synthadoc.auth.transport import (bounded_text, client_address, is_loopback_address,
                                      looks_proxied)

PROXY = ("wiki.example.com",)


def scope(peer="203.0.113.9", host="wiki.example.com", **headers):
    items = [(b"host", host.encode())]
    items += [(k.replace("_", "-").encode(), v.encode()) for k, v in headers.items()]
    return {"type": "http", "client": (peer, 5555) if peer else None, "headers": items}


def test_no_forwarded_header_gives_the_peer():
    assert client_address(scope(peer="198.51.100.4"), proxy_names=PROXY) == "198.51.100.4"


def test_same_host_proxy_gives_the_last_forwarded_entry():
    s = scope(peer="127.0.0.1", x_forwarded_for="1.1.1.1, 2.2.2.2")
    assert client_address(s, proxy_names=PROXY) == "2.2.2.2"


def test_a_client_written_first_entry_changes_nothing():
    a = scope(peer="127.0.0.1", x_forwarded_for="9.9.9.9, 2.2.2.2")
    b = scope(peer="127.0.0.1", x_forwarded_for="8.8.8.8, 2.2.2.2")
    assert client_address(a, proxy_names=PROXY) == client_address(b, proxy_names=PROXY) == "2.2.2.2"


def test_unlisted_host_is_not_trusted():
    s = scope(peer="127.0.0.1", host="other.example.com", x_forwarded_for="2.2.2.2")
    assert client_address(s, proxy_names=PROXY) == "127.0.0.1"


def test_non_loopback_peer_cannot_forward():
    s = scope(peer="198.51.100.4", x_forwarded_for="2.2.2.2")
    assert client_address(s, proxy_names=PROXY) == "198.51.100.4"


def test_garbage_last_entry_falls_back_to_the_peer():
    for value in ("", " ", "1.1.1.1, ", "not an address, nope"):
        s = scope(peer="127.0.0.1", x_forwarded_for=value)
        assert client_address(s, proxy_names=PROXY) == "127.0.0.1", value


def test_no_peer_gives_none():
    assert client_address(scope(peer=None), proxy_names=PROXY) is None


def test_looks_proxied_and_loopback_helpers():
    assert looks_proxied(scope(x_forwarded_proto="https"))
    assert looks_proxied(scope(forwarded="for=1.1.1.1"))
    assert not looks_proxied(scope())
    assert is_loopback_address("127.0.0.1") and is_loopback_address("::1")
    assert is_loopback_address("::ffff:127.0.0.1")
    assert not is_loopback_address("203.0.113.9") and not is_loopback_address(None)


def test_bounded_text_cuts_and_cleans():
    out = bounded_text("a\x00b\n\x1b[31m" + "x" * 300)
    assert len(out) == 100
    assert all(ord(c) >= 32 and ord(c) != 127 for c in out)
    assert bounded_text(None) == "None"


def test_separate_forwarded_for_lines_count_as_one_list():
    """HAProxy-style proxies add their own header line; the client's line comes first."""
    s = scope(peer="127.0.0.1")
    s["headers"] += [(b"x-forwarded-for", b"1.1.1.1"), (b"x-forwarded-for", b"9.9.9.9")]
    assert client_address(s, proxy_names=PROXY) == "9.9.9.9"


def test_forwarded_client_is_none_unless_a_listed_host_gives_a_usable_last_entry():
    from synthadoc.auth.transport import forwarded_client
    good = scope(peer="127.0.0.1", x_forwarded_for="1.1.1.1, 2.2.2.2")
    assert forwarded_client(good, proxy_names=PROXY) == "2.2.2.2"
    assert forwarded_client(scope(peer="127.0.0.1"), proxy_names=PROXY) is None
    assert forwarded_client(scope(peer="127.0.0.1", forwarded="for=2.2.2.2"), proxy_names=PROXY) is None
    assert forwarded_client(scope(peer="127.0.0.1", x_forwarded_for="1.1.1.1, nope"),
                            proxy_names=PROXY) is None
    unlisted = scope(peer="127.0.0.1", host="other.example.com", x_forwarded_for="2.2.2.2")
    assert forwarded_client(unlisted, proxy_names=PROXY) is None
