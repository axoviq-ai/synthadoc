# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Files that are never a source: Synthadoc's own state and secrets.

Ingesting one would publish it as wiki content that any reader can query.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from synthadoc.security import paths

_STATE_DIR = ".synthadoc"
REFUSAL = "Files under .synthadoc or the secret home cannot be used as a source."


def is_protected_source(path: Path, wiki_root: Optional[Path]) -> bool:
    """True when *path* (links resolved) is inside a ``.synthadoc`` folder or the secret home.

    A file inside the wiki is judged by its place **within** the wiki, so a wiki that itself
    lives under such a folder still ingests its own sources.
    """
    real = Path(os.path.realpath(str(path)))
    if wiki_root is not None:
        root = Path(os.path.realpath(str(wiki_root)))
        if real.is_relative_to(root):
            return any(p.casefold() == _STATE_DIR for p in real.relative_to(root).parts)
    if any(p.casefold() == _STATE_DIR for p in real.parts):
        return True
    try:
        home = paths.synthadoc_home()
    except paths.SecretPathError:
        return False
    return real.is_relative_to(Path(os.path.realpath(str(home))))
