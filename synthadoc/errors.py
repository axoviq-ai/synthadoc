# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
from __future__ import annotations
from typing import NoReturn

"""Synthadoc error code registry.

Every user-facing error carries a short, stable code so that errors can be
searched, documented, and handled programmatically.

Format: <CATEGORY>-<NNN>

Categories
----------
SRV    Server lifecycle errors (not running, port conflict, HTTP errors)
WIKI   Wiki filesystem errors (not found, invalid structure, not writable)
CFG    Configuration / environment errors (missing API key, bad provider)
SKILL  Skill dispatch and execution errors (not found, missing dep, blocked)
INGEST Ingest source errors (file not found, empty, wrong type)
JOB    Job management errors (not found)
SCHED  Scheduled-operation errors (not on the allowlist, cannot confirm)
"""

# ── Server ────────────────────────────────────────────────────────────────────
SRV_NOT_RUNNING  = "ERR-SRV-001"   # No server listening for the requested wiki
SRV_PORT_IN_USE  = "ERR-SRV-002"   # Port already bound by another process
SRV_HTTP_ERROR   = "ERR-SRV-003"   # Server returned a 4xx/5xx response
SRV_BG_CRASH     = "ERR-SRV-004"   # Background server process exited immediately
SRV_MEMORY_UNREADABLE = "ERR-SRV-005"   # serve --all cannot read system memory to limit how many wikis start
SRV_NO_CREDENTIAL = "ERR-SRV-006"   # [auth] enforce is on and the CLI has no key to send

# ── Wiki ──────────────────────────────────────────────────────────────────────
WIKI_NOT_FOUND       = "ERR-WIKI-001"  # Wiki root directory does not exist
WIKI_INVALID         = "ERR-WIKI-002"  # Directory exists but missing wiki/ subfolder
WIKI_NOT_WRITABLE    = "ERR-WIKI-003"  # wiki/ directory is not writable
WIKI_ALREADY_EXISTS  = "ERR-WIKI-004"  # Install target already exists on disk
WIKI_DEMO_NOT_FOUND  = "ERR-WIKI-005"  # Unknown demo template name
WIKI_NOT_REGISTERED  = "ERR-WIKI-006"  # Name not in ~/.synthadoc/wikis.json
BACKUP_INCOMPATIBLE  = "ERR-WIKI-007"  # Backup requires newer db_schema_version

# ── Config / Environment ──────────────────────────────────────────────────────
CFG_MISSING_API_KEY  = "ERR-CFG-001"   # Required env var (API key) not set
CFG_UNKNOWN_PROVIDER = "ERR-CFG-002"   # Provider name not recognised
CFG_DUPLICATE_KEY    = "ERR-CFG-003"   # Duplicate TOML key (e.g. two active "default =" lines)
CFG_INVALID_TOML     = "ERR-CFG-004"   # TOML syntax error in config file
CFG_NO_PROVIDER      = "ERR-CFG-005"   # [agents] section present but every "default =" line is commented out
CFG_INVALID_AUTH     = "ERR-CFG-006"   # Unknown or wrongly typed setting under [auth]
CFG_INVALID_TLS      = "ERR-CFG-007"   # Unusable [server] tls_cert / tls_key (half set, not absolute, unreadable, wrong key)


class ConfigError(Exception):
    """Raised by load_config when the config file is malformed or contradictory.

    Carries ``code`` (an ERR-CFG-* constant) and ``hint`` separately so the CLI
    layer can route them through ``cli_error()`` without re-parsing the message.
    """

    def __init__(self, code: str, message: str, hint: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.hint = hint


def _short_wiki_path(path) -> str:
    """Format a wiki-relative display path for error messages.

    config_path is always <wiki_root>/.synthadoc/config.toml (every load_config
    call site in this codebase builds it that way) — an absolute path, which
    would otherwise print the user's home directory and OS username into a
    message that can end up in logs, bug reports, or screenshots. Keep only
    the last 3 components: "<wiki-dir-name>/.synthadoc/config.toml".
    """
    from pathlib import Path
    parts = Path(path).parts
    return "/".join(parts[-3:]) if len(parts) >= 3 else str(path)


class MissingApiKeyError(RuntimeError):
    """Raised by ``make_provider`` when a required API key env var is not set.

    Safe to raise from background job workers — carries a user-readable message
    and is treated as a permanent failure (no retries). The CLI layer catches it
    and formats it with ``cli_error``.
    """

    def __init__(self, var: str, provider: str, url: str, config_path=None) -> None:
        self.var = var
        self.provider = provider
        self.url = url
        self.config_path = config_path
        config_ref = f"{_short_wiki_path(config_path)}'s" if config_path else "config.toml's"
        super().__init__(
            f"[{CFG_MISSING_API_KEY}] {var} is not set. "
            f"synthadoc is configured to use {provider} as its LLM provider "
            f"(see {config_ref} [agents] section). "
            f"Set the env var before starting the server: "
            f"export {var}=<your-key>  (get one at {url})"
        )

# ── Skills ────────────────────────────────────────────────────────────────────
SKILL_NOT_FOUND   = "ERR-SKILL-001"  # No skill matched the source string
SKILL_MISSING_DEP = "ERR-SKILL-002"  # Required pip package not installed
SKILL_URL_BLOCKED = "ERR-SKILL-003"  # URL returned 403 (bot/paywall protection)
SKILL_WEB_NO_KEY  = "ERR-SKILL-004"  # TAVILY_API_KEY not set for web search
SKILL_URL_TLS     = "ERR-SKILL-005"  # TLS connection or certificate verification failed
SKILL_NO_TRANSCRIPT = "ERR-SKILL-006"  # YouTube video has no transcript to return
SKILL_URL_RATE_LIMITED = "ERR-SKILL-007"  # URL returned 429; the job waits and tries again


# DomainBlockedException is defined in skills/base.py so the url skill stays
# decoupled from synthadoc core. Re-exported here so all existing callers
# (orchestrator, tests) continue to work unchanged.
from synthadoc.skills.base import (  # noqa: F401
    DomainBlockedException, SiteRateLimited, TlsConnectionError, TranscriptUnavailableError,
)

# ── Provider ──────────────────────────────────────────────────────────────────
PROVIDER_DAILY_QUOTA    = "ERR-PROV-001"  # Daily API quota exhausted for today
CODING_TOOL_QUOTA       = "ERR-PROV-002"  # Coding tool CLI usage quota exhausted
CODING_TOOL_PERMANENT   = "ERR-PROV-004"  # Coding tool returned a permanent non-retryable error
PROVIDER_CONFIG         = "ERR-PROV-005"  # Provider misconfigured — retrying will never help


class DailyQuotaExhaustedException(Exception):
    """Raised when a provider's daily request quota is exhausted.

    Unlike per-minute rate limits, daily quotas do not reset for hours.
    The orchestrator catches this and permanently fails the job rather than
    requeuing it — retrying today is futile.
    """
    def __init__(self, provider: str) -> None:
        self.provider = provider
        super().__init__(
            f"[{PROVIDER_DAILY_QUOTA}] Daily quota exhausted for {provider} — "
            f"no retry possible until quota resets (typically midnight UTC). "
            f"Upgrade to a paid API key or switch providers."
        )


class CodingToolQuotaExhaustedException(Exception):
    """Raised when a coding tool CLI provider (Claude Code, Opencode) hits its usage quota.

    Unlike per-minute rate limits, coding tool quotas require waiting hours before resetting.
    The orchestrator permanently fails the job rather than requeuing.
    """
    def __init__(self, tool_name: str) -> None:
        super().__init__(
            f"[{CODING_TOOL_QUOTA}] {tool_name} usage quota exhausted — "
            f"wait for quota to reset, then retry the job. "
            f"Or switch provider temporarily: synthadoc serve -w <wiki> --provider anthropic"
        )


class CodingToolPermanentError(Exception):
    """Raised when a coding tool CLI returns a permanent, non-retryable error.

    Examples: model does not support chat completions (e.g. a speech/audio model
    configured as the default), invalid API key, model not found.  Retrying
    will never help — the orchestrator permanently fails the job immediately
    rather than burning through the retry budget.
    """
    def __init__(self, tool_name: str, detail: str) -> None:
        super().__init__(
            f"[{CODING_TOOL_PERMANENT}] {tool_name} returned a permanent error "
            f"(retrying will not help): {detail}"
        )


class ProviderConfigurationError(Exception):
    """Raised when a provider is misconfigured in a way that retrying will not fix.

    Examples: DeepSeek reasoning mode not disabled, model field set to an
    incompatible value.  The orchestrator permanently fails the job so the
    user sees the actionable message immediately rather than after all retries
    are exhausted.
    """
    def __init__(self, detail: str) -> None:
        super().__init__(f"[{PROVIDER_CONFIG}] Provider misconfigured: {detail}")


# ── Ingest ────────────────────────────────────────────────────────────────────
INGEST_NOT_FOUND  = "ERR-INGEST-001"  # Source file or directory not found
INGEST_EMPTY      = "ERR-INGEST-002"  # Source file exists but is empty
INGEST_NOT_DIR    = "ERR-INGEST-003"  # --batch target exists but is not a directory

# ── Query ─────────────────────────────────────────────────────────────────────
QUERY_TIMEOUT = "ERR-QUERY-001"  # LLM synthesis timed out; retry the query

# ── Jobs ──────────────────────────────────────────────────────────────────────
JOB_NOT_FOUND = "ERR-JOB-001"   # Job ID does not exist in jobs.db

# ── Scheduled operations ───────────────────────────────────────────────────────
SCHED_NOT_ALLOWED       = "ERR-SCHED-001"  # op is not on the scheduler's allowlist
SCHED_CONFIRM_FAILED    = "ERR-SCHED-002"  # schedule confirm could not verify an entry
SCHED_SECRET_UNAVAILABLE = "ERR-SCHED-003"  # the signing key could not be read or created

# ── Agent ─────────────────────────────────────────────────────────────────────
AGENT_FAILED = "ERR-AGENT-001"  # LLM agent call failed (empty response, bad JSON, timeout)


def cli_error(code: str, message: str, hint: str = "") -> NoReturn:
    """Print a categorised error and exit with code 1.

    Only call from CLI-layer code. Agents and skills raise standard Python
    exceptions (with the error code embedded in the message string).

    Parameters
    ----------
    code:
        One of the constants defined in this module, e.g. ``SRV_NOT_RUNNING``.
    message:
        Human-readable description of what went wrong.
    hint:
        Optional follow-up text (suggested fix, next step).
    """
    import typer
    lines = [f"\n[{code}] {message}"]
    if hint:
        lines.append(hint)
    lines.append("")
    typer.echo("\n".join(lines), err=True)
    raise typer.Exit(1)
