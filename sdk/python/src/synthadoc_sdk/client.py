# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026-2027 Paul Chen / axoviq.com
"""One client instance for one wiki server."""
from __future__ import annotations

import os
import re
import ssl
import time
from pathlib import Path

import httpx

from synthadoc_sdk.errors import (ApiError, AuthNotEnabled, ConfigurationError, ConnectionFailed,
                                  JobTimeout, KeyRejected, PermissionDenied, ServerTooOld)
from synthadoc_sdk.models import Access, Job, JobStatus, ReviewPage

KEY_VARIABLE = "SYNTHADOC_API_KEY"
CA_VARIABLE = "SYNTHADOC_CA_CERT"
ROLE_FOR_SCOPE = {"read": "viewer", "write": "contributor", "operate": "operator", "admin": "admin"}
# The permission each call needs, so a refusal can be explained. The server still decides.
CALL_SCOPES = {
    ("GET", "/status"): "read",
    ("GET", "/jobs/{job_id}"): "read",
    ("GET", "/candidates"): "write",
    ("POST", "/jobs/ingest"): "write",
}
_REFRESH_SINCE = (1, 6, 1)
_QUEUE_FULL_TRIES = 5


class SynthadocClient:
    """Connects to one wiki's server.

    *key* defaults to ``SYNTHADOC_API_KEY`` and *ca_cert* (needed only for a certificate no
    public authority signed) to ``SYNTHADOC_CA_CERT``.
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
        self._http = httpx.Client(base_url=address, verify=verify, timeout=timeout,
                                  headers={"Authorization": f"Bearer {key}"})
        self._access: Access | None = None

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "SynthadocClient":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    # ── calls ─────────────────────────────────────────────────────────────────

    def check_access(self, needs: str | None = None) -> Access:
        """Ask the server who this key is. With *needs*, require that permission."""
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

    def ingest(self, source: str) -> Job:
        """Queue a source (normally a URL). Returns at once; use wait() for the outcome."""
        return self._enqueue({"source": source})

    def refresh(self, url: str) -> Job:
        """Queue a re-read of a URL that changed. Its pages are staged for review."""
        if not url.startswith(("http://", "https://")):
            raise ConfigurationError("refresh() takes a URL")
        version = str(self._call("GET", "/status").get("version", ""))
        match = re.match(r"(\d+)\.(\d+)\.(\d+)", version)
        # An older server ignores the flag and reports success without refreshing anything.
        if not match or tuple(map(int, match.groups())) < _REFRESH_SINCE:
            needed = ".".join(map(str, _REFRESH_SINCE))
            raise ServerTooOld(f"refresh() needs Synthadoc {needed} or later; "
                               f"this server is {version or 'unknown'}")
        return self._enqueue({"source": url, "refresh": True})

    def job(self, job_id: str) -> Job:
        return Job.from_json(self._call("GET", "/jobs/{job_id}", job_id=job_id))

    def wait(self, job_id: str, *, timeout: float = 900, poll: float = 5) -> Job:
        """Wait until the job has finished, however it finished."""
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
        return [ReviewPage(p["slug"], p.get("title", ""), p.get("confidence", ""),
                           p.get("created", ""), bool(p.get("replaces_existing")))
                for p in self._call("GET", "/candidates")]

    # ── internals ─────────────────────────────────────────────────────────────

    def _enqueue(self, body: dict) -> Job:
        data = self._call("POST", "/jobs/ingest", json=body)
        return Job(data["job_id"], JobStatus.PENDING, raw=data)

    def _require(self, scope: str, what: str) -> None:
        held = self._access.scopes
        if scope not in held:
            has = ", ".join(f"'{s}'" for s in sorted(held)) or "none"
            raise PermissionDenied(f"{what} needs the '{scope}' permission; this key has {has}. "
                                   f"Use a key with the {ROLE_FOR_SCOPE[scope]} role or higher.")

    def _call(self, method: str, route: str, *, json: dict | None = None, **path):
        # Before anything else is sent: is sign-in on, and may this key make the call?
        if self._access is None:
            self.check_access()
        self._require(CALL_SCOPES[method, route], f"{method} {route}")
        url = route.format(**{k: httpx.QueryParams({k: v})[k].replace("/", "%2F")
                              for k, v in path.items()})
        for attempt in range(1, _QUEUE_FULL_TRIES + 1):
            response = self._send(method, url, json=json)
            if response.status_code != 429 or attempt == _QUEUE_FULL_TRIES:
                return self._json(response)
            time.sleep(attempt)

    def _send(self, method: str, path: str, **kwargs) -> httpx.Response:
        try:
            return self._http.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            hint = (f" For a self-signed certificate set {CA_VARIABLE} or pass ca_cert=."
                    if "CERTIFICATE_VERIFY_FAILED" in str(exc) else "")
            raise ConnectionFailed(f"Cannot reach the server: {exc}.{hint}") from exc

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
