# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Masking of credentials in content that is kept and read, such as a transcript.

Kept under ``synthadoc/skills/`` so the session skill runs with nothing outside that folder.
Standard library only. ``synthadoc.security.redact`` (log and output masking) takes the key
formats from here, so there is one list. Unlike that log masking, which may mask freely,
this replaces only what looks like a real credential, so code such as
"token = tokenizer.next()" and ordinary sentences stay as written.

Every pattern uses bounded quantifiers, so matching is linear-time.
"""
from __future__ import annotations

import re

MASK = "[REDACTED]"

TOKEN_PATTERNS = tuple(re.compile(p) for p in (
    r"\bsk-ant-[A-Za-z0-9_\-]{20,}",
    r"\bsk-[A-Za-z0-9_\-]{20,}",
    r"\btvly-[A-Za-z0-9_\-]{16,}",
    r"\bAIza[0-9A-Za-z_\-]{30,}",
    r"\bgsk_[A-Za-z0-9]{20,}",
    r"\bgh[pousr]_[A-Za-z0-9]{30,}",
    r"\bxox[abprs]-[A-Za-z0-9\-]{10,}",
    r"\bAKIA[0-9A-Z]{16}\b",
    r"\beyJ[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-]{5,}",
    r"(?<![A-Za-z0-9])sd_[A-Za-z0-9]+_[A-Za-z0-9_\-]{16,}",   # not \b: "MY_KEY_sd_..." must match
    r"(?<![A-Za-z0-9])sds_[0-9a-f]{12}_[0-9a-f]{64}",           # a sign-in session token
    r"(?<![A-Za-z0-9])sda_[A-Za-z0-9_\-]{43}",                 # the local admin key
))

_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z ]{0,30}PRIVATE KEY-----[\s\S]{0,10000}?-----END [A-Z ]{0,30}PRIVATE KEY-----")
_URL_PASSWORD_RE = re.compile(r"([A-Za-z][A-Za-z0-9+.\-]{1,20}://[^/\s:@]{0,100}):[^/\s@]{1,200}@")
_AUTH_VALUE_RE = re.compile(
    r"(?i)\b((?:bearer|authorization\s{0,5}[:=]\s{0,5}basic)\s{1,5})"
    r"(?=[A-Za-z._~+/=\-]{0,200}[0-9])[A-Za-z0-9._~+/=\-]{12,}")
_ASSIGNED_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])"
    r"((?:password|passwd|pwd|secret|token|api[_\-]?key|apikey|access[_\-]?key)(?![A-Za-z0-9_\-]))"
    r"""(["']?\s{0,5}[:=]\s{0,5})"""
    r"""(?:(["'])([^"'\r\n]{8,200})\3"""
    r"""|([A-Za-z0-9_\-+/=!@#$%^&*~]{8,200})(?![A-Za-z0-9_.(\[]))""")


def _mask_assigned(match: "re.Match[str]") -> str:
    quote = match.group(3) or ""
    value = match.group(4) if quote else match.group(5)
    # Words and identifiers without a digit are far more often prose or code than a secret.
    if not any(c.isdigit() for c in value) or value == MASK:
        return match.group(0)
    return f"{match.group(1)}{match.group(2)}{quote}{MASK}{quote}"


def redact_credentials(text: str) -> str:
    """Mask keys, tokens, passwords and private keys in content, leaving the rest as it is.

    Best effort: a secret with no recognisable shape or name next to it is not found.
    """
    if not text:
        return text
    out = _PRIVATE_KEY_RE.sub(MASK, text)
    out = _URL_PASSWORD_RE.sub(lambda m: m.group(1) + ":" + MASK + "@", out)
    out = _AUTH_VALUE_RE.sub(lambda m: m.group(1) + MASK, out)
    for pattern in TOKEN_PATTERNS:
        out = pattern.sub(MASK, out)
    return _ASSIGNED_RE.sub(_mask_assigned, out)
