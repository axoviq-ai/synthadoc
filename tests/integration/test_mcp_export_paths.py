# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""The MCP export tool writes under the wiki's exports/ folder only."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from synthadoc.integration.mcp_server import create_mcp_server
from synthadoc.storage.wiki import WikiStorage

PAGE = "---\ntitle: P\nstatus: active\n---\nbody\n"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNTHADOC_HOME", str(tmp_path / "home"))
    root = tmp_path / "wiki-root"
    (root / "wiki").mkdir(parents=True)
    (root / ".synthadoc").mkdir()
    (root / "wiki" / "p.md").write_text(PAGE)
    (root / ".synthadoc" / "config.toml").write_text("original = 1\n")
    orch = MagicMock()
    orch._root = root
    orch._store = WikiStorage(root / "wiki")
    return root, create_mcp_server(orch)


def _link_folder(target: Path, link: Path) -> None:
    """Make *link* lead to *target*: a symbolic link, or on Windows a junction, which needs
    no special permission and redirects writes the same way."""
    if sys.platform == "win32":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link, target_is_directory=True)
    probe = link / "probe"
    probe.write_text("x")
    assert (target / "probe").exists(), "the link does not redirect, so the test proves nothing"
    probe.unlink()


async def _export(mcp, fmt, output_path):
    return await mcp._tool_manager.call_tool(
        "synthadoc_export", {"format": fmt, "output_path": output_path}, convert_result=False)


@pytest.mark.parametrize("given,written", [
    ("out.json", "exports/out.json"),
    ("exports/out.json", "exports/out.json"),
    ("nested/deeper/out.json", "exports/nested/deeper/out.json"),
])
async def test_relative_paths_land_under_exports(env, given, written):
    root, mcp = env
    result = await _export(mcp, "json", given)
    assert "error" not in result, result
    assert Path(result["output_path"]) == (root / written).resolve()
    assert (root / written).read_text(encoding="utf-8").startswith("{")


async def test_an_absolute_path_inside_exports_is_accepted(env):
    root, mcp = env
    result = await _export(mcp, "okf", str(root / "exports" / "mine"))
    assert result["files_written"] >= 1 and (root / "exports" / "mine" / "index.md").exists()


@pytest.mark.parametrize("fmt", ["json", "llms.txt", "okf"])
@pytest.mark.parametrize("where", [
    "{outside}", "{root}/.synthadoc/config.toml", "{root}/wiki/p.md", "{root}/AGENTS.md",
    "{root}/exports-other/x", "{root}/exports/../wiki/p.md", "../escape", "../../escape",
    "exports/../wiki/p.md", "exports/../../x",
])
async def test_anywhere_else_is_refused_and_nothing_is_written(env, tmp_path, fmt, where):
    root, mcp = env
    other = tmp_path / "elsewhere.txt"
    other.write_text("keep")
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    folders = {p for p in tmp_path.rglob("*") if p.is_dir()}
    result = await _export(mcp, fmt, where.format(root=root, outside=other))
    assert "exports" in result.get("error", ""), result
    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == before
    assert {p for p in tmp_path.rglob("*") if p.is_dir()} == folders


@pytest.mark.parametrize("fmt", ["json", "llms.txt"])
async def test_a_file_format_cannot_name_the_exports_folder_itself(env, fmt):
    root, mcp = env
    assert "exports" in (await _export(mcp, fmt, str(root / "exports"))).get("error", "")


async def test_a_link_out_of_exports_is_not_followed(env, tmp_path):
    root, mcp = env
    target = tmp_path / "linked-away"
    target.mkdir()
    (root / "exports").mkdir()
    _link_folder(target, root / "exports" / "link")
    assert "error" in await _export(mcp, "json", "link/out.json")
    assert list(target.iterdir()) == []


async def test_an_okf_export_does_not_follow_a_link_already_in_its_folder(env, tmp_path):
    root, mcp = env
    target = tmp_path / "linked-away"
    target.mkdir()
    out = root / "exports" / "mine"
    out.mkdir(parents=True)
    _link_folder(target, out / "wiki")                # the format writes under wiki/
    assert "error" in await _export(mcp, "okf", "mine")
    assert list(target.iterdir()) == []


async def test_a_relative_name_that_looks_like_a_sibling_stays_under_exports(env):
    root, mcp = env
    result = await _export(mcp, "json", "exports-other/x.json")
    assert Path(result["output_path"]) == (root / "exports" / "exports-other" / "x.json").resolve()
