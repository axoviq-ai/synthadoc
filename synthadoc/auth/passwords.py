# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Password hashing: argon2id when ``argon2-cffi`` is installed, stdlib scrypt otherwise.

A stored hash is one PHC-style string that says which algorithm and which parameters made
it, so either kind verifies wherever its algorithm is available, and a weaker one is
replaced the next time the user signs in (``Verdict.needs_rehash``). Nothing here imports
the rest of the engine.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import re
import secrets
import unicodedata
from dataclasses import dataclass

try:  # optional: left out where no wheel exists (Intel Mac), see pyproject.toml
    import argon2 as _argon2
except ImportError:  # pragma: no cover - exercised by tests that set it to None
    _argon2 = None

# Current parameters: 46 MiB, 2 passes, 1 lane (OWASP lists 46 MiB / t=1 and 19 MiB / t=2 as its
# floor; this is above both). About 70 ms per check, 184 MiB at most when the sign-in pool
# runs 4 at once. A hash made at the older 19 MiB setting still verifies and is replaced
# after the user next signs in (``Verdict.needs_rehash``). One lane because a thief cracking
# a stolen database runs many guesses in parallel anyway, so extra lanes only add latency here.
ARGON2_TIME, ARGON2_MEMORY_KIB, ARGON2_PARALLELISM = 2, 47104, 1
SCRYPT_LN, SCRYPT_R, SCRYPT_P = 16, 8, 2
_SALT_BYTES, _HASH_BYTES = 16, 32

# Largest parameters accepted from a stored string, so a damaged or hostile row cannot
# make one sign-in allocate gigabytes or run for minutes. scrypt needs 128 * r * 2**ln bytes;
# the limit below keeps that at or under 128 MiB, well inside the 256 MiB the call is given.
_MAX_SCRYPT_P = 8
_MAX_SCRYPT_BYTES = 128 * 1024 * 1024
_MAX_ARGON2_MEMORY_KIB, _MAX_ARGON2_TIME, _MAX_ARGON2_PARALLELISM = 262144, 10, 8
_SCRYPT_MAXMEM = 256 * 1024 * 1024

_SCRYPT_RE = re.compile(
    r"^\$scrypt\$ln=(\d{1,3}),r=(\d{1,4}),p=(\d{1,4})\$([A-Za-z0-9+/]{1,128})\$([A-Za-z0-9+/]{1,128})$")
_ARGON2_RE = re.compile(r"^\$argon2id\$v=(\d{1,3})\$m=(\d{1,10}),t=(\d{1,4}),p=(\d{1,4})\$[^$]{1,200}\$[^$]{1,200}$")


class AlgorithmUnavailable(Exception):
    """A stored hash needs a library this machine does not have."""


@dataclass(frozen=True)
class Verdict:
    ok: bool
    needs_rehash: bool


def normalise(password: str) -> str:
    """The form a password is hashed and checked in (Unicode NFKC)."""
    return unicodedata.normalize("NFKC", password)


def argon2_available() -> bool:
    return _argon2 is not None


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.b64decode(text + "=" * (-len(text) % 4), validate=True)


def _encode(password: str) -> bytes:
    """The bytes that are hashed. A string that cannot be encoded (a lone surrogate, which
    JSON allows) raises ``ValueError``; callers that check a password turn that into "wrong"."""
    try:
        return normalise(password).encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("The password contains characters that cannot be stored.") from None


def _scrypt(password: str, salt: bytes, ln: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(_encode(password), salt=salt, n=2 ** ln, r=r, p=p,
                          maxmem=_SCRYPT_MAXMEM, dklen=_HASH_BYTES)


def _argon2_hasher():
    return _argon2.PasswordHasher(time_cost=ARGON2_TIME, memory_cost=ARGON2_MEMORY_KIB,
                                  parallelism=ARGON2_PARALLELISM)


def hash_password(password: str) -> str:
    """A new hash with the best algorithm available now. ``ValueError`` for a password that
    cannot be encoded (the policy refuses those first)."""
    _encode(password)
    if _argon2 is not None:
        return _argon2_hasher().hash(normalise(password))
    salt = secrets.token_bytes(_SALT_BYTES)
    digest = _scrypt(password, salt, SCRYPT_LN, SCRYPT_R, SCRYPT_P)
    return f"$scrypt$ln={SCRYPT_LN},r={SCRYPT_R},p={SCRYPT_P}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, stored: str) -> Verdict:
    """Check *password* against *stored*.

    A malformed hash, or one with parameters beyond the bounds, is simply ``ok=False``.
    An argon2 hash on a machine without the library raises ``AlgorithmUnavailable``: that
    is not a wrong password, and the fix is to set the password again.
    """
    if not isinstance(stored, str):
        return Verdict(False, False)
    try:
        _encode(password)
    except ValueError:                       # the same answer on every platform: not this password
        return Verdict(False, False)
    if stored.startswith("$argon2id$"):
        return _verify_argon2(password, stored)
    if stored.startswith("$scrypt$"):
        return _verify_scrypt(password, stored)
    return Verdict(False, False)


def _verify_scrypt(password: str, stored: str) -> Verdict:
    match = _SCRYPT_RE.match(stored)
    if match is None:
        return Verdict(False, False)
    ln, r, p = (int(match.group(i)) for i in (1, 2, 3))
    if not (1 <= ln <= 30 and 1 <= r <= 64 and 1 <= p <= _MAX_SCRYPT_P
            and 128 * r * 2 ** ln <= _MAX_SCRYPT_BYTES):
        return Verdict(False, False)
    try:
        salt, expected = _unb64(match.group(4)), _unb64(match.group(5))
    except (binascii.Error, ValueError):
        return Verdict(False, False)
    if not (8 <= len(salt) <= 64 and 16 <= len(expected) <= 64):
        return Verdict(False, False)
    try:
        actual = hashlib.scrypt(_encode(password), salt=salt, n=2 ** ln, r=r, p=p,
                                maxmem=_SCRYPT_MAXMEM, dklen=len(expected))
    except (ValueError, MemoryError):        # a row the library will not run is not a match
        return Verdict(False, False)
    if not hmac.compare_digest(actual, expected):
        return Verdict(False, False)
    weaker = ln < SCRYPT_LN or r < SCRYPT_R or p < SCRYPT_P
    return Verdict(True, weaker or _argon2 is not None)  # argon2id is preferred when present


def _verify_argon2(password: str, stored: str) -> Verdict:
    match = _ARGON2_RE.match(stored)
    if match is None:
        return Verdict(False, False)
    memory, time_cost, parallelism = (int(match.group(i)) for i in (2, 3, 4))
    if not (1 <= memory <= _MAX_ARGON2_MEMORY_KIB and 1 <= time_cost <= _MAX_ARGON2_TIME
            and 1 <= parallelism <= _MAX_ARGON2_PARALLELISM):
        return Verdict(False, False)
    if _argon2 is None:
        raise AlgorithmUnavailable(
            "This password was stored with argon2id, which needs the argon2-cffi library. "
            "Install it, or set the password again with `synthadoc user passwd`.")
    try:
        _argon2.PasswordHasher().verify(stored, normalise(password))
    except Exception:  # noqa: BLE001 - mismatch, invalid or unsupported hash: all "no"
        return Verdict(False, False)
    weaker = (memory < ARGON2_MEMORY_KIB or time_cost < ARGON2_TIME
              or parallelism < ARGON2_PARALLELISM)
    return Verdict(True, weaker)


_dummy: dict[bool, str] = {}


def verify_dummy(password: str) -> None:
    """Do the work of one verification, for a user that does not exist or is disabled, so
    an answer takes about as long whether or not the name is real."""
    key = _argon2 is not None
    if key not in _dummy:
        _dummy[key] = hash_password(secrets.token_hex(16))
    try:
        verify_password(password, _dummy[key])
    except AlgorithmUnavailable:  # pragma: no cover - the dummy matches the available algorithm
        pass
