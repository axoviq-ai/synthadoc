# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 Paul Chen / axoviq.com
# Plugin interface — third-party skills may extend these base classes under any licence.
# This file is intentionally stdlib-only so skills/ can operate without the rest of
# the synthadoc package (e.g. when installed standalone into Claude Code or another agent).
from __future__ import annotations

import zipfile
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Union
from urllib.parse import urlsplit


# Office files are zip archives. These bounds are far above real documents and keep one
# file from exhausting memory when it is unpacked.
MAX_OFFICE_XML_BYTES = 200 * 1024 * 1024
MAX_OFFICE_TOTAL_BYTES = 1024 * 1024 * 1024
_XML_SUFFIXES = (".xml", ".rels", ".vml")

# Oldest pdfminer.six the skills will use.
_PDFMINER_MINIMUM = 20251230


def check_office_file(source: str) -> None:
    """Raise ValueError if the Office file at *source* would unpack past the size limits.

    A path that is missing or is not a zip archive is left for the parser to report.
    """
    try:
        with zipfile.ZipFile(source) as archive:
            members = archive.infolist()
    except (OSError, zipfile.BadZipFile):
        return
    total = sum(m.file_size for m in members)
    xml = sum(m.file_size for m in members if m.filename.lower().endswith(_XML_SUFFIXES))
    if xml > MAX_OFFICE_XML_BYTES or total > MAX_OFFICE_TOTAL_BYTES:
        raise ValueError(
            f"'{source}' is too large to read: it unpacks to {total // (1024 * 1024)} MB "
            f"({xml // (1024 * 1024)} MB of document XML)."
        )


def pdfminer_is_current() -> bool:
    """True when the installed pdfminer.six is new enough to use."""
    import pdfminer

    version = str(getattr(pdfminer, "__version__", ""))[:8]
    return version.isdigit() and int(version) >= _PDFMINER_MINIMUM


@dataclass
class Message:
    """Minimal LLM message contract used by vision and summarisation skills.

    Keeping this here (not in synthadoc.providers) means skills that call an
    LLM (image, youtube) can do so without importing the full providers package.
    synthadoc.providers.base re-exports this class so all existing code is
    unaffected.
    """
    role: str
    content: Union[str, list]  # list for vision: [{"type": "image", ...}, ...]


class SiteRateLimited(Exception):
    """Raised by UrlSkill when a site answers 429: it is fine to try again later.

    It deliberately has no ``status_code``: Synthadoc reads that as the model
    provider's rate limit.
    """
    def __init__(self, domain: str, url: str, retry_after: float | None = None) -> None:
        self.domain = domain
        self.url = url
        self.retry_after = retry_after
        super().__init__(f"[ERR-SKILL-007] Site asked to slow down (429): {domain}")


class DomainBlockedException(Exception):
    """Raised by UrlSkill when a site returns a bot-blocking HTTP status.

    Defined here (not in synthadoc.errors) so the url skill stays decoupled
    from Synthadoc core.  synthadoc.errors re-exports this class so the
    orchestrator's isinstance() check continues to work unchanged.
    """
    def __init__(self, domain: str, url: str, status_code: int) -> None:
        self.domain = domain
        self.url = url
        self.status_code = status_code
        super().__init__(
            f"[ERR-SKILL-003] Site blocked automated access ({status_code}): {domain}"
        )


class TlsConnectionError(Exception):
    """Raised by UrlSkill when the TLS connection cannot be established.

    Permanent until the machine's setup changes, so it is not retried. Returning an empty
    page instead would read as a successful fetch of a blank page.
    """
    def __init__(self, url: str, reason: str) -> None:
        self.url = url
        host = urlsplit(url).hostname or url
        if "CERTIFICATE_VERIFY_FAILED" in reason:
            what = (f"TLS certificate verification failed for {host}. If your network inspects "
                    "TLS, set SSL_CERT_FILE to its CA certificate file.")
        else:
            what = f"TLS connection to {host} failed."
        super().__init__(f"[ERR-SKILL-005] {what} ({reason})")


class TranscriptUnavailableError(Exception):
    """Raised by YoutubeSkill when there is no transcript to return.

    Returning empty text instead would read as a successful fetch of a silent video.
    """
    def __init__(self, url: str, why: str) -> None:
        self.url = url
        super().__init__(f"[ERR-SKILL-006] No transcript for {url}: {why}.")


@dataclass
class Triggers:
    extensions: list[str] = field(default_factory=list)
    intents: list[str] = field(default_factory=list)


@dataclass
class SkillMeta:
    name: str
    description: str
    # New structured fields
    version: str = "1.0"
    entry_script: str = "scripts/main.py"
    entry_class: str = ""
    triggers: Triggers = field(default_factory=Triggers)
    requires: list[str] = field(default_factory=list)
    skill_dir: Optional[Path] = None
    # Deprecated: kept for backwards compat with old flat-file skill classes
    extensions: list[str] = field(default_factory=list)

    def __post_init__(self):
        if not self.triggers.extensions and self.extensions:
            self.triggers = Triggers(extensions=list(self.extensions), intents=self.triggers.intents)
        if not self.entry_class:
            self.entry_class = "".join(p.title() for p in self.name.split("_")) + "Skill"


@dataclass
class ExtractedContent:
    text: str
    source_path: str
    metadata: dict = field(default_factory=dict)


class BaseSkill(ABC):
    skill_dir: Optional[Path] = None
    _resources_dir: Optional[Path] = None  # deprecated; use skill_dir

    def __init__(self):
        self._resource_cache: dict[str, str] = {}

    def get_resource(self, name: str) -> str:
        """Tier 3: search assets/ then references/ lazily. Falls back to _resources_dir."""
        if name in self._resource_cache:
            return self._resource_cache[name]
        # New folder-based lookup
        if self.skill_dir is not None:
            for subdir in ("assets", "references"):
                candidate = self.skill_dir / subdir / name
                if candidate.exists():
                    self._resource_cache[name] = candidate.read_text(encoding="utf-8")
                    return self._resource_cache[name]
        # Legacy fallback for old-style skills using _resources_dir
        if self._resources_dir is not None:
            legacy = self._resources_dir / name
            if legacy.exists():
                self._resource_cache[name] = legacy.read_text(encoding="utf-8")
                return self._resource_cache[name]
        raise FileNotFoundError(
            f"Resource '{name}' not found in assets/, references/, or resources/ "
            f"(skill_dir={self.skill_dir})"
        )

    @abstractmethod
    async def extract(self, source: str) -> ExtractedContent: ...
