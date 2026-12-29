# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026-2027 Paul Chen / axoviq.com
"""The SDK stays a light package that agrees with the server it is released with."""
from __future__ import annotations

import ast
import inspect
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import synthadoc_sdk
from synthadoc.auth import keys
from synthadoc.auth.scope_map import ROUTE_SCOPES
from synthadoc.core.queue import JobStatus as ServerJobStatus
from synthadoc.integration.http_server import IngestRequest, QueryRequest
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


def _parameters(method):
    return set(inspect.signature(method).parameters) - {"self"}


def test_ingest_offers_everything_the_server_accepts():
    # refresh has its own method, so it cannot be combined with force.
    assert _parameters(synthadoc_sdk.SynthadocClient.ingest) == set(IngestRequest.model_fields) - {"refresh"}


def test_query_offers_everything_the_server_acts_on():
    # "save" is accepted but never read by the server, so offering it would promise nothing.
    assert _parameters(synthadoc_sdk.SynthadocClient.query) == set(QueryRequest.model_fields) - {"save"}


def _public():
    """(name, object) for every public class, method and property."""
    for name in synthadoc_sdk.__all__:
        cls = getattr(synthadoc_sdk, name)
        yield name, cls
        for member, value in vars(cls).items():
            if not member.startswith("_") and (inspect.isfunction(value)
                                               or isinstance(value, (property, classmethod))):
                yield f"{name}.{member}", value


def test_everything_public_is_documented_in_the_code():
    """The API reference is generated from these docstrings."""
    missing = [name for name, value in _public()
               if not (getattr(value, "__func__", value).__doc__ or "").strip()
               # dataclass writes "Name(field, ...)" when there is no docstring
               or getattr(value, "__doc__", "").startswith(f"{name}(")]
    assert missing == []


def test_the_readme_covers_every_call_option_and_error():
    readme = (SDK / "README.md").read_text(encoding="utf-8")
    client = synthadoc_sdk.SynthadocClient
    for name, method in vars(client).items():
        if name.startswith("_"):
            continue
        assert f"`{name}(" in readme, name
        for parameter in _parameters(method):
            assert parameter in readme, (name, parameter)
    for name in synthadoc_sdk.__all__:
        assert name in readme, name
