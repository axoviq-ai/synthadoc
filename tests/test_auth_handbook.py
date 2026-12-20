# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""The authentication handbook stays true to the code.

Its role and scope tables are generated from ``ROLE_SCOPES`` and the scope map; the commands it
shows must exist; its links must resolve; the error codes it names must be real.
"""
from __future__ import annotations

import importlib.util
import re
import shlex
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HANDBOOK = ROOT / "docs" / "auth-handbook.md"
TEXT = HANDBOOK.read_text(encoding="utf-8")


def _script():
    spec = importlib.util.spec_from_file_location("sync_auth_handbook", ROOT / "scripts" / "sync_auth_handbook.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ── generated tables ──────────────────────────────────────────────────────────────────────
def test_generated_tables_match_the_code():
    """Fails when ROLE_SCOPES or the scope map change without `python scripts/sync_auth_handbook.py`."""
    assert _script().apply(TEXT) == TEXT


def test_every_scope_in_the_code_has_a_plain_words_line():
    from synthadoc.auth.keys import SCOPES
    assert set(_script().SCOPE_TEXT) == set(SCOPES)


def test_the_tables_name_every_role_and_every_route():
    from synthadoc.auth import scope_map
    from synthadoc.auth.keys import ROLE_SCOPES
    for role in ROLE_SCOPES:
        assert f"**{role}**" in TEXT
    for method, path in scope_map.ROUTE_SCOPES:
        assert f"`{method} {path}`" in TEXT, f"{method} {path} is missing from the handbook"


def test_each_generated_block_appears_exactly_once():
    for name in ("roles", "scopes"):
        assert TEXT.count(f"<!-- generated:{name} -->") == 1 and TEXT.count(f"<!-- /generated:{name} -->") == 1


# ── commands ──────────────────────────────────────────────────────────────────────────────
def _command_tree():
    from typer.main import get_command
    from synthadoc.cli.main import app
    return get_command(app)


def _commands_in_code_blocks():
    """Every ``synthadoc ...`` line inside a ```bash block (output blocks have no language)."""
    found, lang = [], None
    for raw in TEXT.splitlines():
        if raw.startswith("```"):
            lang = None if lang is not None else (raw[3:].strip() or "")
            continue
        if lang != "bash":
            continue
        line = raw.strip()
        line = re.sub(r"^docker exec\s+(?:-\S+\s+|--user\s+\S+\s+)*\S+\s+", "", line)
        line = re.sub(r"^KEY=\$\(", "", line)
        line = re.sub(r"^printf\s+.*?\|\s*", "", line)
        line = re.sub(r"^#.*$", "", line)
        if line.startswith("synthadoc "):
            found.append(line.rstrip("\\").rstrip())
    return found


def test_the_handbook_shows_some_commands():
    assert len(_commands_in_code_blocks()) > 20


@pytest.mark.parametrize("line", sorted(set(_commands_in_code_blocks())))
def test_every_shown_command_exists_with_its_options(line):
    """Each ``synthadoc ...`` line names a real command path and only real options."""
    tokens = shlex.split(line.split("#")[0].replace("[--all]", "").replace("[--temporary]", ""), posix=True)[1:]
    root = node = _command_tree()
    for token in tokens:
        sub = getattr(node, "commands", {}).get(token)
        if token.startswith("-") or sub is None:
            break
        node = sub
    assert node is not root, f"unknown command: {line}"
    assert not hasattr(node, "commands"), f"a group, not a command (or an unknown subcommand): {line}"
    known = {opt for p in node.params for opt in (*p.opts, *p.secondary_opts)} | {"--help"}
    for token in tokens:
        if token.startswith("-"):
            assert token.split("=")[0] in known, f"{token} is not an option of the command in: {line}"


# ── links, anchors, wording, codes ────────────────────────────────────────────────────────
def _anchors(text: str) -> set[str]:
    out = set()
    for heading in re.findall(r"(?m)^#{1,6}\s+(.+)$", text):
        slug = re.sub(r"[^\w\s-]", "", heading.lower()).strip().replace(" ", "-")
        out.add(slug)
    return out


def test_links_and_anchors_resolve():
    own = _anchors(TEXT)
    for target in re.findall(r"\]\(([^)\s]+)\)", TEXT):
        if target.startswith("http"):
            continue
        path, _, anchor = target.partition("#")
        if path:
            assert (HANDBOOK.parent / path).exists(), f"missing file: {target}"
            if anchor and path.endswith(".md"):
                assert anchor in _anchors((HANDBOOK.parent / path).read_text(encoding="utf-8")), target
        else:
            assert anchor in own, f"no heading for #{anchor}"


def test_role_is_called_contributor_never_collaborator():
    assert "collaborator" not in TEXT.lower()


def test_error_codes_named_in_the_handbook_exist():
    errors = (ROOT / "synthadoc" / "errors.py").read_text(encoding="utf-8")
    for code in set(re.findall(r"ERR-[A-Z]+-\d{3}", TEXT)):
        assert f'"{code}"' in errors, f"{code} is not defined"


def test_no_document_still_says_v160_is_in_progress():
    """The release checklist: every "not yet available" marker is gone."""
    for path in [ROOT / "README.md", ROOT / "README-pypi.md", *(ROOT / "docs").glob("*.md")]:
        text = path.read_text(encoding="utf-8")
        assert "In progress (v1.6.0)" not in text and "\U0001f6a7" not in text, path.name


def test_the_documents_that_introduce_authentication_point_to_the_handbook():
    for name in ("design.md", "user-quick-start-guide.md", "docker-deploy.md"):
        assert "auth-handbook.md" in (ROOT / "docs" / name).read_text(encoding="utf-8"), name
    assert "docs/auth-handbook.md" in (ROOT / "README.md").read_text(encoding="utf-8")
    assert "auth-handbook.md" in (ROOT / "README-pypi.md").read_text(encoding="utf-8")


def test_the_design_and_the_handbook_point_to_the_threat_model_and_it_exists():
    model = ROOT / "docs" / "auth-threat-model.md"
    assert model.is_file()
    assert "auth-threat-model.md" in (ROOT / "docs" / "design.md").read_text(encoding="utf-8")
    assert "auth-threat-model.md" in TEXT
    assert "auth-handbook.md" in model.read_text(encoding="utf-8")


def test_every_link_in_the_threat_model_resolves():
    text = (ROOT / "docs" / "auth-threat-model.md").read_text(encoding="utf-8")
    for target in re.findall(r"\]\(([^)#]+\.md)(?:#[^)]*)?\)", text):
        assert (ROOT / "docs" / target).is_file(), target


def test_the_command_check_can_fail(monkeypatch):
    """A guard for the parametrised test above: a made-up command or option is caught."""
    root = _command_tree()
    assert "frobnicate" not in root.commands and "user" in root.commands
    assert "--nonsense" not in {o for p in root.commands["user"].commands["add"].params for o in p.opts}


def test_every_screenshot_is_used_and_every_embedded_image_exists():
    images = ROOT / "docs" / "images" / "auth"
    used = set(re.findall(r"!\[[^\]]*\]\(images/auth/([^)]+)\)", TEXT))
    assert used and used == {p.name for p in images.glob("*.png")}


def test_the_tls_section_states_the_proxy_conditions_the_server_really_applies():
    """The section's three conditions are the ones transport.py applies; if the code changes,
    revisit the text."""
    source = (ROOT / "synthadoc" / "auth" / "transport.py").read_text(encoding="utf-8")
    assert "x-forwarded-proto" in source.lower() and "x-forwarded-for" in source.lower()
    assert "allowed_hosts" in TEXT and "X-Forwarded-Proto" in TEXT and "X-Forwarded-For" in TEXT
    assert "trusted_proxies" not in TEXT                   # not a setting this server has
