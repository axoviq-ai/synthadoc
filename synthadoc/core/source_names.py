# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026-2027 Paul Chen / axoviq.com
"""Names of the extracted-text files that citations point to.

A URL's name comes from the end of its path, so two sites can arrive at the same one. The
first keeps it; another gets the name with a short hash of its address.
"""
from __future__ import annotations

import hashlib
from pathlib import Path


def url_digest(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()


def with_url_suffix(name: str, url: str) -> str:
    """``page.html`` becomes ``page-1a2b3c4d.html``; the extension stays where readers expect it."""
    path = Path(name)
    return f"{path.stem}-{url_digest(url)[:8]}{path.suffix}"


def claim_name(extracted_dir: Path, name: str, url: str, *, taken_by_another: bool) -> str:
    """The citation name *url* should use, recording that it owns *name* when it gets it.

    ``taken_by_another`` covers text written before owners were recorded.
    """
    stem = Path(name).stem
    owner = extracted_dir / f"{stem}.owner"
    digest = url_digest(url)
    if not owner.exists():
        if taken_by_another and (extracted_dir / f"{stem}.txt").exists():
            return with_url_suffix(name, url)
        extracted_dir.mkdir(parents=True, exist_ok=True)
        try:
            with owner.open("x", encoding="utf-8") as handle:
                handle.write(digest)
            return name
        except FileExistsError:
            pass                                  # claimed by a job running at the same time
    return name if owner.read_text(encoding="utf-8") == digest else with_url_suffix(name, url)
