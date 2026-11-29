# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""The live suites' server helpers fail fast and say why (this file sits outside tests/live, which the normal run skips).

A Windows machine can reserve a block of TCP ports (Hyper-V, WSL, Docker); a server asked to
use one cannot bind it, and a fixture that discards the server's output then waits a full
minute before reporting a timeout that names no cause.
"""
from __future__ import annotations

import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent / "live"))
from live_helpers import log_tail, require_bindable, wait_for_server  # noqa: E402


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_a_free_port_is_accepted():
    require_bindable(_free_port(), env_var="SOME_PORT")


def test_a_port_that_cannot_be_bound_is_named_with_the_way_out():
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        port = busy.getsockname()[1]
        with pytest.raises(RuntimeError) as info:
            require_bindable(port, env_var="SYNTHADOC_LIVE_COORD_PORT")
    text = str(info.value)
    assert str(port) in text and "SYNTHADOC_LIVE_COORD_PORT" in text
    assert "excludedportrange" in text                  # the Windows reserved-range check


def test_the_log_tail_is_the_end_of_the_file(tmp_path):
    log = tmp_path / "serve.log"
    log.write_text("\n".join(f"line {i}" for i in range(100)), encoding="utf-8")
    tail = log_tail(log, lines=3)
    assert tail.splitlines() == ["line 97", "line 98", "line 99"]
    assert log_tail(tmp_path / "missing.log") == ""


def test_a_server_that_exits_is_reported_at_once_with_its_output(tmp_path):
    log = tmp_path / "serve.log"
    with open(log, "wb") as out:
        proc = subprocess.Popen(
            [sys.executable, "-c", "print('ERR port is reserved'); raise SystemExit(3)"],
            stdout=out, stderr=subprocess.STDOUT)
    proc.wait(30)
    started = time.monotonic()
    with pytest.raises(RuntimeError) as info:
        wait_for_server(_free_port(), proc, log, timeout=30)
    assert time.monotonic() - started < 5               # not the full timeout
    assert "ERR port is reserved" in str(info.value) and "3" in str(info.value)


def test_a_server_that_never_answers_times_out_with_its_output(tmp_path):
    log = tmp_path / "serve.log"
    with open(log, "wb") as out:
        proc = subprocess.Popen([sys.executable, "-c", "print('starting', flush=True); "
                                 "import time; time.sleep(60)"],
                                stdout=out, stderr=subprocess.STDOUT)
    try:
        time.sleep(1)
        with pytest.raises(TimeoutError) as info:
            wait_for_server(_free_port(), proc, log, timeout=2)
        assert "starting" in str(info.value)
    finally:
        proc.kill()
        proc.wait(10)


def test_a_server_that_answers_is_accepted(tmp_path):
    import http.server
    import threading

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            wait_for_server(server.server_address[1], proc, tmp_path / "none.log", timeout=10)
        finally:
            proc.kill()
            proc.wait(10)
    finally:
        server.shutdown()
        server.server_close()
