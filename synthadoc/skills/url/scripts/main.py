# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
import logging
import os
import ssl
import tempfile
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import httpx
from bs4 import BeautifulSoup
from urllib.parse import urlparse
from synthadoc.skills.base import (
    BaseSkill, DomainBlockedException, SiteRateLimited, ExtractedContent, SkillMeta, TlsConnectionError,
    pdfminer_is_current,
)
from synthadoc.skills.net_guard import UrlPolicy, make_fetcher

logger = logging.getLogger(__name__)

# Say who is asking, in the usual form for well-behaved bots. Some sites refuse a client that
# claims to be a browser and does not look like one.
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; Synthadoc; +https://github.com/axoviq-ai/synthadoc)",
}

# HTTP status codes that indicate bot/access blocking (not transient errors)
# 429 is not among them: it asks us to slow down, see _retry_after.
_BLOCKED_STATUSES = {403, 401}


def _retry_after(value: str) -> float | None:
    """Seconds asked for by a Retry-After header (a number or a date), or None."""
    if value.strip().isdigit():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
        return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError):
        return None

def _build_ssl_context() -> ssl.SSLContext:
    """The default certificates (system store, or SSL_CERT_FILE / SSL_CERT_DIR) plus certifi.

    The default ones carry the CA of a network that inspects TLS; certifi covers Pythons
    that cannot read a system store, such as the macOS python.org installer.
    """
    context = ssl.create_default_context()
    try:
        import certifi
    except ImportError:
        return context
    context.load_verify_locations(certifi.where())
    return context


_SSL_CONTEXT = _build_ssl_context()


def _setting(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes")


def _standalone_fetcher():
    """The fetcher used when no host injects one: the same guard Synthadoc applies.

    It needs only httpx. A person running the skill can relax it with
    SYNTHADOC_ALLOW_PRIVATE_URLS=1 (intranet and localhost) or
    SYNTHADOC_TRUST_PROXY_ENV=1 (use HTTP(S)_PROXY).
    """
    return make_fetcher(UrlPolicy(allow_private=_setting("SYNTHADOC_ALLOW_PRIVATE_URLS"),
                                  trust_proxy_env=_setting("SYNTHADOC_TRUST_PROXY_ENV")))


class UrlSkill(BaseSkill):
    meta = SkillMeta(name="url", description="Fetch and extract text from web URLs",
                     extensions=["https://", "http://"])

    def __init__(self, fetch_timeout: int = 30, fetcher=None) -> None:
        super().__init__()
        self._fetch_timeout = fetch_timeout
        # Optional async callable fetch(url, *, headers, timeout, ssl_context) -> httpx.Response.
        # A host application (Synthadoc) injects a fetcher built from its configuration;
        # without one the skill builds its own, see _standalone_fetcher.
        self._fetcher = fetcher

    async def _fetch(self, source: str) -> httpx.Response:
        fetch = self._fetcher or _standalone_fetcher()
        return await fetch(
            source, headers=_HEADERS, timeout=self._fetch_timeout, ssl_context=_SSL_CONTEXT)

    async def extract(self, source: str) -> ExtractedContent:
        try:
            resp = await self._fetch(source)
        except httpx.ConnectError as exc:
            err_str = str(exc)
            if "CERTIFICATE_VERIFY_FAILED" in err_str or "SSL" in err_str.upper():
                raise TlsConnectionError(source, err_str) from exc
            raise  # non-SSL ConnectError — let orchestrator handle (retry with backoff)
        if resp.status_code == 429:
            raise SiteRateLimited(domain=urlparse(source).hostname or source, url=source,
                                  retry_after=_retry_after(resp.headers.get("retry-after", "")))
        if resp.status_code in _BLOCKED_STATUSES:
            domain = urlparse(source).hostname or source
            raise DomainBlockedException(
                domain=domain, url=source, status_code=resp.status_code
            )
        resp.raise_for_status()
        content_type = resp.headers.get("content-type", "")
        is_pdf = "application/pdf" in content_type or source.lower().endswith(".pdf")
        if is_pdf:
            import asyncio
            return await asyncio.to_thread(self._extract_pdf_response, resp.content, source)
        html = resp.text

        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(["script", "style", "nav", "footer"]):
            tag.decompose()
        return ExtractedContent(text=soup.get_text(separator="\n", strip=True),
                                source_path=source, metadata={"url": source})

    def _extract_pdf_response(self, content: bytes, source: str) -> ExtractedContent:
        """Write PDF bytes to a temp file and extract text via pypdf with pdfminer fallback.

        Truncated or malformed PDFs (PdfStreamError) are handled gracefully:
        pypdf is tried first; on failure pdfminer.six is tried; if both fail
        an empty ExtractedContent is returned so the job completes as 'skipped'
        rather than dying after 3 retries.
        """
        import pypdf

        logging.getLogger("pypdf").setLevel(logging.ERROR)

        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
            tmp.write(content)
            tmp_path = tmp.name

        try:
            # --- pypdf attempt ---
            try:
                parts = []
                with open(tmp_path, "rb") as f:
                    reader = pypdf.PdfReader(f)
                    num_pages = len(reader.pages)
                    for page in reader.pages:
                        t = page.extract_text()
                        if t:
                            parts.append(t)
                text = "\n".join(parts)
                if text.strip():
                    return ExtractedContent(text=text, source_path=source,
                                            metadata={"url": source, "pages": num_pages})
                # Empty yield — fall through to pdfminer
            except Exception as pypdf_err:
                logger.warning("pypdf failed for %s (%s) — trying pdfminer fallback", source, pypdf_err)

            # --- pdfminer fallback ---
            try:
                if not pdfminer_is_current():
                    raise RuntimeError("pdfminer.six is out of date; upgrade it with pip")
                from pdfminer.high_level import extract_text as pdfminer_extract
                text = pdfminer_extract(tmp_path)
                num_pages = 0  # pdfminer doesn't report page count cheaply
                if text.strip():
                    return ExtractedContent(text=text, source_path=source,
                                            metadata={"url": source, "pages": num_pages})
            except Exception as pm_err:
                logger.warning("pdfminer fallback also failed for %s (%s)", source, pm_err)

            # Both extractors failed — return empty so IngestAgent skips gracefully
            logger.warning("PDF at %s could not be extracted (truncated or malformed) — skipping", source)
            return ExtractedContent(text="", source_path=source,
                                    metadata={"url": source, "pages": 0})
        finally:
            os.unlink(tmp_path)
