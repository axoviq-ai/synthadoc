# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""What a skill's SKILL.md and requirements.txt must declare (found by an Agent Skills scanner):
a skill that uses the network says so in `compatibility`, and its libraries carry a version bound,
so the same install line works for the repo, CI and a user who copies the skill on its own."""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from synthadoc.skills.frontmatter import split_frontmatter

SKILLS = Path(__file__).resolve().parents[2] / "synthadoc" / "skills"
NAMES = sorted(p.parent.name for p in SKILLS.glob("*/SKILL.md"))
# A skill reaches the network when its code imports one of these.
NETWORK_MODULES = ("httpx", "tavily", "youtube_transcript_api", "urllib.request", "requests", "aiohttp")
INSTALL_LINE = re.compile(r"^python -m pip install (?!--no-deps)(.+)$", re.M)


def _manifest(name: str) -> dict:
    text = (SKILLS / name / "SKILL.md").read_text(encoding="utf-8")
    return yaml.safe_load(split_frontmatter(text)[0])


def _uses_network(name: str) -> bool:
    code = "\n".join(p.read_text(encoding="utf-8") for p in (SKILLS / name / "scripts").glob("*.py"))
    return any(re.search(rf"^\s*(import|from) {re.escape(m)}\b", code, re.M) for m in NETWORK_MODULES)


def _requirement_lines(name: str) -> list[str]:
    path = SKILLS / name / "requirements.txt"
    if not path.exists():
        return []
    return [ln.strip() for ln in path.read_text(encoding="utf-8").splitlines()
            if ln.strip() and not ln.strip().startswith("#")]


def test_the_skills_are_found():
    assert {"url", "youtube", "web_search"} <= set(NAMES)


@pytest.mark.parametrize("name", NAMES)
def test_a_network_skill_declares_it_in_compatibility(name):
    declared = _manifest(name).get("compatibility")
    if not _uses_network(name):
        pytest.skip(f"{name} does not use the network")
    assert isinstance(declared, str) and declared.strip(), f"{name}: add a `compatibility` line"
    assert len(declared) <= 500, f"{name}: `compatibility` is limited to 500 characters"
    assert "network" in declared.lower(), f"{name}: `compatibility` must say the skill needs network access"


def test_the_skills_that_use_the_network_are_the_expected_ones():
    assert {n for n in NAMES if _uses_network(n)} == {"url", "youtube", "web_search"}


@pytest.mark.parametrize("name", NAMES)
def test_every_requirement_has_a_version_bound(name):
    for line in _requirement_lines(name):
        assert re.search(r"(>=|==|~=|<=|<|>)", line), f"{name}: `{line}` has no version bound"


def test_youtube_floor_has_the_instance_fetch_call():
    """The skill calls `YouTubeTranscriptApi().fetch(...)`, which first appeared in 1.0.
    0.6.x only has the class method `get_transcript`, so a lower floor lets pip install a
    version on which the skill stops with an AttributeError."""
    pyproject = (SKILLS.parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    sources = {
        "requirements.txt": "\n".join(_requirement_lines("youtube")),
        "pyproject.toml": "\n".join(re.findall(r'"(youtube-transcript-api[^"]*)"', pyproject)),
        "SKILL.md": (SKILLS / "youtube" / "SKILL.md").read_text(encoding="utf-8"),
    }
    for where, text in sources.items():
        floors = re.findall(r"youtube-transcript-api>=([\d.]+)", text)
        assert floors, f"{where}: no floor for youtube-transcript-api"
        assert all(tuple(int(x) for x in f.split(".")) >= (1, 0) for f in floors), \
            f"{where}: floor {floors} is below 1.0, which has no `fetch`"


@pytest.mark.parametrize("name", NAMES)
def test_the_install_line_in_skill_md_matches_requirements_txt(name):
    body = (SKILLS / name / "SKILL.md").read_text(encoding="utf-8")
    m = INSTALL_LINE.search(body)
    required = _requirement_lines(name)
    if not required:
        assert m is None, f"{name}: SKILL.md installs libraries but requirements.txt is empty"
        return
    assert m, f"{name}: SKILL.md has no install line"
    installed = {tok.strip('"') for tok in re.findall(r'"[^"]+"|\S+', m.group(1))}
    assert installed == set(required), f"{name}: install line {sorted(installed)} differs from requirements.txt {sorted(required)}"
