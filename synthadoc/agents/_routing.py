# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
from __future__ import annotations

import json
import re
from pathlib import Path

from synthadoc.core.routing import RoutingIndex
from synthadoc.providers.base import Message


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
    except Exception:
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
        candidate = resp.text.strip().strip('"').strip()
        return [candidate] if candidate in branches else [next(iter(branches))]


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
