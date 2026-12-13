# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""What a wiki keeps outside its own folder, removed when it is uninstalled.

Every step here is best effort: a failure is reported and the uninstall goes on.
"""
from __future__ import annotations

import shutil
from pathlib import Path

import typer

from synthadoc.auth import peers
from synthadoc.cli import _wiki
from synthadoc.security import paths


def _warn(what: str, exc: Exception) -> None:
    detail = getattr(exc, "detail", "") or str(exc)
    typer.echo(f"Warning: could not {what}: {detail}", err=True)


def _unlink_peers(name: str, root: Path, registry: dict) -> None:
    """Revoke and delete the cross-wiki keys in both directions."""
    wiki_id = paths.read_wiki_id(root)
    if wiki_id is None:
        return
    for other, entry in registry.items():
        path = entry.get("path") if isinstance(entry, dict) else None
        if other == name or not path or not peers.is_same_machine(entry):
            continue
        other_root = Path(path)
        other_id = paths.read_wiki_id(other_root)
        if other_id is None or other_id == wiki_id:
            continue
        try:
            peers.unlink(root, other_root)                  # this wiki's key on the other
            held = paths.synthadoc_home() / "peers" / other_id / wiki_id
            if held.is_file():                              # the other wiki's key on this one
                peers.unlink(other_root, root)
            held.with_name(held.name + ".lock").unlink(missing_ok=True)
        except Exception as exc:                            # noqa: BLE001
            _warn(f"remove the cross-wiki link with {other}", exc)


def forget_name(name: str) -> None:
    """Drop the wiki from the saved default and from the cross-wiki routing file."""
    if _wiki._read_default_wiki() == name:
        _wiki._write_default_wiki(None)
    routing = _wiki.CROSS_WIKI_ROUTING_PATH
    if not routing.is_file():
        return
    lines = routing.read_text(encoding="utf-8").splitlines(keepends=True)
    changed = False
    for i, line in enumerate(lines):
        label, colon, value = line.rstrip("\r\n").partition(":")
        if not colon or label.strip().lower() != "wikis":
            continue
        names = [w.strip() for w in value.split(",") if w.strip()]
        if name in names:
            ending = line[len(line.rstrip("\r\n")):]
            lines[i] = f"{label}: {', '.join(w for w in names if w != name)}{ending}"
            changed = True
    if changed:
        routing.write_text("".join(lines), encoding="utf-8")


def delete_wiki(name: str, root: Path, registry: dict) -> None:
    """Delete the wiki folder at *root* and everything kept for it elsewhere.

    The registry entry is the caller's to remove, after this returns.
    """
    own: list[Path] = []
    elsewhere: list[Path] = []
    earlier: list[Path] = []
    try:
        _, elsewhere, _ = paths.secret_dirs_of(root)
        if not elsewhere:           # a copy must not revoke the original's cross-wiki keys
            _unlink_peers(name, root, registry)
        own, elsewhere, earlier = paths.secret_dirs_of(root)     # while the folder exists
    except Exception as exc:                                # noqa: BLE001
        _warn("read the wiki's keys and sign-in data", exc)

    shutil.rmtree(root)

    for directory in own:
        try:
            shutil.rmtree(directory)
        except OSError as exc:
            _warn(f"delete {directory}", exc)
    try:
        forget_name(name)
    except Exception as exc:                                # noqa: BLE001
        _warn("update the default wiki or cross-wiki routing", exc)

    if elsewhere:
        typer.echo("Kept, because they belong to another folder with the same wiki id:")
    for directory in elsewhere:
        typer.echo(f"  {directory}")
    if earlier:
        typer.echo("Also left in place: data of an earlier or moved wiki that was at this "
                   "path. Delete it yourself if you no longer need it:")
    for directory in earlier:
        typer.echo(f"  {directory}")
