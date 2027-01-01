# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
from __future__ import annotations

import hashlib
import json
import platform
import os
import re
import socket
import sqlite3
import stat
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional


def _iter_wiki_files(
    wiki_root: Path,
    include_sources: bool,
    include_exports: bool,
    include_cache: bool,
):
    """Yield (abs_path, archive_name) for each file to include in the backup."""
    wiki_dir = wiki_root / "wiki"
    if wiki_dir.is_dir():
        for f in sorted(wiki_dir.rglob("*.md")):
            yield f, str(f.relative_to(wiki_root)).replace("\\", "/")

    for p in sorted(wiki_root.glob("*.md")):
        yield p, p.name
    for p in sorted(wiki_root.glob("*.txt")):
        yield p, p.name

    # hooks/ — user-customisable scripts; lost silently if not backed up
    hooks_dir = wiki_root / "hooks"
    if hooks_dir.is_dir():
        for f in sorted(hooks_dir.rglob("*")):
            if f.is_file():
                yield f, str(f.relative_to(wiki_root)).replace("\\", "/")

    sd = wiki_root / ".synthadoc"
    for name in ("config.toml", "audit.db"):
        p = sd / name
        if p.exists():
            yield p, f".synthadoc/{name}"

    # extracted/ — text sidecars + PDF pagemaps written by ingest agent.
    # Required by the Source Viewer and Provenance citation modal — without
    # these files the plugin shows "Could not read source file for <name>".
    extracted_dir = sd / "extracted"
    if extracted_dir.is_dir():
        for f in sorted(extracted_dir.rglob("*")):
            if f.is_file():
                yield f, str(f.relative_to(wiki_root)).replace("\\", "/")

    if include_cache:
        p = sd / "cache.db"
        if p.exists():
            yield p, ".synthadoc/cache.db"

    if include_exports:
        exports_dir = wiki_root / "exports"
        if exports_dir.is_dir():
            for f in sorted(exports_dir.rglob("*")):
                if f.is_file():
                    yield f, str(f.relative_to(wiki_root)).replace("\\", "/")

    if include_sources:
        sources_dir = wiki_root / "raw_sources"
        if sources_dir.is_dir():
            for f in sorted(sources_dir.rglob("*")):
                if f.is_file():
                    yield f, str(f.relative_to(wiki_root)).replace("\\", "/")


def _count_pages(wiki_root: Path) -> int:
    from synthadoc.agents.lint_agent import LINT_SKIP_SLUGS
    wiki_dir = wiki_root / "wiki"
    if not wiki_dir.is_dir():
        return 0
    return sum(1 for p in wiki_dir.glob("*.md") if p.stem not in LINT_SKIP_SLUGS)


def _write_db_to_zip(src: Path, zf: zipfile.ZipFile, arc_name: str) -> None:
    """Copy a SQLite database into the zip using the Online Backup API.

    Direct zf.write() is unsafe under WAL mode: committed pages may still be
    in the -wal sidecar and absent from the .db file.  Backing up to an
    in-memory database via sqlite3.Connection.backup() produces a single
    consistent snapshot, and serialize() converts it to bytes without any
    temp files — avoiding Windows file-locking issues entirely.
    """
    try:
        src_conn = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
        mem_conn = sqlite3.connect(":memory:")
        try:
            src_conn.backup(mem_conn)
            data = mem_conn.serialize()
        finally:
            mem_conn.close()
            src_conn.close()
        zf.writestr(arc_name, data)
    except sqlite3.DatabaseError:
        # File is not a valid SQLite database — copy raw bytes as-is.
        zf.write(src, arc_name)


def _compute_content_checksum(zip_path: Path) -> str:
    """SHA-256 of all non-manifest members in sorted name order."""
    with zipfile.ZipFile(zip_path, "r") as zf:
        h = hashlib.sha256()
        for name in sorted(zf.namelist()):
            if name == "manifest.json":
                continue
            h.update(zf.read(name))
    return h.hexdigest()


def short_wiki_name(wiki_name: str) -> str:
    """The last part of a wiki's name. A wiki can be addressed by a path (a container mounts it at
    "/wiki"); only the last part belongs in a file name or a restore target, because a path
    makes a folder of its prefix, and an absolute one replaces the folder it is joined to."""
    return re.split(r"[\\/]", wiki_name.rstrip("\\/"))[-1] or "wiki"


def mkdir_private(path: Path) -> None:
    """Create *path* and any missing parents for their owner only. ``Path.mkdir(mode=...,
    parents=True)`` applies the mode to the last folder alone; the parents follow the umask."""
    missing = []
    for folder in (path, *path.parents):
        if folder.exists():
            break
        missing.append(folder)
    for folder in reversed(missing):
        folder.mkdir(mode=0o700, exist_ok=True)


def create_backup(
    wiki_root: Path,
    output_dir: Path,
    wiki_name: str,
    synthadoc_version: str,
    db_schema_version: int,
    cache_version: str,
    include_sources: bool = False,
    include_exports: bool = True,
    include_cache: bool = True,
) -> Path:
    """Create a ZIP_DEFLATED backup archive and return its path."""
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    short_name = short_wiki_name(wiki_name)
    zip_name = f"synthadoc-backup-{short_name}-{ts}.zip"
    zip_path = Path(output_dir) / zip_name
    # The archive holds the whole wiki, audit.db included: only its owner may read or replace
    # it, whatever the process umask is (``docker exec`` can run with 0000).
    mkdir_private(zip_path.parent)
    os.close(os.open(zip_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600))

    manifest: dict = {
        "synthadoc_version": synthadoc_version,
        "db_schema_version": db_schema_version,
        "cache_version": cache_version,
        "wiki_name": short_name,
        "backed_up_at": datetime.now(timezone.utc).isoformat(),
        "source_os": platform.system().lower(),
        "source_hostname": socket.gethostname(),
        "page_count": _count_pages(wiki_root),
        "includes_sources": include_sources,
        "includes_exports": include_exports,
        "includes_cache": include_cache,
        "obsidian_plugin": (wiki_root / ".obsidian" / "plugins" / "synthadoc" / "main.js").exists(),
        "checksum_sha256": "",
    }

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for abs_path, arc_name in _iter_wiki_files(
            wiki_root, include_sources, include_exports, include_cache
        ):
            if abs_path.suffix == ".db":
                _write_db_to_zip(abs_path, zf, arc_name)
            else:
                zf.write(abs_path, arc_name)

    manifest["checksum_sha256"] = _compute_content_checksum(zip_path)
    with zipfile.ZipFile(zip_path, "a", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, indent=2))

    return zip_path


def read_manifest(zip_path: Path) -> dict:
    """Read manifest.json from a backup zip (last entry wins on duplicate names)."""
    with zipfile.ZipFile(zip_path, "r") as zf:
        if "manifest.json" not in zf.namelist():
            raise ValueError("No manifest.json found in archive.")
        with zf.open("manifest.json") as f:
            return json.loads(f.read().decode("utf-8"))


def validate_manifest(manifest: dict, current_db_schema_version: int) -> None:
    """Raise ValueError if the backup requires a newer Synthadoc installation."""
    backup_ver = manifest.get("db_schema_version", 0)
    if backup_ver > current_db_schema_version:
        raise ValueError(
            f"This backup requires db_schema_version={backup_ver}, "
            f"but this installation has {current_db_schema_version}. "
            f"Upgrade Synthadoc first, then retry the restore."
        )


def verify_checksum(zip_path: Path, expected: str) -> bool:
    """Return True if content checksum matches, or if expected is empty."""
    if not expected:
        return True
    return _compute_content_checksum(zip_path) == expected


def mkdir_restored(path: Path) -> None:
    """Create *path* and any missing parents as 755. A plain mkdir follows the umask, and a
    process run with umask 0000 (``docker exec``) would make every restored folder 777."""
    missing = []
    for folder in (path, *path.parents):
        if folder.exists():
            break
        missing.append(folder)
    for folder in reversed(missing):
        folder.mkdir(mode=0o755, exist_ok=True)


def extract_backup(zip_path: Path, target_dir: Path, wiki_name: str,
                   on_warning: Optional[Callable[[str], None]] = None) -> Path:
    """Extract backup to target_dir/<wiki_name>/ and return the wiki root path.

    A mode that cannot be applied to a file (it belongs to another account) is reported to
    *on_warning* and the restore goes on."""
    wiki_root = Path(target_dir) / wiki_name
    mkdir_restored(wiki_root)

    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.namelist():
            if member == "manifest.json":
                continue
            dest = wiki_root / member
            dest = dest.resolve()
            if not dest.is_relative_to(wiki_root.resolve()):  # pragma: no cover
                continue  # skip any member that would escape the target directory
            mkdir_restored(dest.parent)
            _clear_read_only(dest)
            dest.write_bytes(zf.read(member))
            _narrow_to_backed_up_mode(dest, zf.getinfo(member), on_warning)

    return wiki_root


def _clear_read_only(dest: Path) -> None:
    """Make an existing file writable before it is replaced. A file left at 400 (by an earlier
    restore, or by its owner) would stop the restore half way. When its mode cannot be changed (it
    belongs to another account) the file is removed instead; the folder is what decides that."""
    if not dest.exists() or os.access(dest, os.W_OK):
        return
    try:
        os.chmod(dest, stat.S_IMODE(dest.stat().st_mode) | stat.S_IWUSR)
    except OSError:
        try:
            dest.unlink()
        except OSError:
            pass                  # the write that follows reports what is wrong


def _has_posix_modes() -> bool:
    """Windows has no owner, group and other access bits to restore."""
    return sys.platform != "win32"


def narrowed_mode(current: int, info: zipfile.ZipInfo) -> Optional[int]:
    """The mode a restored file should have, or None to leave it as it is.

    It takes away the access the backed-up file did not have, so an owner-only file (config.toml at
    mode 600) does not come back readable by other accounts. A file is never given more than
    *current* (what a new file gets from the umask, or what the file already had) apart from the
    owner's read and write bits, which it always has: a read-only file would make the next restore
    over it fail. The setuid, setgid and sticky bits are never restored. A zip that holds no mode
    (made on Windows) gives None."""
    if info.create_system != 3:
        return None
    stored = (info.external_attr >> 16) & 0o777
    if not stored:
        return None
    return ((current & 0o777) & stored) | 0o600


def _narrow_to_backed_up_mode(dest: Path, info: zipfile.ZipInfo,
                              on_warning: Optional[Callable[[str], None]] = None) -> None:
    if not _has_posix_modes():
        return
    current = stat.S_IMODE(dest.stat().st_mode)
    mode = narrowed_mode(current, info)
    if mode is None or mode == current:
        return
    try:
        os.chmod(dest, mode)
    except OSError as exc:      # a file of another account: writable through its group, not ours
        if on_warning is not None:
            on_warning(f"Could not set the mode of {dest.name} to {mode:o}: "
                       f"{exc.strerror or exc}.")


def rewrite_config(config_path: Path, new_port: int, new_domain: Optional[str] = None) -> None:
    """Update port (and optionally domain name) in config.toml using regex replacement.

    Uses targeted line-level regex so complex structures like [[schedule.jobs]] are
    preserved exactly — no full TOML re-serialization.
    """
    text = config_path.read_text(encoding="utf-8")
    text = re.sub(r"^(port\s*=\s*)\d+", rf"\g<1>{new_port}", text, flags=re.MULTILINE)
    if new_domain is not None:
        text = re.sub(
            r'^(domain\s*=\s*)"[^"]*"',
            lambda m: f'{m.group(1)}"{new_domain}"',
            text,
            flags=re.MULTILINE,
        )
        # The sidebar label defaults to the wiki name, so keep it in step on rename.
        text = re.sub(
            r'^(display_name\s*=\s*)"[^"]*"',
            lambda m: f'{m.group(1)}"{new_domain}"',
            text,
            flags=re.MULTILINE,
        )
    config_path.write_text(text, encoding="utf-8", newline="\n")
