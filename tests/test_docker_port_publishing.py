# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Everything we tell users to run must publish the server's port on this machine only.

``-p 7070:7070`` publishes on every interface, IPv4 and IPv6, and the server has no
authentication by default.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = sorted((ROOT / "docker" / "compose").glob("*.yml"))
TEXTS = [ROOT / "README.md", ROOT / "README-pypi.md", *sorted((ROOT / "docs").glob("*.md")),
         ROOT / "synthadoc" / "cli" / "serve.py", *COMPOSE]

# A port, or the variable serve prints, with no address in front of it.
_PORT = r"(?:\d+|\{effective_port\})"
_OPEN_FLAG = re.compile(rf"""(?:(?<![\w-])-p|--publish)[ =]+["']?{_PORT}:{_PORT}""")


@pytest.mark.parametrize("path", TEXTS, ids=lambda p: p.relative_to(ROOT).as_posix())
def test_no_command_publishes_on_every_interface(path):
    found = [f"{n}: {line.strip()[:100]}"
             for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
             if _OPEN_FLAG.search(line)]
    assert not found, "publish with 127.0.0.1:<port>:<port>:\n" + "\n".join(found)


@pytest.mark.parametrize("path", COMPOSE, ids=lambda p: p.name)
def test_every_compose_port_is_bound_to_localhost(path):
    yaml = pytest.importorskip("yaml")
    services = yaml.safe_load(path.read_text(encoding="utf-8"))["services"]
    published = [str(p) for service in services.values() for p in service.get("ports", [])]
    assert published
    assert all(p.startswith("127.0.0.1:") for p in published), published
