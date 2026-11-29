# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""Tamper detection for small structured records kept where others can edit them.

``schedules.json`` and ``live_sources.json`` live in the wiki folder, which is synced,
committed to git and restored from backups, and the scheduler runs what they say. A tag
over each entry, made with a key kept outside the wiki (a :class:`SecretStore`), lets the
server notice an entry it did not write.

* :func:`sign` returns ``v1.<64 hex>``: HMAC-SHA256 over the payload's canonical JSON
  (sorted keys, no whitespace, ASCII escapes, no NaN), with a fixed prefix and an optional
  *context* so a tag made for one purpose does not verify for another. Tuples and lists
  sign alike, so a record that went through a JSON file still verifies.
* :func:`verify` answers ``True`` only for an exact match. A malformed tag, or a payload
  that cannot be represented, is ``False``, never an exception. A weak or mistyped *key*
  is a programming error and raises.
* :func:`load_or_create_key` returns the signing key, creating 256 random bits once, under
  the store's cross-process lock, so racing processes agree on one key.

Whether a failed check blocks anything is the caller's policy: the scheduler enforces it
only when ``[auth] enforce`` is on. Leaf module: stdlib and :mod:`synthadoc.security` only.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import re
import secrets
from collections.abc import Mapping
from typing import Any

from synthadoc.security.secret_store import Secret, SecretRef, SecretStore

KEY_BYTES = 32
MIN_KEY_BYTES = 16
MAX_DEPTH = 64
_VERSION = "v1"
_PREFIX = b"synthadoc-integrity-v1\0"
_TAG_RE = re.compile(r"v1\.[0-9a-f]{64}")


class IntegrityError(Exception):
    """The payload, key or context cannot be used. ``str(e)`` is generic and safe for API
    clients; ``detail`` (which field, why) is for the server log; ``hint`` is for the
    operator."""

    public_message = "Integrity check could not be performed."

    def __init__(self, detail: str = "", hint: str = "") -> None:
        super().__init__(self.public_message)
        self.detail = detail
        self.hint = hint


def _plain(value: Any, where: str, depth: int) -> Any:
    """A copy made only of dicts, lists and JSON scalars, or IntegrityError."""
    if depth > MAX_DEPTH:
        raise IntegrityError(f"{where} is nested deeper than {MAX_DEPTH} levels")
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise IntegrityError(f"{where} is not a finite number")
        return value
    if isinstance(value, Mapping):
        out = {}
        for k, v in value.items():
            if not isinstance(k, str):
                raise IntegrityError(f"{where} has a key that is not text: {type(k).__name__}")
            out[k] = _plain(v, f"{where}.{k}", depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [_plain(v, f"{where}[{i}]", depth + 1) for i, v in enumerate(value)]
    raise IntegrityError(f"{where} has a value JSON cannot hold exactly: {type(value).__name__}")


def _canonical(payload: Any) -> bytes:
    if not isinstance(payload, Mapping):
        raise IntegrityError("the payload must be a mapping")
    plain = _plain(payload, "payload", 0)
    try:
        text = json.dumps(plain, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=True, allow_nan=False)
    except (TypeError, ValueError, RecursionError) as exc:          # pragma: no cover
        raise IntegrityError(f"cannot encode the payload: {exc}") from exc
    return text.encode("ascii")


def _check_key(key: Any) -> bytes:
    if not isinstance(key, Secret):
        raise IntegrityError("the signing key must be a Secret")
    raw = key.reveal()
    if len(raw) < MIN_KEY_BYTES:
        raise IntegrityError(f"the signing key is shorter than {MIN_KEY_BYTES} bytes",
                             "Delete the key so a new one is created, then re-sign the entries.")
    return raw


def _check_context(context: Any) -> bytes:
    if not isinstance(context, str) or "\0" in context:
        raise IntegrityError("the context must be text without a NUL character")
    return context.encode("utf-8")


def sign(payload: Mapping[str, Any], *, key: Secret, context: str = "") -> str:
    """The integrity tag for *payload* (``v1.`` plus 64 lower-case hex characters)."""
    raw_key = _check_key(key)
    message = _PREFIX + _check_context(context) + b"\0" + _canonical(payload)
    return f"{_VERSION}." + hmac.new(raw_key, message, hashlib.sha256).hexdigest()


def verify(payload: Mapping[str, Any], tag: str, *, key: Secret, context: str = "") -> bool:
    """``True`` only when *tag* is exactly what :func:`sign` returns for this payload."""
    _check_key(key)
    _check_context(context)
    if not isinstance(tag, str) or not _TAG_RE.fullmatch(tag):
        return False
    try:
        expected = sign(payload, key=key, context=context)
    except IntegrityError:
        return False
    return hmac.compare_digest(expected.encode("ascii"), tag.encode("ascii"))


def load_or_create_key(store: SecretStore, ref: SecretRef) -> Secret:
    """The signing key at *ref*, created (256 random bits) if it does not exist yet.

    Creation takes the store's lock and looks again inside it, so processes that start
    together end up with one key. A read-only store cannot create one: that is an error,
    never a silent substitute. An existing key that is too short is refused and left alone.
    """
    existing = store.get(ref)
    if existing is None:
        if not store.writable:
            raise IntegrityError("the signing key is missing and the store is read-only",
                                 "Provide the signing key to the store, or use a writable one.")
        with store.lock(ref):
            existing = store.get(ref)
            if existing is None:
                store.put(ref, secrets.token_bytes(KEY_BYTES))
                existing = store.get(ref)
                if existing is None:                                # pragma: no cover
                    raise IntegrityError("the signing key could not be read back after creation")
    _check_key(existing)
    return existing
