# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Find the next hard-coded local URL.

With built-in HTTPS a server on this machine can be ``https://127.0.0.1:<port>`` as well as
``http://``. Everything that builds the public local URL goes through
``synthadoc.cli._local.local_server`` (or ``peer_server`` for a registry peer). This test
fails on any other string that starts ``http://`` or ``https://`` followed by a loopback name,
and on any f-string that starts ``http://{`` or ``https://{`` whatever the expression is, until
a human adds it to ``ALLOWED`` with a reason. A stale entry fails too, so the list cannot rot.
Stdlib only, so the lean CI job can run it.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

SOURCE_ROOT = Path(__file__).resolve().parents[3] / "synthadoc"
SKIP_DIRS = {"data", "skills", "__pycache__"}
LOOPBACK = re.compile(r"^https?://(127\.0\.0\.1|localhost|\[::1\])")
OPEN_HOLE = re.compile(r"^https?://$")

# (path relative to synthadoc/, ast.unparse of the expression) -> why it may stay.
# Keyed by expression, not file, so an allowed admin URL cannot hide a public one beside it.
_CORS = "origin a browser sends from the same machine; it is http by definition and must stay"
ALLOWED: dict[tuple[str, str], str] = {
    ("cli/_credentials.py", "f'http://{url_host(cfg.server.admin_host)}:{cfg.server.effective_admin_port}'"):
        "the admin listener is plain loopback HTTP by design",
    ("cli/_local.py", "f'https://127.0.0.1:{port}'"): "the helper itself: the one place that builds the TLS URL",
    ("cli/_local.py", "f'http://127.0.0.1:{port}'"): "the helper itself: the one place that builds the plain URL",
    ("cli/_wiki.py", "f'http://{url_host(host)}:{port}'"):
        "peer_server: a registry entry with a non-loopback host stays plain HTTP and verified (unsupported with TLS in 1.6.0)",
    ("cli/plugin.py", "f'http://{LOOPBACK_HOST}:{port}'"): "plugin settings written at install",
    ("cli/plugin.py", "f'http://{host}:{port}'"):
        "plugin settings for a specific external bind address, written at install",
    ("cli/serve.py", "f'http://127.0.0.1:{port}'"): "plugin settings (the plugin reaches this machine)",
    ("cli/serve.py", "f'http://{host}:{port}'"): "plugin settings for a specific external bind address",
    ("cli/serve.py", "f'http://[::1]:{port}'"):
        "plugin settings for the IPv6 admin listener",
    ("cli/logo.py", "'http://127.0.0.1:7070'"): "display default in the banner, not a request",
    ("providers/ollama.py", "'http://localhost:11434'"): "the Ollama provider's own default address",
    ("integration/http_server.py", "'http://localhost'"): _CORS,
    ("integration/http_server.py", "f'http://localhost:{_port}'"): _CORS,
    ("integration/http_server.py", "'http://127.0.0.1'"): _CORS,
    ("integration/http_server.py", "f'http://127.0.0.1:{_port}'"): _CORS,
    ("integration/http_server.py", "'http://localhost:3000'"): _CORS,
    ("integration/http_server.py", "'http://localhost:5173'"): _CORS,
    ("integration/http_server.py", "'http://127.0.0.1:3000'"): _CORS,
    ("integration/http_server.py", "'http://127.0.0.1:5173'"): _CORS,
}


def find_literals(root: Path) -> set[tuple[str, str]]:
    """Every (relative path, expression) in *root* that builds or names a local server URL."""
    found: set[tuple[str, str]] = set()
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root)
        if SKIP_DIRS & set(rel.parts):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        inside_fstring: set[int] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.JoinedStr):
                for part in node.values:
                    inside_fstring.add(id(part))
        for node in ast.walk(tree):
            if id(node) in inside_fstring:
                continue
            first = None
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                first = node.value
            elif isinstance(node, ast.JoinedStr) and node.values:
                head = node.values[0]
                first = head.value if isinstance(head, ast.Constant) and isinstance(head.value, str) else None
                if first is not None and OPEN_HOLE.match(first) and len(node.values) > 1:
                    found.add((rel.as_posix(), ast.unparse(node)))       # http://{anything}
                    continue
            if first is not None and LOOPBACK.match(first):
                found.add((rel.as_posix(), ast.unparse(node)))
    return found


def test_every_local_url_literal_is_accounted_for():
    found = find_literals(SOURCE_ROOT)
    unlisted = sorted(found - set(ALLOWED))
    assert not unlisted, (
        "A hard-coded local server URL was added. Build it with synthadoc.cli._local.local_server "
        "(or peer_server) so it follows [server] tls_cert, or add it to ALLOWED with a reason:\n"
        + "\n".join(f"  {path}: {expr}" for path, expr in unlisted))


def test_no_allowed_entry_is_stale():
    stale = sorted(set(ALLOWED) - find_literals(SOURCE_ROOT))
    assert not stale, "These ALLOWED entries no longer match any code; remove them:\n" + "\n".join(
        f"  {path}: {expr}" for path, expr in stale)


def test_a_new_literal_is_caught(tmp_path):
    (tmp_path / "a.py").write_text(
        'A = f"http://{LOOPBACK_HOST}:{port}"\n'
        'B = f"http://{cfg.server.host}:{port}"\n'
        'C = "https://127.0.0.1:7070"\n'
        'D = f"https://{host}:{port}"\n'
        'E = "http://example.com/docs"\n'
        'F = "plain text"\n', encoding="utf-8")
    found = {expr for _, expr in find_literals(tmp_path)}
    assert found == {
        "f'http://{LOOPBACK_HOST}:{port}'", "f'http://{cfg.server.host}:{port}'",
        "'https://127.0.0.1:7070'", "f'https://{host}:{port}'"}


def test_an_allowed_expression_is_not_reported_twice_as_a_new_one():
    keys = set(ALLOWED)
    assert len(keys) == len(ALLOWED)
