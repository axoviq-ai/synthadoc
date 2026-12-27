# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
from __future__ import annotations

import json
import logging
import re
from pathlib import Path

from synthadoc.core.routing import RoutingIndex
from synthadoc.providers.base import Message

logger = logging.getLogger(__name__)


def _named_branch(reply: str, branches: dict[str, list[str]]) -> str | None:
    """The branch a model's reply names, or None when it names none or several.

    Models often add markdown or an explanation around the name. The first line
    decides if it is, or starts with, a branch name; otherwise the reply must
    mention exactly one branch.
    """
    lines = [line.strip() for line in reply.splitlines() if line.strip()]
    if not lines:
        return None
    if lines[0] in branches:
        return lines[0]
    first = re.sub(r"[*`]", "", lines[0]).lstrip("#> ").strip(" \"'")
    # Longest first, so "Computing Theory" is not read as "Computing".
    for name in sorted(branches, key=len, reverse=True):
        if re.match(re.escape(name) + r"\s*($|[:.(\-\u2013\u2014])", first, re.IGNORECASE):
            return name
    mentioned = [name for name in branches
                 if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", reply, re.IGNORECASE)]
    return mentioned[0] if len(mentioned) == 1 else None


async def pick_routing_branches(
    provider,
    branches: dict[str, list[str]],
    context: str,
    *,
    multi: bool,
) -> list[str]:
    """Ask the LLM to select branch names from a ROUTING.md index.

    Args:
        provider:  LLM provider instance.
        branches:  Branch mapping from RoutingIndex.branches.
        context:   Free-text description of what needs to be placed/searched
                   (e.g. page title+tags for ingest, question text for query).
        multi:     False → pick exactly one branch (ingest placement).
                   True  → pick 1-2 branches (query scoping); returns [] when
                   no branch is clearly relevant so caller can fall back to
                   full-corpus search.
    """
    if not branches:
        return []

    branch_list = "\n".join(
        f"- {b}: " + ", ".join(f"[[{s}]]" for s in slugs)
        for b, slugs in branches.items()
    )
    if multi:
        prompt = (
            f"Wiki topic branches:\n{branch_list}\n\n"
            f"{context}\n\n"
            "Return a JSON array of the 1-2 most relevant branch names. "
            "Return [] if no branch is clearly relevant."
        )
    else:
        prompt = (
            f"Wiki topic branches:\n{branch_list}\n\n"
            f"{context}\n\n"
            "Return the single most appropriate branch name for this page. "
            "Return exactly one branch name from the list above."
        )

    try:
        resp = await provider.complete(
            messages=[Message(role="user", content=prompt)],
            temperature=0.0,
        )
    except Exception as exc:
        logger.warning("routing: model call failed: %s", exc)
        return []

    if multi:
        m = re.search(r"\[.*?\]", resp.text, re.DOTALL)
        if not m:
            return []
        try:
            result = json.loads(m.group())
            return [b for b in result if b in branches]
        except Exception:
            return []
    else:
        name = _named_branch(resp.text, branches)
        if name is None:
            name = next(iter(branches))
            logger.warning("routing: no branch recognised in the model's reply %r; using %r",
                           resp.text[:100], name)
        return [name]


def needs_branch(routing_path: Path, slug: str) -> bool:
    """True if ROUTING.md has branches and none of them lists *slug*."""
    branches = RoutingIndex.parse(routing_path).branches
    return bool(branches) and not any(slug in slugs for slugs in branches.values())


async def assign_branch(provider, routing_path: Path, slug: str, title: str,
                        tags: list[str]) -> bool:
    """List a new page under the ROUTING.md branch the LLM picks. True if it was added.

    The first branch is used when the model fails or answers with an unknown name.
    """
    if not needs_branch(routing_path, slug):
        return False
    branches = RoutingIndex.parse(routing_path).branches
    context = f"New page slug: {slug}\nTitle: {title}\nTags: {', '.join(tags)}"
    picked = await pick_routing_branches(provider, branches, context, multi=False)
    # Read again: the file may have changed while the model was answering.
    if not needs_branch(routing_path, slug):
        return False
    index = RoutingIndex.parse(routing_path)
    branch = picked[0] if picked and picked[0] in index.branches else next(iter(index.branches))
    index.add_slug(slug, branch)
    index.save(routing_path)
    return True
