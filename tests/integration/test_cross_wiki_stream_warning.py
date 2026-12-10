# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""The cross-wiki stream tells the client which peer was left out and why."""
from __future__ import annotations

import json

from synthadoc.auth import peers

from tests.integration.test_cross_wiki_auth import pair  # noqa: F401  (the two-app fixture)

URL = "/cross-wiki/query/stream"


def sse(text: str) -> dict:
    events = {}
    for block in text.strip().split("\n\n"):
        name, data = block.split("\n", 1)
        events[name.removeprefix("event: ")] = json.loads(data.removeprefix("data: "))
    return events


def test_the_stream_says_which_peer_was_left_out_also_when_the_answer_is_cached(pair):  # noqa: F811
    client, viewer, _coord, _peer, _registry = pair
    params = {"q": "what is in the wikis, really?"}
    first = sse(client.get(URL, params=params, headers=viewer).text)
    assert "peerwiki: not linked" in first["done"]["routing_warning"]
    again = sse(client.get(URL, params=params, headers=viewer).text)          # a cache hit
    assert "peerwiki: not linked" in again["done"]["routing_warning"]


def test_the_stream_has_no_warning_when_every_peer_answers(pair):  # noqa: F811
    client, viewer, coord, peer, _registry = pair
    peers.link(coord, peer)
    events = sse(client.get(URL, params={"q": "anything linked?"}, headers=viewer).text)
    assert events["done"]["routing_warning"] == ""
