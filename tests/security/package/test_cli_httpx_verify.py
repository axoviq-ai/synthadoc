# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Every httpx call in synthadoc/cli says what it does about certificate checking.

A call to this machine's own server must pass ``verify=`` (from ``LocalServer``/``Target``) or it
fails against a server that serves TLS, with a misleading "no server is running". The scan reads
the syntax tree, so a new call without ``verify=`` fails here whatever its URL looks like.
"""
from __future__ import annotations

import ast
from pathlib import Path

CLI = Path(__file__).resolve().parents[3] / "synthadoc" / "cli"
_METHODS = {"get", "post", "put", "patch", "delete", "head", "request", "stream", "Client", "AsyncClient"}

# (file, call) -> why it does not pass verify=. Anything else must.
ALLOWED = {
    ("_credentials.py", "httpx.Client"):
        "the admin-key proof: always the plain loopback admin listener, never the public TLS port",
    ("plugin.py", "httpx.get"):
        "downloads from a fixed public https release URL: the default (verified) is what is wanted",
}


def find_unverified() -> list[tuple[str, str, int]]:
    found = []
    for path in sorted(CLI.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "httpx"
                    and node.func.attr in _METHODS):
                continue
            if any(kw.arg == "verify" for kw in node.keywords):
                continue
            found.append((path.name, f"httpx.{node.func.attr}", node.lineno))
    return found


def test_every_cli_httpx_call_passes_verify_or_is_listed_with_a_reason():
    unlisted = [f"{f}:{n}: {call}" for f, call, n in find_unverified() if (f, call) not in ALLOWED]
    assert not unlisted, "pass verify= (from the Target or LocalServer) or list it with a reason:\n" + "\n".join(unlisted)


def test_allow_list_has_no_stale_entries():
    used = {(f, call) for f, call, _ in find_unverified()}
    assert not [k for k in ALLOWED if k not in used]
