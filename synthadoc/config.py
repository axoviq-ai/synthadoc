# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
"""Configuration system for synthadoc.

Loads TOML configuration from global and project-level files,
merges them (project wins), and validates the result.
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Optional, Union

# ---------------------------------------------------------------------------
# Known providers
# ---------------------------------------------------------------------------


class Provider(StrEnum):
    ANTHROPIC  = "anthropic"
    OPENAI     = "openai"
    OLLAMA     = "ollama"
    GEMINI     = "gemini"
    GROQ       = "groq"
    MINIMAX    = "minimax"
    DEEPSEEK   = "deepseek"
    KIMI       = "kimi"
    QWEN       = "qwen"
    CLAUDE_CODE = "claude-code"
    OPENCODE   = "opencode"


# Set of valid provider strings — kept for validation and sorted listings.
KNOWN_PROVIDERS: frozenset[str] = frozenset(Provider)

STAGING_POLICIES: frozenset[str] = frozenset({"off", "all", "threshold"})
STAGING_CONFIDENCE_LEVELS: frozenset[str] = frozenset({"high", "medium", "low"})


# ---------------------------------------------------------------------------
# Leaf dataclasses
# ---------------------------------------------------------------------------


@dataclass
class AgentConfig:
    provider: str
    model: str
    base_url: str = ""
    thinking: str = ""  # "disabled" | "enabled" | "adaptive" | "" (provider default)
    effort: str = ""    # "low" | "medium" | "high" | "xhigh" | "max" | "" (provider default)
    max_num_ctx: int = 0  # Ollama only: caps the KV-cache context window (tokens).
    # 0 = provider default (65536, sized for a CPU/system-RAM machine). Lower
    # this on a GPU with limited VRAM — the KV cache competes with the model
    # weights for the same VRAM pool, which is typically much smaller than
    # system RAM on consumer GPUs.

    @property
    def is_local(self) -> bool:
        """True for providers that incur no per-token API cost.

        Includes Ollama (local inference) and CLI-delegation providers
        (claude-code, opencode) that bill via subscription rather than per token.
        """
        return self.provider in (Provider.OLLAMA, Provider.CLAUDE_CODE, Provider.OPENCODE)


@dataclass
class AgentsConfig:
    default: AgentConfig
    ingest: Optional[AgentConfig] = None
    query: Optional[AgentConfig] = None
    lint: Optional[AgentConfig] = None
    adversarial: Optional[AgentConfig] = None
    skill: Optional[AgentConfig] = None
    workflow: Optional[AgentConfig] = None  # override for agentic workflow tool-call loops
    llm_timeout_seconds: int = 0      # 0 = no limit (provider default)
    scaffold_max_tokens: int = 32768   # increase for reasoning models on large wikis
    query_max_tokens: int = 8192       # increase if reasoning model exhausts budget before answer
    workflow_max_tokens: int = 16384   # increase if agentic workflows truncate on large pages

    def resolve(self, agent_name: str) -> AgentConfig:
        """Return the effective AgentConfig for *agent_name*.

        If the agent has an override, it is already merged with the default's
        values at parse time, so we simply return it.  Falls back to default
        when no override exists.
        """
        override = getattr(self, agent_name, None)
        if override is None:
            return self.default
        # override was parsed with defaults filled in, so re-merge explicitly
        return AgentConfig(
            provider=override.provider,
            model=override.model,
            base_url=override.base_url,
            thinking=override.thinking,
            effort=override.effort,
            max_num_ctx=override.max_num_ctx,
        )


@dataclass
class CostConfig:
    soft_warn_usd: float = 0.50
    hard_gate_usd: float = 2.00
    auto_resolve_confidence_threshold: float = 0.85


@dataclass
class CacheConfig:
    version: str = "4"   # bump to invalidate all cached LLM responses


@dataclass
class IngestConfig:
    max_pages_per_ingest: int = 15
    chunk_size: int = 1500
    chunk_overlap: int = 150
    fetch_timeout_seconds: int = 30
    staging_policy: str = "off"           # "off" | "all" | "threshold"
    staging_confidence_min: str = "high"  # "high" | "medium" | "low"
    max_source_chars: int = 32000         # chars read from a source before truncation (~8k tokens)
    citation_source_lines: int = 400      # lines of source text shown to the citation LLM (Pass 4)
    citation_max_tokens: int = 8192       # output token budget for the citation LLM response
    max_download_bytes: int = 25 * 1024 * 1024  # cap on a URL response body, counted after decoding
    link_on_promote: bool = True          # cross-link pages after candidates promote (no LLM call)
    link_max_per_page: int = 3            # related pages linked from each promoted page


@dataclass
class QueryConfig:
    gap_score_threshold: float = 2.0   # BM25 score below which gap is detected
    context_token_budget: int = 10000  # legacy field — kept for context pack builds
    context_window: int = 0            # 0 = auto-detect from model map
    context_wiki_pct: int = 60
    context_history_pct: int = 20
    context_system_pct: int = 15
    context_index_pct: int = 5

    def __post_init__(self) -> None:
        total = self.context_wiki_pct + self.context_history_pct + \
                self.context_system_pct + self.context_index_pct
        if total > 100:
            raise ValueError(
                f"[query] context percentages sum to {total} — must be ≤ 100. "
                f"Current: wiki={self.context_wiki_pct}, history={self.context_history_pct}, "
                f"system={self.context_system_pct}, index={self.context_index_pct}."
            )


@dataclass
class QueueConfig:
    # Reserved for future parallel job execution. The worker loop currently
    # processes jobs sequentially, so this value has no effect at runtime.
    # Wiring it up requires: (1) WAL mode on AuditDB and JobQueue SQLite files
    # so concurrent writers don't contend, (2) a worker loop refactor to use
    # asyncio.Semaphore + asyncio.create_task(), and (3) per-job rate-limit
    # backoff instead of loop-level backoff. Revisit when multi-user / high-
    # throughput support is a design goal.
    max_parallel_ingest: int = 4
    max_retries: int = 3
    backoff_base_seconds: int = 5


@dataclass
class LogsConfig:
    level: str = "INFO"          # console log level: DEBUG | INFO | WARNING | ERROR
    max_file_mb: int = 5         # max size of synthadoc.log before rotation (MB)
    backup_count: int = 5        # number of rotated files to keep (total ≈ max_file_mb × backup_count)


@dataclass
class ServerConfig:
    host: str = "127.0.0.1"
    port: int = 7070
    reload: bool = False
    job_timeout_seconds: int = 600  # max time a single job runs before being killed

    # CLI → server HTTP timeouts.  Raise these when using a slow LLM provider
    # (e.g. opencode on an overloaded machine, local CPU-only models).
    client_timeout_seconds: int = 60        # simple requests (status, job enqueue, …)
    client_llm_timeout_seconds: int = 180   # LLM-driven endpoints (/analyse, /context/build)
    client_stream_timeout_seconds: int = 120  # SSE streaming (/query/stream)

    # Permit ingesting files whose absolute path falls outside the wiki root.
    # Set true only when this instance is never reachable through a reverse proxy
    # or loopback bridge that could relay remote requests as 127.0.0.1.
    # This is an operator-level deployment decision, not a per-request flag.
    allow_external_paths: bool = False
    # Names a reverse proxy serves this wiki under, e.g. ["wiki.example.com"]. Requests from
    # the web console behind the proxy are accepted for these names.
    allowed_hosts: list[str] = field(default_factory=list)
    # Web pages (full origins, e.g. "http://localhost:5173") that may call the API from a
    # browser, in addition to the Obsidian plugin and this server's own names. With
    # authentication on, the built-in dev-server origins are no longer allowed.
    cors_origins: list[str] = field(default_factory=list)
    # Serve HTTPS from this process: absolute paths to a certificate (a chain file is fine) and
    # its key. Both or neither. Needs [auth] enforce = true; restart after a renewal.
    tls_cert: str = ""
    tls_key: str = ""

    # Permit URL ingest and lint URL checks to reach private and loopback addresses
    # (intranet wikis, http://localhost docs). Cloud-metadata addresses and every local
    # wiki server port stay blocked even when this is on. Operator-level, never per request.
    allow_private_urls: bool = False
    # Honour HTTP(S)_PROXY for URL fetches. The proxy resolves names itself, so the
    # connection cannot be pinned to the validated address (best-effort pre-check only).
    trust_proxy_env: bool = False

    # Admin listener (exists only with [auth] enforce): a second, loopback-only port that
    # accepts only the local admin key. 0 means "the server port plus 10000".
    admin_host: str = "127.0.0.1"
    admin_port: int = 0
    # Operator accepts plain HTTP beyond loopback (a lab, or Docker behind a published port).
    # Allows a non-loopback bind and lifts the sign-in refusal over plain HTTP; one switch.
    allow_plain_http: bool = False

    @property
    def effective_admin_port(self) -> int:
        return self.admin_port or self.port + 10000


@dataclass
class ScheduleJob:
    op: str
    cron: str


@dataclass
class ScheduleConfig:
    jobs: list[ScheduleJob] = field(default_factory=list)


@dataclass
class WebSearchConfig:
    provider: str = "tavily"
    max_results: int = 20


@dataclass
class WikiConfig:
    domain: str = "General"
    # Optional label for the web UI sidebar. Empty = fall back to the wiki folder name.
    # The SYNTHADOC_WIKI_NAME env var takes precedence (useful for Docker, where the
    # mounted folder is always "wiki").
    display_name: str = ""


@dataclass
class LintConfig:
    adversarial_max_per_page: int = 3   # max issues flagged per page; must be >= adversarial_gate_threshold
    adversarial_concurrency: int = 8    # max parallel LLM calls during adversarial pass
    check_url_availability: bool = False  # HTTP HEAD check for URL sources (opt-in — adds network calls to lint)
    adversarial_gate_threshold: Optional[int] = None
    # Pages with this many or more adversarial warnings are auto-transitioned to
    # contradicted at the end of each adversarial pass.
    # None = gate disabled. 0 is never accepted — use None to disable.
    # Recommended starting value: 3 (general wikis), 1 (compliance-sensitive).
    contradiction_resolver_timeout_seconds: int = 3600


@dataclass
class SearchConfig:
    # "auto": BM25 fused with embedding search when fastembed is installed,
    #         silently BM25 otherwise. New wikis are created with "auto".
    # True: the same, but warns if fastembed is missing.
    # False: BM25 only. Also the value when the config has no vector line
    #        (wikis created before "auto" have false written in their config).
    # Either way, Chinese/Japanese/Korean pages and queries stay on BM25 (the
    # embedding model is English-only; see search.is_mostly_cjk).
    vector: Union[bool, str] = False
    vector_top_candidates: int = 20   # candidates taken from each of BM25 and embeddings


@dataclass
class AuditConfig:
    lifecycle_retention_days: int = 0   # 0 = keep forever
    url_staleness_days: int = 0          # 0 = never; mark URL-sourced pages stale after N days since last ingest


@dataclass
class ChatConfig:
    conversation_history_turns: int = 5   # 0 = disabled
    session_retention_days: int = 30
    clarify_lookback: int = 5  # assistant turns to scan back for an open clarify context


@dataclass
class AuthConfig:
    # When true the server requires a valid API key on every request. Off by default for
    # every install; must be a TOML boolean, not the string "false". Read at startup.
    enforce: bool = False
    # What a new password must satisfy: "length" (12+ characters, not common) or
    # "complexity" (also upper, lower, digit and symbol, for sites that require it).
    password_rules: str = "length"
    # A sensitive wiki refuses cross-wiki reads unless the coordinator's wiki id is in
    # cross_wiki_allow (which needs enforcement: without it the caller cannot be identified).
    sensitive: bool = False
    cross_wiki_allow: tuple[str, ...] = ()


@dataclass
class ContentHealthConfig:
    token_budget: int = 50_000
    thin_section_min_words: int = 40


@dataclass
class SecurityConfig:
    # None = key absent from config file (show one-time startup notice)
    # False = explicitly disabled
    # True = enabled; background scanner runs every scan_interval_days
    sensitive_scan_enabled: bool | None = None
    scan_interval_days: int = 7
    # Each entry: {"name": str, "pattern": str, "flags": str (optional, "i" for IGNORECASE)}
    custom_patterns: list = field(default_factory=list)


# ---------------------------------------------------------------------------
# Root config
# ---------------------------------------------------------------------------


@dataclass
class Config:
    agents: AgentsConfig
    cache: CacheConfig = field(default_factory=CacheConfig)
    cost: CostConfig = field(default_factory=CostConfig)
    ingest: IngestConfig = field(default_factory=IngestConfig)
    query: QueryConfig = field(default_factory=QueryConfig)
    queue: QueueConfig = field(default_factory=QueueConfig)
    logs: LogsConfig = field(default_factory=LogsConfig)
    server: ServerConfig = field(default_factory=ServerConfig)
    schedule: ScheduleConfig = field(default_factory=ScheduleConfig)
    web_search: WebSearchConfig = field(default_factory=WebSearchConfig)
    wiki: WikiConfig = field(default_factory=WikiConfig)
    search: SearchConfig = field(default_factory=SearchConfig)
    lint: LintConfig = field(default_factory=LintConfig)
    audit: AuditConfig = field(default_factory=AuditConfig)
    chat: ChatConfig = field(default_factory=ChatConfig)
    security: SecurityConfig = field(default_factory=SecurityConfig)
    auth: AuthConfig = field(default_factory=AuthConfig)
    content_health: ContentHealthConfig = field(default_factory=ContentHealthConfig)
    hooks: dict = field(default_factory=dict)
    wikis: dict = field(default_factory=dict)
    # The config.toml this Config was actually loaded from — project_config
    # when given, else global_config, else None (defaults only, no file).
    # Set by load_config(); exists so error messages (e.g. MissingApiKeyError)
    # can point at the real file instead of a generic "config.toml" mention.
    config_path: Optional[Path] = None


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


_VALID_THINKING_VALUES = frozenset({"", "disabled", "enabled", "adaptive"})
_VALID_EFFORT_VALUES = frozenset({"", "low", "medium", "high", "xhigh", "max"})


def _parse_auth(raw: object) -> AuthConfig:
    """``[auth]``, strictly: a setting that is misspelt or mistyped must stop startup, not
    leave the server unprotected. The message names the key and nothing else."""
    from synthadoc.errors import CFG_INVALID_AUTH, ConfigError

    if not isinstance(raw, dict):
        raise ConfigError(CFG_INVALID_AUTH, "[auth] must be a table.",
                          "Write it as an [auth] section.")
    unknown = sorted(set(raw) - {"enforce", "password_rules", "sensitive", "cross_wiki_allow"})
    if unknown:
        raise ConfigError(CFG_INVALID_AUTH, f"Unknown setting in [auth]: {', '.join(unknown)}",
                          "The settings are 'enforce', 'password_rules', 'sensitive' and "
                          "'cross_wiki_allow'.")
    enforce = raw.get("enforce", False)
    if not isinstance(enforce, bool):
        raise ConfigError(CFG_INVALID_AUTH,
                          "[auth] enforce must be true or false (a TOML boolean, not a string).")
    rules = raw.get("password_rules", "length")
    if rules not in ("length", "complexity"):
        raise ConfigError(CFG_INVALID_AUTH, "[auth] password_rules is not valid.",
                          "Use \"length\" or \"complexity\".")
    sensitive = raw.get("sensitive", False)
    if not isinstance(sensitive, bool):
        raise ConfigError(CFG_INVALID_AUTH,
                          "[auth] sensitive must be true or false (a TOML boolean, not a string).")
    allow = raw.get("cross_wiki_allow", [])
    from synthadoc.security.paths import is_wiki_id
    if (not isinstance(allow, list)
            or not all(isinstance(i, str) and is_wiki_id(i.lower()) for i in allow)):
        raise ConfigError(CFG_INVALID_AUTH, "[auth] cross_wiki_allow is not valid.",
                          "Give a list of wiki ids, e.g. [\"0b6f3d1e-5c0a-4b7e-9d2a-1f3c5e7a9b11\"]; "
                          "`synthadoc cross-wiki link` prints the line to add.")
    return AuthConfig(enforce=enforce, password_rules=rules, sensitive=sensitive,
                      cross_wiki_allow=tuple(i.lower() for i in allow))


def _parse_agent(raw: dict) -> AgentConfig:
    thinking = raw.get("thinking", "")
    if thinking not in _VALID_THINKING_VALUES:
        raise ValueError(
            f"Invalid thinking value '{thinking}'. "
            f"Must be one of: disabled, enabled, adaptive (or omit for provider default)."
        )
    effort = raw.get("effort", "")
    if effort not in _VALID_EFFORT_VALUES:
        raise ValueError(
            f"Invalid effort value '{effort}'. "
            f"Must be one of: low, medium, high, xhigh, max (or omit for provider default)."
        )
    max_num_ctx = int(raw.get("max_num_ctx", 0))
    if max_num_ctx < 0:
        raise ValueError(
            f"Invalid max_num_ctx value '{max_num_ctx}'. Must be a positive integer "
            f"(or omit/0 for the provider default)."
        )
    return AgentConfig(
        provider=raw["provider"],
        model=raw.get("model", ""),
        base_url=raw.get("base_url", ""),
        thinking=thinking,
        effort=effort,
        max_num_ctx=max_num_ctx,
    )


def _validate_provider(agent: AgentConfig) -> None:
    if agent.provider not in KNOWN_PROVIDERS:
        raise ValueError(
            f"Unknown provider '{agent.provider}'. "
            f"Must be one of: {', '.join(sorted(KNOWN_PROVIDERS))}"
        )


def _validate_lint(lint: "LintConfig") -> None:
    if (
        lint.adversarial_gate_threshold is not None
        and lint.adversarial_gate_threshold > 0
        and lint.adversarial_max_per_page < lint.adversarial_gate_threshold
    ):
        raise ValueError(
            f"[ERR-CFG-010] adversarial_max_per_page ({lint.adversarial_max_per_page}) "
            f"is less than adversarial_gate_threshold ({lint.adversarial_gate_threshold}). "
            f"The gate can never fire because the adversarial agent is capped below the "
            f"threshold. Set adversarial_max_per_page >= adversarial_gate_threshold in "
            f"config.toml."
        )


def _parse_vector_mode(value) -> Union[bool, str]:
    """[search] vector: true, false or "auto" (strings accepted case-insensitively)."""
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("true", "false"):
        return text == "true"
    if text == "auto":
        return "auto"
    raise ValueError(f'[search] vector must be true, false or "auto", not {value!r}')


def _validate_ingest_staging(policy: str, confidence_min: str) -> None:
    if policy not in STAGING_POLICIES:
        raise ValueError(
            f"Unknown staging_policy '{policy}'. "
            f"Must be one of: {', '.join(sorted(STAGING_POLICIES))}"
        )
    if confidence_min not in STAGING_CONFIDENCE_LEVELS:
        raise ValueError(
            f"Unknown staging_confidence_min '{confidence_min}'. "
            f"Must be one of: {', '.join(sorted(STAGING_CONFIDENCE_LEVELS))}"
        )


def _build_default_agents_config() -> AgentsConfig:
    """Return a sentinel AgentsConfig with no real default (used as base before merging)."""
    # We use a placeholder that will be replaced during _merge if the user
    # supplies [agents] sections.  We cannot construct AgentsConfig without a
    # default AgentConfig so we use a special sentinel value.
    return None  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# Merge logic
# ---------------------------------------------------------------------------


def _parse_allowed_hosts(value: object) -> list[str]:
    """``[server] allowed_hosts``: plain host names, no scheme, port or path."""
    if not isinstance(value, list) or not all(
            isinstance(v, str) and v and not any(c in v for c in "/:@ *") for v in value):
        raise ValueError('[server] allowed_hosts must be a list of host names, '
                         'for example ["wiki.example.com"], without scheme or port.')
    return [v.lower() for v in value]


def _parse_tls(sv: dict) -> tuple[str, str]:
    """``[server] tls_cert`` and ``tls_key``: both absolute paths, or neither."""
    from pathlib import Path
    from synthadoc.errors import CFG_INVALID_TLS, ConfigError
    hint = "Set both [server] tls_cert and tls_key to absolute file paths, or neither."
    found: dict[str, str] = {}
    for name in ("tls_cert", "tls_key"):
        value = sv.get(name, "")
        if not isinstance(value, str):
            raise ConfigError(CFG_INVALID_TLS, f"[server] {name} must be a file path (text).", hint)
        found[name] = value.strip()
    given = [n for n, v in found.items() if v]
    if len(given) == 1:
        missing = "tls_key" if given[0] == "tls_cert" else "tls_cert"
        raise ConfigError(CFG_INVALID_TLS,
                          f"[server] {given[0]} is set but {missing} is not.", hint)
    for name, value in found.items():
        if value and not Path(value).is_absolute():
            raise ConfigError(CFG_INVALID_TLS,
                              f"[server] {name} must be an absolute path, got {value!r}.", hint)
    return found["tls_cert"], found["tls_key"]


def _parse_cors_origins(value: object) -> list[str]:
    """``[server] cors_origins``: full origins (scheme, host, optional port), no wildcard."""
    from urllib.parse import urlsplit
    message = ('[server] cors_origins must be a list of full origins, for example '
               '["https://wiki.example.com"], without a path or wildcard.')
    if not isinstance(value, list):
        raise ValueError(message)
    found = []
    for item in value:
        if not isinstance(item, str) or not item or any(c in item for c in "*?#@ "):
            raise ValueError(message)
        try:
            parts = urlsplit(item)
            port = parts.port
        except ValueError:
            raise ValueError(message) from None
        if (parts.scheme not in ("http", "https") or not parts.hostname
                or parts.path not in ("", "/") or parts.query or parts.fragment):
            raise ValueError(message)
        host = parts.hostname.lower()
        host = f"[{host}]" if ":" in host else host
        if port == {"http": 80, "https": 443}[parts.scheme]:
            port = None                              # a browser does not send the default port
        found.append(f"{parts.scheme}://{host}" + (f":{port}" if port else ""))
    return found


def _parse_admin_host(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or any(c in value for c in "/ @"):
        raise ValueError('[server] admin_host must be an address, for example "127.0.0.1".')
    return value.strip()


def admin_port_range_error(server: "ServerConfig") -> Optional[str]:
    """Why the admin port in effect is unusable, or ``None``. Checked when the config is read
    and again by ``serve`` after ``--port`` changes the port the admin port is derived from."""
    if 1024 <= server.effective_admin_port <= 65535:
        return None
    return (f"[server] port {server.port} leaves no room for the default admin port "
            f"({server.effective_admin_port}); set [server] admin_port to a port between 1024 and 65535.")


def _parse_admin_port(value: object, port: object) -> int:
    """``[server] admin_port``: 0 (the default, server port plus 10000) or 1024-65535."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("[server] admin_port must be a whole number.")
    if value == 0:
        return 0
    if not 1024 <= value <= 65535:
        raise ValueError("[server] admin_port must be between 1024 and 65535.")
    if value == port:
        raise ValueError("[server] admin_port must differ from [server] port.")
    return value


def _parse_server_flag(sv: dict, key: str, env_var: str) -> bool:
    """Resolve a boolean [server] security flag with correct precedence.

    Resolution order (later wins):
      1. TOML value (bool or quoted string — "true"/"false" accepted)
      2. ``env_var`` — authoritative in BOTH directions when present;
         "1"/"true"/"yes" → True, any other non-empty value → False.
    """
    env_val = os.environ.get(env_var, "")
    if env_val:
        return env_val.lower() in ("1", "true", "yes")
    raw = sv.get(key, False)
    if isinstance(raw, bool):
        return raw
    return str(raw).lower() in ("1", "true", "yes")


def _merge(base_raw: dict, override_raw: dict) -> dict:
    """Deep-merge *override_raw* on top of *base_raw* (override wins).

    For dict values, recurse.  For list values (e.g. schedule.jobs), the
    override completely replaces the base.
    """
    result = dict(base_raw)
    for key, val in override_raw.items():
        if key in result and isinstance(result[key], dict) and isinstance(val, dict):
            result[key] = _merge(result[key], val)
        else:
            result[key] = val
    return result


def _raw_to_config(raw: dict, source_has_agents: bool) -> Config:
    """Convert a merged raw TOML dict into a ``Config`` instance."""

    # --- agents ---
    a = raw.get("agents", {})

    if source_has_agents and "default" not in a:
        raise ValueError(
            "agents.default is required but missing from the configuration file."
        )

    if "default" not in a:
        # No agents section at all — we cannot build AgentsConfig.
        # Callers that supply a config file must have agents.default.
        # When no config file is given we should NOT raise; we'll use a
        # placeholder.  We handle this by returning a sentinel None and
        # the caller provides a bare Config with no agents.
        raise ValueError(
            "agents.default is required but missing from the configuration."
        )

    default_agent = _parse_agent(a["default"])
    _validate_provider(default_agent)

    agents = AgentsConfig(
        default=default_agent,
        llm_timeout_seconds=int(a.get("llm_timeout_seconds", 0)),
        scaffold_max_tokens=int(a.get("scaffold_max_tokens", 32768)),
        query_max_tokens=int(a.get("query_max_tokens", 8192)),
        workflow_max_tokens=int(a.get("workflow_max_tokens", 16384)),
    )

    for name in ("ingest", "query", "lint", "adversarial", "skill", "workflow"):
        if name in a:
            base_vals = {
                "provider": default_agent.provider,
                "model": default_agent.model,
                "base_url": default_agent.base_url,
                "thinking": default_agent.thinking,
                "effort": default_agent.effort,
                "max_num_ctx": default_agent.max_num_ctx,
            }
            base_vals.update(a[name])
            parsed = _parse_agent(base_vals)
            _validate_provider(parsed)
            setattr(agents, name, parsed)

    # --- cost ---
    c = raw.get("cost", {})
    cost = CostConfig(
        soft_warn_usd=c.get("soft_warn_usd", 0.50),
        hard_gate_usd=c.get("hard_gate_usd", 2.00),
        auto_resolve_confidence_threshold=c.get("auto_resolve_confidence_threshold", 0.85),
    )

    # --- ingest ---
    ig = raw.get("ingest", {})
    ingest = IngestConfig(
        max_pages_per_ingest=ig.get("max_pages_per_ingest", 15),
        chunk_size=ig.get("chunk_size", 1500),
        chunk_overlap=ig.get("chunk_overlap", 150),
        fetch_timeout_seconds=ig.get("fetch_timeout_seconds", 30),
        staging_policy=ig.get("staging_policy", "off"),
        staging_confidence_min=ig.get("staging_confidence_min", "high"),
        max_source_chars=int(ig.get("max_source_chars", 32000)),
        citation_source_lines=int(ig.get("citation_source_lines", 400)),
        citation_max_tokens=int(ig.get("citation_max_tokens", 8192)),
        max_download_bytes=int(ig.get("max_download_bytes", 25 * 1024 * 1024)),
        link_on_promote=bool(ig.get("link_on_promote", True)),
        link_max_per_page=int(ig.get("link_max_per_page", 3)),
    )
    _validate_ingest_staging(ingest.staging_policy, ingest.staging_confidence_min)

    # --- query ---
    q_section = raw.get("query", {})
    query = QueryConfig(
        gap_score_threshold=q_section.get("gap_score_threshold", 2.0),
        context_token_budget=int(q_section.get("context_token_budget", 10000)),
        context_window=int(q_section.get("context_window", 0)),
        context_wiki_pct=int(q_section.get("context_wiki_pct", 60)),
        context_history_pct=int(q_section.get("context_history_pct", 20)),
        context_system_pct=int(q_section.get("context_system_pct", 15)),
        context_index_pct=int(q_section.get("context_index_pct", 5)),
    )

    # --- queue ---
    q = raw.get("queue", {})
    queue = QueueConfig(
        max_parallel_ingest=q.get("max_parallel_ingest", 4),
        max_retries=q.get("max_retries", 3),
        backoff_base_seconds=q.get("backoff_base_seconds", 5),
    )

    # --- logs ---
    lg = raw.get("logs", {})
    logs = LogsConfig(
        level=lg.get("level", "INFO"),
        max_file_mb=lg.get("max_file_mb", 5),
        backup_count=lg.get("backup_count", 5),
    )

    # --- server ---
    sv = raw.get("server", {})
    tls_cert, tls_key = _parse_tls(sv)
    server = ServerConfig(
        host=sv.get("host", "127.0.0.1"),
        port=sv.get("port", 7070),
        reload=sv.get("reload", False),
        job_timeout_seconds=int(sv.get("job_timeout_seconds", 600)),
        client_timeout_seconds=int(sv.get("client_timeout_seconds", 60)),
        client_llm_timeout_seconds=int(sv.get("client_llm_timeout_seconds", 180)),
        client_stream_timeout_seconds=int(sv.get("client_stream_timeout_seconds", 120)),
        allow_external_paths=_parse_server_flag(
            sv, "allow_external_paths", "SYNTHADOC_ALLOW_EXTERNAL_PATHS"),
        allowed_hosts=_parse_allowed_hosts(sv.get("allowed_hosts", [])),
        cors_origins=_parse_cors_origins(sv.get("cors_origins", [])),
        allow_private_urls=_parse_server_flag(
            sv, "allow_private_urls", "SYNTHADOC_ALLOW_PRIVATE_URLS"),
        trust_proxy_env=_parse_server_flag(
            sv, "trust_proxy_env", "SYNTHADOC_TRUST_PROXY_ENV"),
        admin_host=_parse_admin_host(sv.get("admin_host", "127.0.0.1")),
        admin_port=_parse_admin_port(sv.get("admin_port", 0), sv.get("port", 7070)),
        allow_plain_http=_parse_server_flag(
            sv, "allow_plain_http", "SYNTHADOC_ALLOW_PLAIN_HTTP"),
        tls_cert=tls_cert,
        tls_key=tls_key,
    )

    # --- cache ---
    cv = raw.get("cache", {})
    cache = CacheConfig(version=str(cv.get("version", "4")))

    # --- schedule ---
    sched_raw = raw.get("schedule", {})
    jobs_raw = sched_raw.get("jobs", [])
    jobs = [ScheduleJob(op=j["op"], cron=j["cron"]) for j in jobs_raw]
    schedule = ScheduleConfig(jobs=jobs)

    # --- web_search ---
    ws = raw.get("web_search", {})
    web_search = WebSearchConfig(
        provider=ws.get("provider", "tavily"),
        max_results=ws.get("max_results", 20),
    )

    # --- hooks ---
    hooks = raw.get("hooks", {})

    # --- wiki ---
    wk = raw.get("wiki", {})
    wiki = WikiConfig(domain=wk.get("domain", "General"),
                      display_name=str(wk.get("display_name", "") or ""))

    # --- wikis ---
    wikis = raw.get("wikis", {})

    # --- search ---
    sr = raw.get("search", {})
    search = SearchConfig(
        vector=_parse_vector_mode(sr.get("vector", False)),
        vector_top_candidates=int(sr.get("vector_top_candidates", 20)),
    )

    # --- lint ---
    lt = raw.get("lint", {})
    lint = LintConfig(
        adversarial_max_per_page=int(lt.get("adversarial_max_per_page", 3)),
        adversarial_concurrency=int(lt.get("adversarial_concurrency", 8)),
        check_url_availability=bool(lt.get("check_url_availability", False)),
        adversarial_gate_threshold=(
            int(lt["adversarial_gate_threshold"])
            if "adversarial_gate_threshold" in lt else None
        ),
    )
    _validate_lint(lint)

    # --- audit ---
    at = raw.get("audit", {})
    audit = AuditConfig(
        lifecycle_retention_days=int(at.get("lifecycle_retention_days", 0)),
        url_staleness_days=int(at.get("url_staleness_days", 0)),
    )

    # --- chat ---
    ch = raw.get("chat", {})
    chat = ChatConfig(
        conversation_history_turns=int(ch.get("conversation_history_turns", 5)),
        session_retention_days=int(ch.get("session_retention_days", 30)),
        clarify_lookback=int(ch.get("clarify_lookback", 5)),
    )

    # --- security ---
    sec = raw.get("security", {})
    # Distinguish absent key (None) from explicit false
    if "sensitive_scan_enabled" not in sec:
        scan_enabled: bool | None = None
    else:
        scan_enabled = bool(sec["sensitive_scan_enabled"])
    security = SecurityConfig(
        sensitive_scan_enabled=scan_enabled,
        scan_interval_days=int(sec.get("scan_interval_days", 7)),
        custom_patterns=list(sec.get("custom_patterns", [])),
    )

    # --- content_health ---
    hl = raw.get("content_health", {})
    content_health = ContentHealthConfig(
        token_budget=int(hl.get("token_budget", 50_000)),
        thin_section_min_words=int(hl.get("thin_section_min_words", 40)),
    )

    # --- auth ---
    auth = _parse_auth(raw.get("auth", {}))
    if auth.enforce and (problem := admin_port_range_error(server)):
        raise ValueError(problem)

    return Config(
        agents=agents,
        cache=cache,
        cost=cost,
        ingest=ingest,
        query=query,
        queue=queue,
        logs=logs,
        server=server,
        schedule=schedule,
        web_search=web_search,
        wiki=wiki,
        search=search,
        lint=lint,
        audit=audit,
        chat=chat,
        security=security,
        auth=auth,
        content_health=content_health,
        hooks=hooks,
        wikis=wikis,
    )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def _duplicate_key_hint(path: Path, exc: Exception) -> str:
    """Say which key is duplicated, in which section and on which line.

    The TOML error gives only a line number, so read that line and the last ``[section]`` above
    it. The provider-specific advice is kept for ``default`` under ``[agents]``, the usual case.
    """
    key = section = None
    line_no = None
    found = re.search(r"at line (\d+)", str(exc))
    if found:
        line_no = int(found.group(1))
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
            key = lines[line_no - 1].split("=", 1)[0].strip().strip("\"'")
            for earlier in reversed(lines[:line_no - 1]):
                head = earlier.strip()
                if head.startswith("[") and not head.startswith("[["):
                    section = head.strip("[] \t").split("#")[0].strip("[] ")
                    break
        except (OSError, IndexError, UnicodeDecodeError):
            key = section = None
    if key == "default" and section == "agents":
        return ("Only one 'default' line may be active under [agents] at a time.\n"
                "Comment out all but one provider and restart the server.\n"
                f"(TOML error: {exc})")
    if key and section:
        return (f"The key '{key}' appears more than once under [{section}] (line {line_no}). "
                f"A new wiki already has a '{key}' line there: fill it in instead of adding a "
                f"second one, then restart the server.\n(TOML error: {exc})")
    return f"A key appears more than once in the file. Keep one of them.\n(TOML error: {exc})"


def load_config(
    global_config: Optional[Path] = None,
    project_config: Optional[Path] = None,
) -> Config:
    """Load and merge configuration.

    Resolution order (later wins):
      1. Built-in defaults
      2. *global_config* file (if provided and exists)
      3. *project_config* file (if provided and exists)

    Parameters
    ----------
    global_config:
        Path to the global TOML config file.
    project_config:
        Path to the project-level TOML config file.

    Raises
    ------
    ValueError
        If a provided config file has an [agents] section without a *default*
        entry, or if any agent specifies an unknown provider.
    """
    raw: dict = {}

    # Track whether any loaded file actually contains an [agents] section,
    # so we know whether to enforce the agents.default requirement.
    any_file_loaded = False

    if global_config is not None and Path(global_config).exists():
        with open(global_config, "rb") as fh:
            global_raw = tomllib.load(fh)
        raw = _merge(raw, global_raw)
        any_file_loaded = True

    if project_config is not None and Path(project_config).exists():
        try:
            with open(project_config, "rb") as fh:
                project_raw = tomllib.load(fh)
        except tomllib.TOMLDecodeError as exc:
            from synthadoc.errors import ConfigError, CFG_DUPLICATE_KEY, CFG_INVALID_TOML
            msg = str(exc)
            if "cannot overwrite" in msg.lower():
                raise ConfigError(
                    CFG_DUPLICATE_KEY,
                    f"Duplicate key in {project_config}.",
                    _duplicate_key_hint(Path(project_config), exc),
                ) from exc
            raise ConfigError(
                CFG_INVALID_TOML,
                f"Invalid TOML in {project_config}: {exc}",
            ) from exc
        raw = _merge(raw, project_raw)
        any_file_loaded = True

    # If no config files were loaded, return a bare Config with defaults only
    # (no agents section required).
    if not any_file_loaded:
        return Config(
            agents=AgentsConfig(default=AgentConfig(provider="gemini", model="gemini-2.5-flash-lite")),
            web_search=WebSearchConfig(),
            search=SearchConfig(),
        )

    # An [agents] section was written (by either file) but every "default ="
    # line under it is commented out. Almost certainly the user forgot to
    # activate a choice, not a "no agents needed" file — that case is
    # "agents" not in raw at all (e.g. a project_config with only [wikis]),
    # handled by the silent default just below. Silently falling back to
    # gemini here would start the server on a provider the user never
    # chose and never see why, so this must be a loud, specific error.
    #
    # Checked before the global_config check just below: both can trigger on
    # "agents present, default missing" when global_config is supplied, and
    # this one gives the more useful error (real file path + remediation
    # hint) — it must run first or the generic ValueError below always wins
    # and this never fires for that overlapping case.
    if "agents" in raw and "default" not in raw["agents"]:
        from synthadoc.errors import ConfigError, CFG_NO_PROVIDER, _short_wiki_path
        source = project_config if (project_config is not None and Path(project_config).exists()) \
            else global_config
        where = f" in {_short_wiki_path(source)}" if source else ""
        raise ConfigError(
            CFG_NO_PROVIDER,
            f"No LLM provider is configured{where} — every 'default =' line "
            f"under [agents] is commented out.",
            "Uncomment exactly one 'default = { provider = ..., model = ... }' "
            "line under [agents] and restart the server.",
        )

    # A global_config was provided — it must define agents.default. Only
    # reached now for the remaining case the check above doesn't cover: no
    # [agents] section at all (not merely a commented-out default).
    if global_config is not None and Path(global_config).exists():
        a = raw.get("agents", {})
        if "default" not in a:
            raise ValueError(
                "agents.default is required but missing from the configuration."
            )

    # If agents section is absent (e.g. project_config with only [wikis]),
    # inject built-in defaults so the rest of the build succeeds.
    if "agents" not in raw or "default" not in raw.get("agents", {}):
        raw.setdefault("agents", {})["default"] = {
            "provider": "gemini",
            "model": "gemini-2.5-flash-lite",
        }

    cfg = _raw_to_config(raw, source_has_agents=True)
    # project_config is the wiki-specific file (<wiki>/.synthadoc/config.toml
    # at every call site in this codebase) and is where [agents] normally
    # lives, so prefer it over global_config for error messages that point
    # the user at "the config file" to go edit.
    if project_config is not None and Path(project_config).exists():
        cfg.config_path = Path(project_config)
    elif global_config is not None and Path(global_config).exists():
        cfg.config_path = Path(global_config)
    return cfg
