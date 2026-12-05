# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
"""The payload builders ``POST /jobs/ingest`` and ``POST /jobs/lint`` use, shared with the
scheduler's in-process dispatch (step 7 design doc, 4.5/7b-1) so both build the exact same
payload from the exact same logic — not two copies that can drift, and not a smaller payload
than the route sends (``orchestrator.ingest()``/``.lint()`` are chat/MCP conveniences with
fewer fields; they are not used here, by either caller).
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Optional

SUPPORTED_EXTENSIONS = {".md", ".txt", ".pdf", ".docx", ".pptx", ".xlsx", ".csv",
                        ".png", ".jpg", ".jpeg", ".webp", ".gif", ".tiff"}

_WIN_PATH_RE = re.compile(r'^[A-Za-z][:\\]')


class BatchDirectoryOutsideWiki(Exception):
    """A --batch directory (or a symlink inside it) resolves outside the wiki root."""


class BatchDirectoryNotFound(Exception):
    """A --batch directory does not exist — distinct from resolving outside the wiki."""


def build_ingest_payload(source: str, wiki_root: Path, *, force: bool = False,
                         max_results: Optional[int] = None,
                         max_source_chars: Optional[int] = None) -> dict:
    """The exact normalisation and vault-relative resolution ``POST /jobs/ingest`` does,
    extracted so the route and the scheduler build one payload from one implementation. A
    scheduled source (e.g. "raw_sources/a.pdf") has no subprocess cwd to resolve against —
    unlike the subprocess path, which gets this for free from ``_run_scheduled_job``'s own
    ``cwd=str(wiki_root)``."""
    from synthadoc.agents.skill_agent import SkillAgent, _normalize_url
    normalised = _normalize_url(source)
    if normalised.lower().startswith(("http://", "https://")):
        source = normalised
    if SkillAgent().needs_path_resolution(source):
        p = Path(source)
        if not p.is_absolute():
            if _WIN_PATH_RE.match(source):
                # A Windows absolute path received where the server runs on another OS
                # (e.g. inside Docker): Path("C:\\...").is_absolute() is False there, so
                # detect explicitly, strip the drive letter, and suffix-match wiki_root.
                norm = source.replace('\\', '/')
                parts = [s for s in norm.split('/') if s and not s.endswith(':')]
                resolved = None
                for i in range(len(parts)):
                    candidate = wiki_root.joinpath(*parts[i:])
                    if candidate.exists():
                        resolved = candidate
                        break
                source = str(resolved.resolve()) if resolved else source
            else:
                source = str((wiki_root / source).resolve())
    payload: dict = {"source": source, "force": force}
    if max_results is not None:
        payload["max_results"] = max_results
    if max_source_chars is not None:
        payload["max_source_chars"] = max_source_chars
    return payload


def _real_path_inside(path: Path, real_root: str) -> Optional[str]:
    """path's realpath, if it is real_root itself or genuinely inside it — else None."""
    real_p = os.path.realpath(str(path))
    if real_p == real_root or real_p.startswith(real_root + os.sep):
        return real_p
    return None


def scan_batch_directory(directory: Path) -> list[str]:
    """Every supported, non-``template-*`` file under *directory*, recursively — the
    shared core of ``cli/ingest.py``'s ``--batch`` handling and
    :func:`expand_batch_sources`, so the two cannot drift (Peter's review). Takes an
    already-resolved directory and applies no containment restriction of its own: the
    CLI's own ``--batch`` has none today (a user may batch-ingest anywhere they can read
    locally) — :func:`expand_batch_sources` enforces wiki containment itself, around this
    call, for the scheduler's different trust model."""
    return [
        str(f) for f in directory.rglob("*")
        if f.is_file() and f.suffix in SUPPORTED_EXTENSIONS and not f.name.startswith("template-")
    ]


def expand_batch_sources(wiki_root: Path, directory: str) -> list[str]:
    """:func:`scan_batch_directory`, resolved against *wiki_root* — a scheduled entry has
    no subprocess cwd to lean on, unlike the subprocess path, which gets this for free
    from ``_run_scheduled_job``'s own ``cwd=str(wiki_root)``.

    Containment is checked with ``os.path.realpath`` + a string-prefix check (the same idiom
    ``http_server.py``'s own ``/ingest`` route uses) on the directory *and* on each
    discovered file individually: a directory that is genuinely inside the wiki could still
    contain a symlinked file pointing outside it. A file that fails the check is skipped,
    not followed; a directory that fails it, or that does not exist, raises — there is
    nothing safe to scan, and a nonexistent directory must not read as "0 files found,
    success" (Peter's review).
    """
    real_root = os.path.realpath(str(wiki_root))
    target = wiki_root / directory
    real_dir = _real_path_inside(target, real_root)
    if real_dir is None:
        raise BatchDirectoryOutsideWiki(directory)
    if not Path(real_dir).is_dir():
        raise BatchDirectoryNotFound(directory)
    sources = []
    for s in scan_batch_directory(Path(real_dir)):
        real_f = _real_path_inside(Path(s), real_root)
        if real_f is None:
            continue
        sources.append(real_f)
    return sources


def build_lint_payload(scope: str, *, auto_resolve: bool, adversarial: bool, lifecycle: bool,
                       check_url_availability: Optional[bool] = None) -> dict:
    """``POST /jobs/lint``'s payload shape — thin, since that route is already close to a
    passthrough, but still built in one place rather than two."""
    payload: dict = {"scope": scope, "auto_resolve": auto_resolve, "adversarial": adversarial,
                     "lifecycle": lifecycle}
    if check_url_availability is not None:
        payload["check_url_availability"] = check_url_availability
    return payload
