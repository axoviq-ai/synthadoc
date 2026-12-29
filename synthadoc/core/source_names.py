# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026-2027 Paul Chen / axoviq.com
"""Names of the extracted-text files that citations point to.

A URL's name comes from the end of its path, so two sites can arrive at the same one. The
first keeps it; another gets the name with a short hash of its address.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

# A saved name is cut to this length (before any suffix), to stay within filesystem limits.
URL_NAME_MAX = 80


def url_sidecar_name(url: str) -> str:
    """The name a URL's extracted text is saved and cited under.

    Built from the last two non-empty path segments, so that URLs sharing the same terminal
    segment (/profile/dennis-ritchie and /biography/dennis-ritchie) stay apart.
    """
    bare = url.split("?")[0].rstrip("/")
    parts = [seg for seg in bare.split("/") if seg]
    # parts[0] = "https:", parts[1] = domain: skip both
    segments = parts[2:] if len(parts) > 2 else parts[1:] if len(parts) > 1 else parts
    if len(segments) >= 2:
        name = f"{segments[-2]}-{segments[-1]}"
    elif segments:
        name = segments[-1]
    else:
        name = "url-source"
    return re.sub(r"[^A-Za-z0-9.\-]", "-", name).strip("-")[:URL_NAME_MAX] or "url-source"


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
