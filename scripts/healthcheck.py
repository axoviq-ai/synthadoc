# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Docker health check: ask the wiki's own server for /health.

Reads the port from the wiki's ``config.toml`` (default 7070). When ``[server] tls_cert`` is
set the server speaks only HTTPS and its certificate names the public address, so the check
connects to ``https://127.0.0.1`` without checking the name: the request never leaves the
container. A server that answers 200 but says ``{"status": "degraded"}`` (sign-in is on and it
cannot use its secret folder) is not healthy. Standard library only. Exit status 0 is healthy, 1 is not.
"""
from __future__ import annotations

import json
import ssl
import sys
import tomllib
import urllib.request

CONFIG = "/wiki/.synthadoc/config.toml"


def health_url(config_path: str) -> tuple[str, bool]:
    """The URL to ask and whether to verify the certificate."""
    with open(config_path, "rb") as handle:
        server = tomllib.load(handle).get("server", {})
    port = int(server.get("port", 7070))
    cert = server.get("tls_cert")
    if isinstance(cert, str) and cert.strip():
        return f"https://127.0.0.1:{port}/health", False
    return f"http://localhost:{port}/health", True


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    try:
        url, verify = health_url(args[0] if args else CONFIG)
        context = None if verify else ssl._create_unverified_context()   # noqa: SLF001
        with urllib.request.urlopen(url, timeout=4, context=context) as reply:
            raw = reply.read(4096)
        try:
            answer = json.loads(raw)
        except ValueError:                       # an older server, or something else: 200 is enough
            return 0
        if isinstance(answer, dict) and answer.get("status") == "degraded":
            return 1
    except Exception:                                                  # noqa: BLE001
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
