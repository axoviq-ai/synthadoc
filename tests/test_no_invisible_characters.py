# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""No tracked text file holds a zero-width or bidirectional-control character.

Such characters hide text from a reader and are what third-party skill audits flag as prompt
injection or obfuscation. Tests that need one write it as an escape (``"\\u202e"``), never literally.
Emoji variation selectors (U+FE0E, U+FE0F) are allowed: they only choose how an emoji is drawn.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INVISIBLE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")
SUFFIXES = {".md", ".py", ".ts", ".js", ".json", ".toml", ".yml", ".yaml", ".html", ".css", ".txt"}


def _tracked() -> list[Path]:
    out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return [ROOT / f for f in out.splitlines() if Path(f).suffix in SUFFIXES]


def test_no_tracked_text_file_has_an_invisible_character():
    found = []
    for path in _tracked():
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, FileNotFoundError):
            continue
        for number, line in enumerate(text.split("\n"), 1):
            for match in INVISIBLE.finditer(line):
                found.append(f"{path.relative_to(ROOT)}:{number}: U+{ord(match.group()):04X}")
    assert not found, "write it as an escape, or remove it:\n" + "\n".join(found)
