# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""skills-lock.json records a content hash for each skill, in the format of the `skills` CLI
(`npx skills`), which users run to install the skills. A skill that changes without a new hash
shows up as "modified" for every user who installed it. Update the hash with the skill change;
the `commit` field is set once the change is on main."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LOCK = json.loads((ROOT / "skills-lock.json").read_text(encoding="utf-8"))["skills"]
EXCLUDED_DIRS = {".git", "__pycache__", "__pypackages__"}
EXCLUDED_FILES = {"metadata.json"}


def skill_folder_hash(folder: Path) -> str:
    """The `skills` CLI's folder hash: files sorted by path, each hashed as
    path NUL length NUL content, with CRLF read as LF in text files."""
    entries = []

    def walk(directory: Path, prefix: str) -> None:
        for item in directory.iterdir():
            if item.is_dir():
                if item.name not in EXCLUDED_DIRS:
                    walk(item, f"{prefix}{item.name}/")
            elif item.is_file() and item.name not in EXCLUDED_FILES:
                content = item.read_bytes()
                if b"\0" not in content:
                    content = content.replace(b"\r\n", b"\n")
                entries.append(((prefix + item.name).encode(), content))

    walk(folder, "")
    digest = hashlib.sha256()
    for path, content in sorted(entries):
        digest.update(path + b"\0" + str(len(content)).encode() + b"\0" + content)
    return digest.hexdigest()


def test_every_skill_folder_is_in_the_lock_file():
    folders = {p.parent.name for p in (ROOT / "synthadoc" / "skills").glob("*/SKILL.md")}
    assert folders == set(LOCK)


@pytest.mark.parametrize("name", sorted(LOCK))
def test_the_lock_hash_matches_the_skill_folder(name):
    entry = LOCK[name]
    assert entry["skillPath"] == f"synthadoc/skills/{name}/SKILL.md"
    actual = skill_folder_hash(ROOT / "synthadoc" / "skills" / name)
    assert actual == entry["computedHash"], (
        f"{name} changed but skills-lock.json still has the old hash; set computedHash to {actual}")
