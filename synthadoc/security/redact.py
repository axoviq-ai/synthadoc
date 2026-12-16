# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""Redaction of secrets from text, URLs and objects.

Defence in depth: the primary rule is still "never log or store a secret". Redaction
runs at output boundaries (log records, job errors, scheduler output, API responses)
and never rewrites data the system needs to work, such as stored source URLs.

Every pattern uses bounded or single-class quantifiers and a fixed prefix, so matching
is linear-time (the project has fixed ReDoS findings before); the tests feed it very
long adversarial inputs.
"""
from __future__ import annotations

import logging
import re
import threading
from typing import Any, Iterable, Optional, Union
from urllib.parse import parse_qsl, unquote, urlsplit, urlunsplit

from synthadoc.skills.masking import MASK as _MASK
from synthadoc.skills.masking import TOKEN_PATTERNS as _TOKEN_PATTERNS

logger = logging.getLogger("synthadoc.security.redact")

_NOT_MASKED = r"(?!\[REDACTED\])"

_USERINFO_RE = re.compile(r"([A-Za-z][A-Za-z0-9+.\-]{1,20}://)[^/\s@]+@")
# Possessive quantifiers (Python 3.11+) stop the engine backtracking into fewer spaces, which
# would let a second pass re-match "Authorization: [REDACTED]" and break idempotence.
_HEADER_RE = re.compile(
    r"""(?i)\b(authorization|proxy-authorization|cookie|set-cookie)(["']?+\s*+[:=]\s*+["']?+)"""
    + _NOT_MASKED + r"""[^\r\n"',}]*""")
_BEARER_RE = re.compile(r"(?i)\b(bearer\s+)" + _NOT_MASKED + r"[A-Za-z0-9._~+/=\-]{8,}")
# "%" lets a percent-encoded name (api%5Fkey) match: the server decodes it, so it is masked too.
_PARAM_RE = re.compile(r"""([?&;#])([A-Za-z0-9_.%\-]{1,60})=([^&#\s"'<>]*)""")
# A quoted value is masked whole, spaces and punctuation included: a passphrase such as
# {"password": "correct horse battery"} must not leave its later words behind. A quote that
# is never closed masks to the end of the line. An unquoted value stops at a delimiter.
# The name may carry up to three leading words (new_password, session_token, x-csrf-token):
# "_" is a word character, so a plain word boundary before "password" never matched inside
# them. Both the prefix and the quote are bounded, so matching stays linear. The quote may be
# backslash-escaped (a JSON document inside a JSON string: {"body": "{\"password\": ...}"}).
# There every backslash of the inner document is doubled, so a quote inside the password is
# three backslashes and a quote (\\\"), which must not be taken for the closing one (\").
# input_value is what pydantic's validation errors call the rejected input.
_KV_RE = re.compile(
    r"""(?i)(?<![A-Za-z0-9])((?:[A-Za-z0-9]{1,20}[_-]){0,3}(?:password|passwd|pwd|secret|"""
    r"""api[_-]?key|apikey|token|input_value))(\\?["']?\s*[=:]\s*)("""
    # in a nested document: \\\x or a doubled backslash is content, the escaped quote ends it
    r"""(?P<q>\\["'])""" + _NOT_MASKED
    + r"""(?:\\\\\\[^\r\n]|\\\\|(?!(?P=q))\\[^\r\n]|[^\\\r\n])*(?P=q)?"""
    # a plain quoted value, with ordinary escapes
    r"""|(?P<p>["'])""" + _NOT_MASKED + r"""(?:(?!(?P=p))(?:[^\\\r\n]|\\.))*(?P=p)?"""
    # unquoted; it may start with a backslash, but not with an escaped quote (handled above)
    r"""|(?!\\["'])""" + _NOT_MASKED + r"""[^\s,;&"'}\]]+)""")
# pydantic shows the rejected input as its repr, which for anything but a plain string
# ({...}, [...], b'..', SecretStr(...)) is not a quoted value. Mask it up to ", input_type=",
# or to the end of the line. One greedy pass per line, so it stays linear.
_INPUT_VALUE_RE = re.compile(
    r"""(?i)(?<![A-Za-z0-9])(input_value=)(?!\[REDACTED\])(?![\\"'])([^\r\n]+)""")

# Display/log masking: broad on purpose, over-redacting a log line is harmless.
_BROAD_PARAMS = frozenset({
    "token", "access_token", "refresh_token", "id_token", "api_key", "apikey", "api-key",
    "key", "secret", "client_secret", "password", "passwd", "pwd", "sig", "signature",
    "auth", "code", "session", "sessionid", "session_id", "credential", "x-amz-signature",
    "x-amz-credential", "x-amz-security-token", "x-goog-signature", "x-goog-credential",
})
# Refusal/warning: narrow and high-confidence, `?code=US` and `?key=<doc-id>` are identifiers.
_NARROW_PARAMS = frozenset({
    "access_token", "token", "api_key", "apikey", "secret", "password", "passwd",
    "signature", "x-amz-signature", "x-amz-credential",
})

_SENSITIVE_KEYS = frozenset({
    "authorization", "proxy_authorization", "cookie", "set_cookie", "password", "passwd",
    "pwd", "secret", "token", "api_key", "apikey", "access_token", "refresh_token",
    "id_token", "client_secret", "auth_token", "credential", "credentials", "private_key",
    "session_token", "x_api_key",
})
# The same name endings the text path masks. "_token" is singular, so counts such as
# max_tokens and input_tokens are left alone.
_SENSITIVE_SUFFIXES = ("_password", "_passwd", "_pwd", "_secret", "_api_key", "_apikey",
                       "_token", "_private_key")

_MIN_REGISTERED_LEN = 6
_MAX_REGISTERED = 1000
_lock = threading.Lock()
_registered: list = []
_snapshot: tuple = ()          # longest first, so a long secret is not split by a short one


def register_secret_value(value: Union[str, bytes]) -> None:
    """Scrub an exact secret of unknown shape (an OAuth token) wherever it appears.

    Per process: the server and each child that holds a secret must register it.
    Very short values are ignored (they would mangle ordinary text); the registry is
    capped and evicts the oldest value first.
    """
    global _snapshot
    if isinstance(value, bytes):
        value = value.decode("utf-8", "ignore")
    if not isinstance(value, str) or len(value) < _MIN_REGISTERED_LEN:
        return
    with _lock:
        if value in _registered:
            return
        _registered.append(value)
        if len(_registered) > _MAX_REGISTERED:
            _registered.pop(0)
        _snapshot = tuple(sorted(_registered, key=len, reverse=True))


def clear_registered_values() -> None:
    global _snapshot
    with _lock:
        _registered.clear()
        _snapshot = ()


def _mask_param(match: "re.Match[str]") -> str:
    name, value = match.group(2), match.group(3)
    if unquote(name).lower() in _BROAD_PARAMS and value != _MASK:
        return f"{match.group(1)}{name}={_MASK}"
    return match.group(0)


def _mask_kv(match: "re.Match[str]") -> str:
    head = match.group(1) + match.group(2)
    quote, value = match.group("q") or match.group("p"), match.group(3)
    if quote is None:
        return head + _MASK
    closed = len(value) > len(quote) and value.endswith(quote)
    return head + quote + _MASK + (quote if closed else "")


def _mask_input_value(match: "re.Match[str]") -> str:
    shown = match.group(2)
    tail = shown.rfind(", input_type=")
    return match.group(1) + _MASK + (shown[tail:] if tail >= 0 else "")


def redact_text(text: Any) -> Any:
    """Return ``text`` with secrets masked; non-strings pass through unchanged."""
    if not isinstance(text, str) or not text:
        return text
    out = _USERINFO_RE.sub(lambda m: m.group(1) + _MASK + "@", text)
    out = _HEADER_RE.sub(lambda m: m.group(1) + m.group(2) + _MASK, out)
    out = _BEARER_RE.sub(lambda m: m.group(1) + _MASK, out)
    out = _PARAM_RE.sub(_mask_param, out)
    # Before the token shapes: a quoted password that begins with a key-shaped string must be
    # masked whole, not have its first word replaced and the rest left behind.
    out = _INPUT_VALUE_RE.sub(_mask_input_value, out)
    out = _KV_RE.sub(_mask_kv, out)
    for pattern in _TOKEN_PATTERNS:
        out = pattern.sub(_MASK, out)
    for secret in _snapshot:
        if secret in out:
            out = out.replace(secret, _MASK)
    return out


def _mask_query(query: str) -> str:
    return _PARAM_RE.sub(_mask_param, "&" + query)[1:] if query else query


def redact_url(url: str) -> str:
    """Display form of a URL: userinfo dropped, secret-looking parameters masked."""
    if not isinstance(url, str):
        return url
    try:
        parts = urlsplit(url)
    except ValueError:
        return redact_text(url)
    if not parts.scheme and not parts.netloc:
        return redact_text(url)
    netloc = parts.netloc
    if "@" in netloc:
        netloc = _MASK + "@" + netloc.rsplit("@", 1)[1]
    return urlunsplit((parts.scheme, netloc, parts.path,
                       _mask_query(parts.query), _mask_query(parts.fragment)))


def find_secret_params(url: str) -> list:
    """Names of high-confidence secret parameters in ``url`` (for warnings or refusal)."""
    try:
        query = urlsplit(url).query
    except ValueError:
        return []
    return [name for name, _ in parse_qsl(query, keep_blank_values=True)
            if name.lower() in _NARROW_PARAMS]


def source_url_warnings(source: str) -> list:
    """Warnings for an ingest source whose URL carries a secret parameter or credentials.

    Names the parameters only, never their values or the URL. Warn-only: the URL is stored
    as given and masked wherever it is displayed.
    """
    if not isinstance(source, str):
        return []
    source = source.strip()
    if not source.lower().startswith(("http://", "https://")):
        return []
    warnings = []
    names = list(dict.fromkeys(find_secret_params(source)))
    if names:
        warnings.append("source URL carries secret parameter(s): " + ", ".join(names)
                        + ". It is stored as given and shown masked.")
    try:
        has_userinfo = "@" in urlsplit(source).netloc
    except ValueError:
        has_userinfo = False
    if has_userinfo:
        warnings.append("source URL carries credentials before the host (user:password@). "
                        "They are stored as given and shown masked.")
    return warnings


def _is_sensitive_key(key: Any) -> bool:
    normal = str(key).lower().replace("-", "_")
    return normal in _SENSITIVE_KEYS or normal.endswith(_SENSITIVE_SUFFIXES)


_MAX_DEPTH = 30


def redact_obj(obj: Any, _path: frozenset = frozenset(), _depth: int = 0) -> Any:
    """Deep copy of ``obj`` with sensitive keys masked and strings redacted."""
    if isinstance(obj, str):
        return redact_text(obj)
    if not isinstance(obj, (dict, list, tuple)):
        return obj
    if id(obj) in _path:
        return "[CYCLE]"
    if _depth >= _MAX_DEPTH:
        return "[TRUNCATED]"
    path = _path | {id(obj)}
    if isinstance(obj, dict):
        return {
            key: (_MASK if _is_sensitive_key(key) and value is not None and value != ""
                  else redact_obj(value, path, _depth + 1))
            for key, value in obj.items()
        }
    items = [redact_obj(item, path, _depth + 1) for item in obj]
    return items if isinstance(obj, list) else tuple(items)


def safe_error(exc: BaseException, *, public: str) -> str:
    """Log the redacted detail server-side and return the text that is safe for clients."""
    logger.warning("%s: %s: %s", public, type(exc).__name__, redact_text(str(exc)))
    return public


class RedactingFilter(logging.Filter):
    """Handler filter: redact the message, its arguments and the exception text."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - a broken format string must still be logged
            return True
        redacted = redact_text(message)
        if redacted != message:
            record.msg, record.args = redacted, None
        if record.exc_info and record.exc_info[0] is not None:
            try:
                record.exc_text = redact_text(logging.Formatter().formatException(record.exc_info))
            except Exception:  # noqa: BLE001
                pass
        return True


def install_log_filter(logger_names: Iterable[str] = ("",)) -> None:
    """Attach the redacting filter to the handlers of the named loggers (idempotent).

    Handlers added later are not covered, so call this after logging is configured.
    The empty name is the root logger.
    """
    for name in logger_names:
        for handler in logging.getLogger(name).handlers:
            if not any(isinstance(f, RedactingFilter) for f in handler.filters):
                handler.addFilter(RedactingFilter())
