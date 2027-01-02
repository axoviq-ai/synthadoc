# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026-2027 Paul Chen / axoviq.com
"""The text of a new wiki's ``wiki/purpose.md``.

Ingest reads ``purpose.md`` and skips a source it judges outside the wiki's scope. A wiki whose
scope nobody has written yet must not skip anything, so that case gets its own text with a marker
that ingest recognises: while the marker is there, no scope filter is applied. Writing a scope
into the file (and removing the marker line) turns the filter on.
"""
from __future__ import annotations

from typing import Optional

NO_SCOPE_MARKER = "<!-- scope: not set -->"

# A description with fewer words than this gets a hint. A word count cannot tell a clear
# description from a vague one, so it only decides whether to mention it.
SHORT_DESCRIPTION_WORDS = 10

SESSION_TRANSCRIPTS_LINE = ("Also accepted: AI coding session transcripts "
                            "(.jsonl files from Claude Code, Codex, Cursor).")


def no_scope_purpose() -> str:
    return (
        "# Wiki Purpose\n\n"
        f"{NO_SCOPE_MARKER}\n\n"
        "No scope has been set yet, so every source is accepted.\n\n"
        "To set one, write one or two sentences here about what this wiki is for and what it "
        "leaves out, and delete the marker line above. From then on, sources outside that scope "
        "are skipped.\n"
    )


def scoped_purpose(domain: str, description: str) -> str:
    return (
        "# Wiki Purpose\n\n"
        f"This wiki covers: {domain}.\n\n"
        f"{description}\n\n"
        "Include: topics directly related to the description above.\n"
        f"{SESSION_TRANSCRIPTS_LINE}\n"
        "Exclude: unrelated domains. When in doubt, ingest and review.\n"
    )


def scope_is_unset(purpose_text: str) -> bool:
    """True for the text a wiki gets before anyone has written a scope."""
    return NO_SCOPE_MARKER in purpose_text
