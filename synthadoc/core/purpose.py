# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026-2027 Paul Chen / axoviq.com
"""The text of a new wiki's ``wiki/purpose.md``.

Ingest reads ``purpose.md`` and skips a source it judges outside the wiki's scope. A wiki whose
scope nobody has written yet must not skip anything, so that case gets its own text with a marker
that ingest recognises: while the marker is there, no scope filter is applied. Writing a scope
into the file (and removing the marker line) turns the filter on.
"""
from __future__ import annotations

import re
from typing import Optional

NO_SCOPE_MARKER = "<!-- scope: not set -->"

# A description with fewer words than this gets a hint. A word count cannot tell a clear
# description from a vague one, so it only decides whether to mention it.
SHORT_DESCRIPTION_WORDS = 10

SESSION_TRANSCRIPTS_LINE = ("Also accepted: AI coding session transcripts "
                            "(.jsonl files from Claude Code, Codex, Cursor).")


def no_scope_purpose(domain: Optional[str] = None) -> str:
    """Purpose text for a wiki with no scope yet. The two comment lines are the instructions;
    a person replaces them with their own sentences, which sit above the scaffold marker, so
    scaffold keeps them. *domain* is shown as the title only: it is a label, not a scope."""
    title = f"# Wiki Purpose — {domain}" if domain else "# Wiki Purpose"
    return (
        f"{title}\n\n"
        f"{NO_SCOPE_MARKER}\n"
        "<!-- Every source is accepted until a scope is written. Write one or two sentences here "
        "about what this wiki covers and what it leaves out, then delete these two comment "
        "lines. -->\n\n"
        f"{_scaffold_marker()}\n"
    )


def _scaffold_marker() -> str:
    from synthadoc.agents.scaffold_agent import SCAFFOLD_MARKER   # one definition, shared with scaffold
    return SCAFFOLD_MARKER


def _clean(description: str) -> str:
    """The description on one line, with any marker text taken out, so text someone typed can
    never switch the scope off or split the file where scaffold splits it."""
    for marker in (NO_SCOPE_MARKER, _scaffold_marker()):
        description = description.replace(marker, " ")
    return " ".join(description.split())


def scoped_purpose(domain: Optional[str], description: str) -> str:
    """Purpose text for a described wiki. What the owner wrote sits above the scaffold marker,
    because scaffold keeps what is above it and replaces what is below. *domain* is None when it
    was only derived from the wiki name, which is too thin to state as the scope."""
    covers = f"This wiki covers: {domain}.\n\n" if domain else ""
    return (
        "# Wiki Purpose\n\n"
        f"{covers}{_clean(description)}\n\n"
        f"{_scaffold_marker()}\n\n"
        "Include: topics directly related to the description above.\n"
        f"{SESSION_TRANSCRIPTS_LINE}\n"
        "Exclude: unrelated domains. When in doubt, ingest and review.\n"
    )


def owner_scope_text(purpose_text: str) -> str:
    """What the owner wrote above the scaffold marker, or "" (none, or the no-scope text)."""
    if scope_is_unset(purpose_text):
        return ""
    marker = _scaffold_marker()
    if marker not in purpose_text:
        return ""
    above = purpose_text.split(marker)[0]
    lines = [ln for ln in above.splitlines() if not ln.startswith("#")]
    body = "\n".join(lines).strip()
    if above.lstrip().startswith("---"):          # front matter, as scaffold's own file has
        body = re.sub(r"\A\s*---.*?---", "", above, count=1, flags=re.S)
        body = "\n".join(ln for ln in body.splitlines() if not ln.startswith("#")).strip()
    return body


def scope_is_unset(purpose_text: str) -> bool:
    """True for the text a wiki gets before anyone has written a scope: the marker on a line of
    its own. The same words inside a sentence do not count."""
    return any(ln.strip() == NO_SCOPE_MARKER for ln in purpose_text.splitlines())
