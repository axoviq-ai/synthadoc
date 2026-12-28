# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026-2027 Paul Chen / axoviq.com
"""The SDK stays a light package that agrees with the server it is released with."""
from __future__ import annotations

import ast
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import synthadoc_sdk
from synthadoc.auth import keys
from synthadoc.auth.scope_map import ROUTE_SCOPES
from synthadoc.core.queue import JobStatus as ServerJobStatus
from synthadoc_sdk import client as sdk_client

ROOT = Path(__file__).resolve().parents[2]
SDK = ROOT / "sdk" / "python"


def test_it_depends_on_httpx_alone():
    project = tomllib.loads((SDK / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["name"] == "synthadoc-sdk"
    assert [re.split(r"[<>=!~ ]", d)[0] for d in project["dependencies"]] == ["httpx"]


def test_it_imports_nothing_from_the_server():
    for path in (SDK / "src").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                     else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
            assert not [n for n in names if n.split(".")[0] == "synthadoc"], path


def test_its_version_is_the_release_version():
    assert synthadoc_sdk.__version__ == (ROOT / "VERSION").read_text(encoding="utf-8").strip()


def test_the_bump_script_moves_it():
    assert "synthadoc_sdk" in (ROOT / "scripts" / "bump_version.py").read_text(encoding="utf-8")


def test_job_statuses_match_the_server():
    assert {s.value for s in synthadoc_sdk.JobStatus} == {s.value for s in ServerJobStatus}


def test_role_hints_match_the_server():
    for scope, role in sdk_client.ROLE_FOR_SCOPE.items():
        lowest = next(r for r, scopes in keys.ROLE_SCOPES.items() if scope in scopes)
        assert role == lowest
    assert set(sdk_client.ROLE_FOR_SCOPE) == set(keys.SCOPES)


def test_the_permission_each_call_asks_for_matches_the_server():
    for call, scope in sdk_client.CALL_SCOPES.items():
        assert ROUTE_SCOPES.get(call) == scope, call


def test_it_loads_without_the_server_package():
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import synthadoc_sdk; "
            "assert 'synthadoc' not in sys.modules, sorted(sys.modules)")
    subprocess.run([sys.executable, "-c", code, str(SDK / "src")], check=True)
