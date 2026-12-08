# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""Split a Markdown file into its YAML frontmatter and its body.

This module imports only the standard library, so it can live under ``skills/`` (which must
not depend on the rest of Synthadoc) and still be the one definition every reader uses:
``synthadoc.utils`` re-exports it, and ``skills/registry.py`` imports it directly.
"""
from __future__ import annotations

import re

# The fence is a line that is exactly "---" (trailing blanks allowed), at the very start of the
# text for the opening one. A "---" inside a value (a URL such as ".../coso---internal-control")
# is not a fence. "fm" and "body" are the text before and after the closing fence, so
# ``text[3:]`` splits the same way the old ``text.split("---", 2)`` did for ordinary files.
_FRONTMATTER_RE = re.compile(
    r"\A---(?P<fm>[ \t]*\r?\n(?:.*?\r?\n)?)---[ \t]*(?=\r?\n|\Z)", re.DOTALL)


def split_frontmatter(text: str) -> tuple[str, str] | None:
    """``(yaml_text, body)`` for a page that starts with a ``---`` block, else ``None``.

    The block ends at the first line that is exactly ``---``. Never split on the first
    ``---`` anywhere in the text: a URL, title or tag may contain three dashes, and cutting
    the block there loses the status, title and sources and, once the page is written back,
    keeps the loss.
    """
    m = _FRONTMATTER_RE.match(text)
    if m is None:
        return None
    return m.group("fm"), text[m.end():]
