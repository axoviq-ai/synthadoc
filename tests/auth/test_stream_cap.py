# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""One key may hold at most ten MCP streams open at once."""
from __future__ import annotations

import asyncio

from synthadoc.auth.middleware import MAX_STREAMS_PER_KEY, AuthMiddleware
from synthadoc.auth.principal import Principal

ALICE = Principal("aaaaaaaaaaaa", "api_key", "alice", "viewer", frozenset({"read"}), "w")
BOB = Principal("bbbbbbbbbbbb", "api_key", "bob", "viewer", frozenset({"read"}), "w")
KEYS = {"sd_" + "a" * 12 + "_" + "1" * 64: ALICE, "sd_" + "b" * 12 + "_" + "2" * 64: BOB}
ALICE_KEY, BOB_KEY = list(KEYS)


class Auth:
    async def authenticate(self, credential, client_ip):
        return KEYS.get(credential)

    def close(self):
        pass


class Stream:
    """An inner app that answers, then keeps the stream open until released or failed."""

    def __init__(self):
        self.open: list[asyncio.Event] = []
        self.started = 0

    async def __call__(self, scope, receive, send):
        gate = asyncio.Event()
        self.open.append(gate)
        self.started += 1
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await gate.wait()
        if getattr(gate, "fail", False):
            raise RuntimeError("client went away")
        await send({"type": "http.response.body", "body": b""})


async def open_stream(app, key):
    scope = {"type": "http", "path": "/mcp/sse", "method": "GET", "client": ("10.0.0.9", 1),
             "headers": [(b"authorization", f"Bearer {key}".encode())]}
    sent: list[dict] = []

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(message):
        sent.append(message)

    try:
        await app(scope, receive, send)
    except RuntimeError:
        pass
    return sent


async def settle():
    for _ in range(20):
        await asyncio.sleep(0)


def make(stream):
    return AuthMiddleware(stream, authenticator=Auth(), enforce=True,
                          authorize=lambda scope, principal, path: True)


def status(sent):
    return sent[0]["status"]


def test_eleven_simultaneous_opens_admit_exactly_ten():
    async def run():
        stream = Stream()
        app = make(stream)
        tasks = [asyncio.create_task(open_stream(app, ALICE_KEY)) for _ in range(11)]
        await settle()
        refused = [t for t in tasks if t.done()]
        assert stream.started == MAX_STREAMS_PER_KEY == 10
        assert len(refused) == 1
        sent = refused[0].result()
        assert status(sent) == 429
        assert (b"retry-after", b"5") in sent[0]["headers"]
        for gate in stream.open:
            gate.set()
        await asyncio.gather(*tasks)
    asyncio.run(run())


def test_closing_a_stream_frees_its_slot():
    async def run():
        stream = Stream()
        app = make(stream)
        tasks = [asyncio.create_task(open_stream(app, ALICE_KEY)) for _ in range(10)]
        await settle()
        stream.open[0].set()
        await settle()
        again = asyncio.create_task(open_stream(app, ALICE_KEY))
        await settle()
        assert stream.started == 11 and not again.done()
        for gate in stream.open:
            gate.set()
        await asyncio.gather(*tasks, again)
    asyncio.run(run())


def test_a_stream_that_dies_with_an_error_frees_its_slot():
    async def run():
        stream = Stream()
        app = make(stream)
        tasks = [asyncio.create_task(open_stream(app, ALICE_KEY)) for _ in range(10)]
        await settle()
        stream.open[0].fail = True
        stream.open[0].set()
        await settle()
        again = asyncio.create_task(open_stream(app, ALICE_KEY))
        await settle()
        assert stream.started == 11
        for gate in stream.open:
            gate.set()
        await asyncio.gather(*tasks, again)
    asyncio.run(run())


def test_two_keys_do_not_share_a_count():
    async def run():
        stream = Stream()
        app = make(stream)
        tasks = [asyncio.create_task(open_stream(app, ALICE_KEY)) for _ in range(10)]
        tasks += [asyncio.create_task(open_stream(app, BOB_KEY)) for _ in range(10)]
        await settle()
        assert stream.started == 20
        for gate in stream.open:
            gate.set()
        await asyncio.gather(*tasks)
    asyncio.run(run())


def test_with_enforcement_off_nothing_is_capped():
    async def run():
        stream = Stream()
        app = AuthMiddleware(stream, authenticator=None, enforce=False)
        tasks = [asyncio.create_task(open_stream(app, "x")) for _ in range(15)]
        await settle()
        assert stream.started == 15
        for gate in stream.open:
            gate.set()
        await asyncio.gather(*tasks)
    asyncio.run(run())
