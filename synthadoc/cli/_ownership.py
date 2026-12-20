# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Say why a folder cannot be written, in terms a person can act on.

The usual cause on Linux is a folder that belongs to another user than the one running
``synthadoc``: a bind mount into a container (which runs as uid 1000), or a folder Docker
created as root. The bare ``PermissionError`` names neither user.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

CONTAINER_UID = 1000          # the user the Docker image runs as


def _in_container() -> bool:
    return Path("/.dockerenv").exists() or Path("/run/.containerenv").exists()


def nearest_existing(path: Path) -> Path:
    """The folder itself, or its closest ancestor that exists."""
    probe = Path(path)
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return probe


def cannot_write(path: Path) -> Optional[bool]:
    """``True`` when the process cannot create files under *path* (or its closest existing
    ancestor), ``False`` when it can. Always ``False`` where permissions are not user ids
    (Windows), so this never blocks a platform it cannot judge."""
    if not hasattr(os, "geteuid"):
        return False
    probe = nearest_existing(path)
    return not os.access(probe, os.W_OK | os.X_OK)


def not_writable_hint(path: Path) -> str:
    """What to do about a folder this process cannot write."""
    probe = nearest_existing(path)
    if not hasattr(os, "geteuid"):
        return "Check the folder's permissions."
    me = os.geteuid()
    try:
        owner = probe.stat().st_uid
    except OSError:
        owner = None
    who = (f"{probe} belongs to uid {owner}, but synthadoc is running as uid {me}."
           if owner is not None and owner != me
           else f"synthadoc is running as uid {me}, which cannot write to {probe}.")
    if _in_container() and owner == 0 and me != 0:
        # Docker makes a host folder that does not exist as root, so --user cannot help here.
        return (f"{who}\n"
                "Rootless Docker: your own folder looks root-owned inside the container. Do not chown it;\n"
                "run the container as root inside (your own user outside): --user 0:0\n"
                "Otherwise Docker creates a missing host folder as root. Create the folder yourself first\n"
                f"(mkdir) or give it to the user the container runs as: sudo chown -R {me} <the folder on the host>\n"
                "See the permissions section of docs/docker-deploy.md.")
    if _in_container():
        return (f"{who}\n"
                "A container on a Linux host can only write to a folder its user owns. Either run\n"
                "the container as the folder's owner:   docker run --user $(id -u):$(id -g) ...\n"
                f"or give the folder to the image's user (uid {CONTAINER_UID}):"
                f"   sudo chown -R {CONTAINER_UID}:{CONTAINER_UID} <the folder on the host>\n"
                "Docker Desktop on Windows and macOS does not have this problem. Under rootless\n"
                "Docker or Podman, see the permissions section of docs/docker-deploy.md.")
    return (f"{who}\n"
            f"Run synthadoc as the folder's owner, or change the owner: sudo chown -R {me} {probe}")
