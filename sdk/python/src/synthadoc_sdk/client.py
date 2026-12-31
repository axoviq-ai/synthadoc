# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026-2027 Paul Chen / axoviq.com
"""One client instance for one wiki server."""
from __future__ import annotations

import os
import re
import ssl
import time
from pathlib import Path
from urllib.parse import quote
from urllib.request import getproxies_environment, proxy_bypass_environment

import httpx

from synthadoc_sdk.errors import (ApiError, AuthNotEnabled, ConfigurationError, ConnectionFailed,
                                  JobTimeout, KeyRejected, PermissionDenied, ResponseTimeout,
                                  ServerTooOld)
from synthadoc_sdk.models import Access, Answer, Job, JobStatus, ReviewPage

KEY_VARIABLE = "SYNTHADOC_API_KEY"
CA_VARIABLE = "SYNTHADOC_CA_CERT"
ROLE_FOR_SCOPE = {"read": "viewer", "write": "contributor", "operate": "operator", "admin": "admin"}
# The permission each call needs, so a refusal can be explained. The server still decides.
CALL_SCOPES = {
    ("GET", "/status"): "read",
    ("GET", "/jobs/{job_id}"): "read",
    ("GET", "/candidates"): "write",
    ("POST", "/jobs/ingest"): "write",
    ("POST", "/query"): "read",
}
_REFRESH_SINCE = (1, 6, 1)
_QUEUE_FULL_TRIES = 5
_ANSWER_MARGIN = 30        # seconds to allow beyond the server's own query limit


class SynthadocClient:
    """A connection to one wiki's Synthadoc server.

    Use one client for each wiki, ideally as a context manager so that its connections are
    closed. Nothing is sent until the first call, which first checks that the server has
    sign-in turned on and that the key is accepted. Errors are subclasses of SynthadocError.

    Args:
        url: The server's address. It must start with ``https://``.
        key: The API key. Default: the ``SYNTHADOC_API_KEY`` environment variable.
        ca_cert: Certificate to trust, for a server whose certificate no public authority
            signed. Default: the ``SYNTHADOC_CA_CERT`` environment variable.
        timeout: Seconds to allow for each request.

    Raises:
        ConfigurationError: The address is not https, there is no key, the key is malformed,
            or the certificate file cannot be read.
    """

    def __init__(self, url: str, *, key: str | None = None, ca_cert: str | Path | None = None,
                 timeout: float = 60):
        try:
            address = httpx.URL(url)
        except httpx.InvalidURL:
            address = None
        if address is None or address.scheme != "https" or not address.host:
            raise ConfigurationError("The server address must start with https://")
        key = (key if key is not None else os.environ.get(KEY_VARIABLE, "")).strip()
        if not key:
            raise ConfigurationError(f"No API key. Set {KEY_VARIABLE} or pass key=.")
        if not all("!" <= c <= "~" for c in key):
            raise ConfigurationError("The API key contains spaces or characters a key never has")
        ca_cert = ca_cert or os.environ.get(CA_VARIABLE)
        try:
            verify = ssl.create_default_context(cafile=str(ca_cert)) if ca_cert else True
        except (OSError, ssl.SSLError) as exc:
            raise ConfigurationError(f"Cannot load the certificate {ca_cert}: {exc}") from exc
        self._timeout = timeout
        self._host = address.host
        self._certificate_given = bool(ca_cert)
        self._http = httpx.Client(base_url=address, verify=verify, timeout=timeout,
                                  headers={"Authorization": f"Bearer {key}"})
        self._access: Access | None = None
        self._can_refresh = False

    def close(self) -> None:
        """Close the connections. Leaving a ``with`` block does this."""
        self._http.close()

    def __enter__(self) -> "SynthadocClient":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    # ── calls ─────────────────────────────────────────────────────────────────

    def check_access(self, needs: str | None = None) -> Access:
        """Ask the server who this key is.

        Call it at start-up to fail early. Every call asks the server again.

        Args:
            needs: A permission the key must hold: ``read``, ``write``, ``operate`` or
                ``admin``.

        Returns:
            The key's name, role and permissions.

        Raises:
            AuthNotEnabled: The server has sign-in turned off.
            KeyRejected: The key is wrong, expired or revoked.
            PermissionDenied: The key does not hold *needs*.
            ConnectionFailed: The server cannot be reached or trusted.
        """
        if needs is not None and needs not in ROLE_FOR_SCOPE:
            raise ConfigurationError(f"No permission is called '{needs}'. "
                                     f"Choose from {', '.join(ROLE_FOR_SCOPE)}.")
        response = self._send("GET", "/auth/me")
        if response.status_code == 409:
            raise AuthNotEnabled(
                "This server has sign-in turned off, so API keys and roles are not enforced. "
                "Ask its administrator to set [auth] enforce = true and restart it.")
        data = self._json(response)
        self._access = Access(data["name"], data.get("role"), frozenset(data.get("scopes") or ()))
        if needs is not None:
            self._require(needs, "This")
        return self._access

    def ingest(self, source: str, *, force: bool = False, max_results: int | None = None,
               max_source_chars: int | None = None) -> Job:
        """Queue a source for the server to read and write into the wiki.

        Needs ``write``. The server fetches a URL itself, so it must be able to reach it.
        Whether new pages wait for review depends on the server's staging policy.

        Args:
            source: Normally a URL. A web search phrase such as ``search for: ...``, or a
                path inside the wiki on the server, also works.
            force: Skip the duplicate check and publish **without review**. Needs
                ``operate``. For a page that changed, use refresh() instead.
            max_results: The most results a web search source may bring in.
            max_source_chars: Read at most this many characters of the source.

        Returns:
            The queued job. Pass its ``id`` to wait() for the outcome.

        Raises:
            PermissionDenied: The key may not ingest, or may not force.
            ApiError: The server refused the request, for example because its queue stayed
                full after several tries (status 429).
        """
        if force:
            if self._access is None:
                self.check_access()
            self._require("operate", "ingest(force=True)")
        return self._enqueue({"source": source, "force": force or None,
                              "max_results": max_results, "max_source_chars": max_source_chars})

    def refresh(self, url: str, *, max_source_chars: int | None = None) -> Job:
        """Queue a new reading of a URL that changed, for review.

        Needs ``write`` and Synthadoc 1.6.1 or later. New versions of the URL's pages are
        staged; the live pages stay as they are until someone promotes them.

        Args:
            url: An ``http://`` or ``https://`` address that was ingested before.
            max_source_chars: Read at most this many characters of the source.

        Returns:
            The queued job.

        Raises:
            ConfigurationError: *url* is not a URL.
            ServerTooOld: The server is older than 1.6.1 and would ignore the request.
            PermissionDenied: The key may not ingest.
        """
        if not url.startswith(("http://", "https://")):
            raise ConfigurationError("refresh() takes a URL")
        if not self._can_refresh:
            self._require_refresh()
        return self._enqueue({"source": url, "refresh": True,
                              "max_source_chars": max_source_chars})

    def _require_refresh(self) -> None:
        # Only a yes is remembered, so an upgraded server is noticed without a new client.
        version = str(self._call("GET", "/status").get("version", "")) # type: ignore
        match = re.match(r"(\d+)\.(\d+)\.(\d+)", version)
        # An older server ignores the flag and reports success without refreshing anything.
        if not match or tuple(map(int, match.groups())) < _REFRESH_SINCE:
            needed = ".".join(map(str, _REFRESH_SINCE))
            raise ServerTooOld(f"refresh() needs Synthadoc {needed} or later; "
                               f"this server is {version or 'unknown'}")
        self._can_refresh = True

    def query(self, question: str, *, timeout_seconds: int = 60, no_cache: bool = False) -> Answer:
        """Ask the wiki a question. Needs ``read``.

        The server reads some phrasings as commands, such as ``ingest https://...``, and
        carries them out if the key's role allows it. Use a viewer key when passing on what
        other people type.

        Args:
            question: The question, in plain language.
            timeout_seconds: The server's time limit; 0 for none.
            no_cache: Ask for a new answer instead of a cached one.

        Returns:
            The answer, the pages it cites, and whether the wiki covers the question.

        Raises:
            ApiError: The server could not answer: ``status`` is 429 (model rate limit),
                502 or 503 (model unavailable) or 504 (time limit). It is not retried.
            ConnectionFailed: No reply arrived.
        """
        read = timeout_seconds + _ANSWER_MARGIN if timeout_seconds > 0 else None
        return Answer.from_json(self._call(
            "POST", "/query", timeout=httpx.Timeout(self._timeout, read=read),
            json={"question": question, "timeout_seconds": timeout_seconds, "no_cache": no_cache})) # type: ignore

    def job(self, job_id: str) -> Job:
        """Read a job's state once. Needs ``read``.

        A key without ``operate`` sees only the jobs it submitted.

        Args:
            job_id: The ``id`` returned by ingest() or refresh().

        Raises:
            ApiError: There is no such job for this key (status 404).
        """
        return Job.from_json(self._call("GET", "/jobs/{job_id}", job_id=job_id)) # type: ignore

    def wait(self, job_id: str, *, timeout: float = 900, poll: float = 5) -> Job:
        """Poll until the job has finished, however it finished. Needs ``read``.

        A failed or skipped job is returned, not raised.

        Args:
            job_id: The ``id`` returned by ingest() or refresh().
            timeout: Seconds to wait before giving up.
            poll: Seconds between checks.

        Returns:
            The finished job.

        Raises:
            JobTimeout: The job has not finished. It keeps running; call wait() again.
        """
        deadline = time.monotonic() + timeout
        while True:
            job = self.job(job_id)
            if job.done:
                return job
            if time.monotonic() >= deadline:
                raise JobTimeout(f"Job {job_id} is still {job.status} after {timeout:g} seconds",
                                 job_id)
            time.sleep(poll)

    def pages_awaiting_review(self) -> list[ReviewPage]:
        """List the staged pages nobody has decided on yet. Needs ``write``.

        Promoting and discarding them is done in Synthadoc by an operator.
        """
        return [ReviewPage(p["slug"], p.get("title", ""), p.get("confidence", ""),
                           p.get("created", ""), bool(p.get("replaces_existing")))
                for p in self._call("GET", "/candidates")] # type: ignore

    # ── internals ─────────────────────────────────────────────────────────────

    def _enqueue(self, body: dict) -> Job:
        body = {name: value for name, value in body.items() if value is not None}
        data = self._call("POST", "/jobs/ingest", json=body, retry_busy=True)
        return Job(data["job_id"], JobStatus.PENDING, raw=data) # type: ignore

    def _require(self, scope: str, what: str) -> None:
        held = self._access.scopes # type: ignore
        if scope not in held:
            has = ", ".join(f"'{s}'" for s in sorted(held)) or "none"
            raise PermissionDenied(f"{what} needs the '{scope}' permission; this key has {has}. "
                                   f"Use a key with the {ROLE_FOR_SCOPE[scope]} role or higher.")

    def _call(self, method: str, route: str, *, json: dict | None = None,
              timeout: httpx.Timeout | None = None, retry_busy: bool = False, **path):
        # Before anything else is sent: is sign-in on, and may this key make the call?
        if self._access is None:
            self.check_access()
        self._require(CALL_SCOPES[method, route], f"{method} {route}")
        url = route.format(**{k: quote(v, safe="") for k, v in path.items()})
        options = {"json": json} if timeout is None else {"json": json, "timeout": timeout}
        # Only a full job queue is worth a retry: a rate-limited query would spend model calls.
        tries = _QUEUE_FULL_TRIES if retry_busy else 1
        for attempt in range(1, tries + 1):
            response = self._send(method, url, **options)
            if response.status_code != 429 or attempt == tries:
                return self._json(response)
            time.sleep(attempt)

    def _send(self, method: str, path: str, **kwargs) -> httpx.Response:
        try:
            return self._http.request(method, path, **kwargs)
        except httpx.ReadTimeout as exc:
            raise ResponseTimeout("The server did not answer in time. It may still act on the "
                                  "request. Allow more with timeout= on the client.") from exc
        except httpx.HTTPError as exc:
            raise ConnectionFailed(f"Cannot reach the server: {exc}.{self._hint(exc)}") from exc

    def _hint(self, exc: Exception) -> str:
        """What to try next, chosen from what actually went wrong and what was configured."""
        text = str(exc)
        if "CERTIFICATE_VERIFY_FAILED" in text:
            if "mismatch" in text.lower():
                return (" The address in the URL must be one the certificate lists "
                        "(a DNS name or an IP address in its subject alternative names).")
            if not self._certificate_given:
                return f" For a self-signed certificate set {CA_VARIABLE} or pass ca_cert=."
            return " The certificate given does not match this server's. Check ca_cert=."
        proxies = getproxies_environment()
        proxy = next((name for name in ("https", "all") if name in proxies), None)
        if proxy and not proxy_bypass_environment(self._host):
            variable = "HTTPS_PROXY" if proxy == "https" else "ALL_PROXY"
            return (f" {variable} is set, so the call went to the proxy, not to the wiki. If the "
                    f"wiki is reached directly, add its host ({self._host}) to NO_PROXY.")
        return ""

    def _json(self, response: httpx.Response):
        status = response.status_code
        try:
            data = response.json()
        except ValueError:
            data = None
        if status == 200 and data is not None:
            return data
        detail = data.get("detail") if isinstance(data, dict) else None
        if status == 401:
            raise KeyRejected("The key was not accepted (wrong, expired or revoked)")
        if status == 403:
            raise PermissionDenied(f"The server refused: {detail or 'not permitted'}")
        request = response.request
        raise ApiError(f"{request.method} {request.url.path} answered {status}"
                       + (f": {detail}" if detail else ""), status)
