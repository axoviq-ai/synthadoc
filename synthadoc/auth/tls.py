# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Built-in HTTPS: check ``[server] tls_cert`` / ``tls_key`` before ``serve`` binds, and warn
when the certificate is close to its end date.

The server refuses to start on anything that would make it look secure and not be: a pair
that does not load, a key that does not match, a passphrase it cannot answer, a key any user
of the machine can read, or authentication switched off (see the design,
``docs/plans/2026-12-19-v1.6.0-step13-builtin-tls-design.md``). An expired or nearly expired
certificate is a warning only: refusing would stop an operator starting the server to fix it.
"""
from __future__ import annotations

import asyncio
import logging
import os
import ssl
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Awaitable, Callable, Optional

logger = logging.getLogger(__name__)

# TLS 1.2 suites the server offers (TLS 1.3 suites are separate and all fine). uvicorn's own
# default, "TLSv1", leaves TLS 1.2 with CBC-SHA1 suites and even enables NULL-encryption and
# anonymous ones, which a custom client could choose and send in the clear. These are the
# forward-secret AEAD suites every current client supports (Mozilla "intermediate" without DHE).
SERVER_CIPHERS = ("ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-RSA-AES128-GCM-SHA256:"
                  "ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-RSA-AES256-GCM-SHA384:"
                  "ECDHE-ECDSA-CHACHA20-POLY1305:ECDHE-RSA-CHACHA20-POLY1305")

_IS_POSIX = os.name == "posix"
WARN_WITHIN_DAYS = 14
_DAY = 86400
# Docker and Kubernetes mount secrets here, usually 0444 or 0644 by design.
_SECRET_MOUNTS = ("/run/secrets/", "/var/run/secrets/")


class TlsError(Exception):
    """The TLS settings cannot be used. ``message`` says what is wrong, ``hint`` the fix."""

    def __init__(self, message: str, hint: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint


class _NeedsPassphrase(Exception):
    pass


def _refuse_passphrase() -> str:
    # Called by OpenSSL for an encrypted key. Raising here keeps it from prompting on the
    # terminal, which would hang a container or a service manager.
    raise _NeedsPassphrase()


def _under_secret_mount(path: str) -> bool:
    resolved = os.path.realpath(path).replace("\\", "/")
    return resolved.startswith(_SECRET_MOUNTS)


def _key_mode_problem(key: str) -> Optional[str]:
    """A message when other users of this machine can read the key, else ``None``. Group
    access is allowed (Debian's ``ssl-cert`` group, Kubernetes volumes); world access is not.
    Judged on the file a link points to. Not checked on Windows or under a secrets mount."""
    if not _IS_POSIX or _under_secret_mount(key):
        return None
    mode = os.stat(key).st_mode
    if mode & stat.S_IROTH:
        return f"[server] tls_key {key} is readable by every user of this machine."
    if mode & stat.S_IWOTH:
        return f"[server] tls_key {key} is writable by every user of this machine."
    return None


def check_tls(cfg) -> None:
    """Return silently when TLS is off or usable; raise :class:`TlsError` otherwise."""
    cert, key = cfg.server.tls_cert, cfg.server.tls_key
    if not cert and not key:
        return
    if not cfg.auth.enforce:
        raise TlsError(
            "[server] tls_cert is set but [auth] enforce is off.",
            "Turn on [auth] enforce = true, or leave TLS off and put a TLS proxy in front. "
            "Built-in HTTPS is for servers that require sign-in.")
    for setting, path in (("tls_cert", cert), ("tls_key", key)):
        if not Path(path).is_file():
            raise TlsError(f"[server] {setting} file not found: {path}",
                           f"Check the path in [server] {setting}.")
        try:
            with open(path, "rb"):
                pass
        except OSError as exc:
            raise TlsError(f"[server] {setting} cannot be read: {path} ({exc.strerror or exc})",
                           "Give the user that runs synthadoc read access to the file.") from exc
    problem = _key_mode_problem(key)
    if problem:
        raise TlsError(problem, f"Run: chmod 600 {key}  (the file may be owned by the service "
                                "user, and group access is fine, but not other users).")
    # Python words a bad certificate file and a bad key file the same way, so look at the files
    # to name the right setting.
    for setting, path, marker in (("tls_cert", cert, "-----BEGIN CERTIFICATE"),
                                  ("tls_key", key, "PRIVATE KEY-----")):
        try:
            head = Path(path).read_bytes()[:1_000_000].decode("ascii", "ignore")
        except OSError:
            continue                                     # reported by the readability check
        if marker not in head:
            raise TlsError(f"[server] {setting} is not a usable PEM file (no "
                           f"{'certificate' if setting == 'tls_cert' else 'private key'} found in it).",
                           "Both files must be PEM text; the certificate file may hold a chain.")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2          # only used to load the pair; same floor as serving
    try:
        context.load_cert_chain(cert, key, password=_refuse_passphrase)
    except _NeedsPassphrase as exc:
        raise TlsError("[server] tls_key is protected by a passphrase, which synthadoc cannot "
                       "ask for at start.",
                       "Use a key without a passphrase (for example `openssl rsa -in old.key "
                       "-out new.key`) and keep it readable only by the service user.") from exc
    except ssl.SSLError as exc:
        reason = str(getattr(exc, "reason", "") or exc)
        if "KEY_VALUES_MISMATCH" in reason or "key values mismatch" in reason.lower():
            raise TlsError("[server] tls_cert and tls_key do not match each other.",
                           "Use the key that was made together with this certificate.") from exc
        which = "tls_key" if "KEY" in reason.upper() and "CERT" not in reason.upper() else "tls_cert"
        raise TlsError(f"[server] {which} is not a usable PEM file ({reason}).",
                       "Both files must be PEM text; the certificate file may hold a chain.") from exc


def certificate_days_left(cert_path: str, now: Optional[datetime] = None) -> Optional[int]:
    """Whole days until the leaf certificate ends (negative once it has), or ``None`` when the
    file cannot be read or ``cryptography`` is not installed (it is not a runtime dependency)."""
    try:
        from cryptography import x509
        data = Path(cert_path).read_bytes()
        leaf = x509.load_pem_x509_certificate(data)       # the first certificate in the file
        ends = leaf.not_valid_after_utc
    except Exception:                                      # noqa: BLE001 - a date is a nicety
        return None
    return (ends - (now or datetime.now(timezone.utc))).days


def warn_expiring_certificate(cfg, now: Optional[datetime] = None) -> bool:
    """One WARNING when the certificate ends within 14 days or already has. Never raises."""
    if not cfg.server.tls_cert:
        return False
    left = certificate_days_left(cfg.server.tls_cert, now)
    if left is None or left > WARN_WITHIN_DAYS:
        return False
    when = "has expired" if left < 0 else f"expires in {left} days"
    logger.warning("The TLS certificate %s %s. Renew it and restart `synthadoc serve`: the "
                   "server reads the files only at start.", cfg.server.tls_cert, when)
    return True


async def watch_certificate(cfg, *, interval: float = _DAY,
                            sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                            clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
    """Warn now and then once a day, until cancelled."""
    while True:
        await asyncio.to_thread(warn_expiring_certificate, cfg, clock())
        await sleep(interval)
