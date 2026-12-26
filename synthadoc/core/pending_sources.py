# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026-2027 Paul Chen / axoviq.com
"""Source text held for a candidate that refreshes a URL.

The live page cites line numbers in the current text, so the new text must not replace it
before the candidate is promoted. It waits in ``.synthadoc/extracted/pending/<slug>/``.
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from synthadoc.utils import confined_path

_CITATIONS = "citations.json"


def _extracted(wiki_root: Path) -> Path:
    return wiki_root / ".synthadoc" / "extracted"


def folder_for(wiki_root: Path, slug: str) -> Path:
    """Where *slug*'s held text waits; PermissionError when that is outside the pending folder."""
    pending = _extracted(wiki_root) / "pending"
    return Path(confined_path(pending / slug, pending))


def hold(wiki_root: Path, slug: str, name: str, text: str, citations: list[dict]) -> None:
    folder = folder_for(wiki_root, slug)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{Path(name).stem}.txt").write_text(text, encoding="utf-8", newline="\n")
    (folder / _CITATIONS).write_text(json.dumps(citations), encoding="utf-8", newline="\n")


def apply(wiki_root: Path, slug: str) -> list[dict] | None:
    """Put *slug*'s held text in place. Returns its claim citations, or None if nothing waited."""
    folder = folder_for(wiki_root, slug)
    if not folder.is_dir():
        return None
    for text in folder.glob("*.txt"):
        os.replace(text, _extracted(wiki_root) / text.name)
    record = folder / _CITATIONS
    citations = json.loads(record.read_text(encoding="utf-8")) if record.exists() else []
    drop(wiki_root, slug)
    return citations


def drop(wiki_root: Path, slug: str) -> None:
    shutil.rmtree(folder_for(wiki_root, slug), ignore_errors=True)
