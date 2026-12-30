# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""Every place that states the release version agrees with ``VERSION`` (what ``bump_version.py`` sets)."""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION = (ROOT / "VERSION").read_text(encoding="utf-8").strip()


def _text(*parts: str) -> str:
    return (ROOT.joinpath(*parts)).read_text(encoding="utf-8")


def test_json_files_carry_the_version():
    for path in ("obsidian-plugin/manifest.json", "obsidian-plugin/package.json",
                 "synthadoc/data/obsidian-plugin/manifest.json"):
        assert json.loads(_text(path))["version"] == VERSION, path
    lock = json.loads(_text("obsidian-plugin/package-lock.json"))
    assert lock["version"] == VERSION
    assert lock["packages"][""]["version"] == VERSION


def test_sdk_has_the_release_version():
    assert re.search(rf'^__version__ = "{re.escape(VERSION)}"$',
                     _text("sdk/python/src/synthadoc_sdk/__init__.py"), re.M)


def test_documents_state_the_version():
    assert f"**Document version: v{VERSION}**" in _text("README.md")
    assert f"Community%20Edition-v{VERSION}-brightgreen" in _text("README.md")
    assert f"**Version: v{VERSION} (Community Edition)**" in _text("docs/user-quick-start-guide.md")
    design = _text("docs/design.md")
    assert f"**Version:** {VERSION}\n" in design
    assert f"**Version:** {VERSION} (tracks the main project version)" in design


def test_docker_guide_pins_the_release_tag():
    tags = set(re.findall(r"chenp/synthadoc:(\d+\.\d+\.\d+)", _text("docs", "docker-deploy.md")))
    assert tags == {VERSION}, tags
