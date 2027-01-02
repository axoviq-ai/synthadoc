# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
from pathlib import Path

from synthadoc.core.purpose import SESSION_TRANSCRIPTS_LINE

_AGENT_INSTRUCTION_BODY = """\
This wiki is managed by [Synthadoc](https://github.com/axoviq-ai/synthadoc).
It covers: **{domain}**.

## Domain Guidelines
{guidelines}

## Quick Reference

| Action | Command |
|---|---|
| Start server | `synthadoc serve -w <wiki>` |
| Check status | `synthadoc status -w <wiki>` |
| Ingest a file | `synthadoc ingest raw_sources/report.pdf -w <wiki>` |
| Ingest a URL | `synthadoc ingest https://example.com/article -w <wiki>` |
| Query | `synthadoc query "your question" -w <wiki>` |
| Run lint | `synthadoc lint run -w <wiki>` |
| View lint report | `synthadoc lint report -w <wiki>` |
| Export (LLM text) | `synthadoc export -f llms-full.txt -w <wiki>` |
| Export (JSON) | `synthadoc export -f json -w <wiki>` |
| Export (OKF bundle) | `synthadoc export -f okf -o ./export-dir -w <wiki>` |

Replace `<wiki>` with your wiki name (the directory name, not the domain).

## Server

The Synthadoc server must be running before any ingest, query, or lint operation.
Default address: `http://127.0.0.1:{port}` (`https://127.0.0.1:{port}` when `[server] tls_cert` is set in `.synthadoc/config.toml`; the CLI works that out itself, so use the same commands)

```bash
synthadoc serve -w <wiki>       # start (keep this terminal open)
synthadoc serve -w <wiki> -b    # start in background (logs go to wiki log file)
synthadoc status -w <wiki>      # verify it is running — shows active wiki and port
```

## Ingest

Source is a positional argument. Supported sources: local files (md, pdf, docx, pptx,
xlsx, csv, txt, png/jpg/webp), web URLs, YouTube video URLs, and agent session files (.jsonl).

```bash
# Local file
synthadoc ingest raw_sources/report.pdf -w <wiki>

# Web URL
synthadoc ingest https://example.com/article -w <wiki>

# YouTube video (transcript extracted automatically)
synthadoc ingest "https://www.youtube.com/watch?v=<id>" -w <wiki>

# Agent session history (Claude Code, Codex CLI, Cursor .jsonl files)
synthadoc ingest ~/.claude/projects/<hash>/<session>.jsonl -w <wiki>

# Ingest all files in a directory
synthadoc ingest raw_sources/ --batch -w <wiki>

# Re-ingest with a larger source window (when lint reports truncated sources)
synthadoc ingest raw_sources/report.pdf --force --max-source-chars 64000 -w <wiki>

# Analyse source without writing to wiki (dry-run)
synthadoc ingest raw_sources/report.pdf --analyse-only -w <wiki>
```

## Query

Streaming output is on by default. Use `--no-stream` for scripts or pipes.

```bash
synthadoc query "your question here" -w <wiki>          # streaming (default)
synthadoc query "your question here" --no-stream -w <wiki>   # blocking, pipe-safe
synthadoc query "your question here" --save -w <wiki>   # save answer as a wiki page
```

Answers include `^[source:line]` citation markers. Use only wiki content — do not
supplement with outside knowledge unless the wiki explicitly says it does not cover the topic.

## Lint

Run after major ingests or weekly to keep the wiki healthy:

```bash
synthadoc lint run -w <wiki>       # run a full lint pass (server must be running)
synthadoc lint report -w <wiki>    # show the latest report without running a new pass
```

Checks: orphan pages, dangling links, truncated sources, contradictions, adversarial
review, citation accuracy. Automatically archives pages whose source files have been deleted.
After archiving, cascade cleanup removes all `[[slug]]` links pointing to the archived page.

## Staging / Candidates

When staging is enabled (`synthadoc staging policy all` or `threshold`), newly ingested pages
land in `wiki/candidates/` as drafts instead of going straight to `wiki/`. Review and act on
them before they appear in query results.

```bash
synthadoc staging policy              # show current policy (off | all | threshold)
synthadoc candidates list -w <wiki>   # list pages awaiting review
synthadoc candidates promote <slug> -w <wiki>   # accept — moves page to wiki/
synthadoc candidates discard <slug> -w <wiki>   # reject — deletes the candidate
```

If an ingest seems to have produced no page, check `synthadoc candidates list` — the page may
be waiting in the staging queue.

## Lifecycle

Slug is a positional argument. `--reason` is required for all transitions.

```bash
synthadoc lifecycle activate <slug> --reason "reviewed and verified" -w <wiki>
# draft → active

synthadoc lifecycle archive <slug> --reason "superseded by newer source" -w <wiki>
# active → archived (cascade cleanup removes all [[slug]] links)

synthadoc lifecycle archive <slug> --reason "replaced by v2" --superseded-by <replacement-slug> -w <wiki>
# optionally record the replacement page; stored on the page itself (not yet surfaced in OKF exports)

synthadoc lifecycle restore <slug> --reason "re-opening for update" -w <wiki>
# archived → draft (ready for re-ingest and re-activation)

synthadoc lifecycle log -w <wiki>
# full audit trail of all lifecycle events

synthadoc lifecycle history <slug> -w <wiki>
# list content snapshots for a page (captured at each state transition)

synthadoc lifecycle history <slug> --index N --show-content -w <wiki>
# view the full page body at snapshot N (1 = newest); pipe to a file to recover it

synthadoc lifecycle rollback <slug> --index N --reason "<reason>" -w <wiki>
# restore the page body to snapshot N; state is unchanged; the rollback is itself auditable
```

## Export

Server does **not** need to be running for export. Output defaults to stdout; use `-o`
to write to a file or directory.

```bash
# Plain text for LLM context windows (active pages only)
synthadoc export -f llms.txt -w <wiki>

# Full text with frontmatter included
synthadoc export -f llms-full.txt -o wiki-export.txt -w <wiki>

# Graph structure (import into Gephi, yEd, etc.)
synthadoc export -f graphml -o wiki-graph.graphml -w <wiki>

# JSON with full provenance and lifecycle metadata
synthadoc export -f json -o wiki-export.json -w <wiki>

# OKF bundle (Open Knowledge Format — interoperable with other tools)
synthadoc export -f okf -o ./okf-export/ -w <wiki>

# Export only active pages
synthadoc export -f llms-full.txt --status active -w <wiki>

# Export only pages in a named context pack
synthadoc export -f json --context-pack "Q3 Review" -w <wiki>
```

## Page Schema

Every wiki page has YAML frontmatter:

```yaml
title: "Page Title"
status: active        # draft | active | stale | archived
confidence: high      # high | medium | low
type: concept         # concept | person | event | technology | organization | place
sources:
  - file: raw_sources/report.pdf
    hash: <sha256>
    ingested: "2026-07-15"
```

Cross-link related pages with `[[slug]]` syntax. Slugs are kebab-case filenames without `.md`.

## MCP Tools

When Synthadoc is connected as an MCP server the following tools are available:

| Tool | Purpose |
|---|---|
| `synthadoc_query` | Ask a question; returns a cited answer |
| `synthadoc_ingest` | Add a source document or URL |
| `synthadoc_search` | Full-text search across wiki pages |
| `synthadoc_context` | Build a context pack for a topic |
| `synthadoc_write` | Create or update a page directly |
| `synthadoc_lifecycle` | Transition a page's lifecycle state |
| `synthadoc_lint_run` | Run a lint pass |
| `synthadoc_lint_report` | Retrieve the latest lint report |
| `synthadoc_jobs` | List recent jobs and their status |
| `synthadoc_status` | Check server and wiki status |
| `synthadoc_export` | Export wiki in various formats |
| `synthadoc_graph` | Retrieve the knowledge graph |
"""

_DEFAULT_GUIDELINES = """\
- Summarize key claims and findings from each source
- Cross-link related concepts using [[page-name]] wikilink syntax
- Maintain consistent terminology across pages
- Flag contradictions between sources with ⚠ markers\
"""

_AGENTS_MD = "# AGENTS.md — {domain} Wiki\n\n" + _AGENT_INSTRUCTION_BODY
_CLAUDE_MD = "# CLAUDE.md — {domain} Wiki\n\n" + _AGENT_INSTRUCTION_BODY
_GEMINI_MD = "# GEMINI.md — {domain} Wiki\n\n" + _AGENT_INSTRUCTION_BODY

def _toml_escape(value: str) -> str:
    """Escape a value for use inside a TOML basic string."""
    return value.replace("\\", "\\\\").replace('"', '\\"')


_CONFIG_TOML = """\
# Synthadoc settings for this wiki. Restart the server after changing them.
# Lines starting with "#" are explanations or examples. Delete the "#" to use an example.
# Guide: https://github.com/axoviq-ai/synthadoc/blob/main/docs/user-quick-start-guide.md#appendix-e--configuration

[wiki]
# Subject of this wiki.
domain = "{domain}"

# Name shown in the Web UI sidebar. SYNTHADOC_WIKI_NAME overrides it.
display_name = "{display_name}"

[server]
# Port the server listens on. Give each running wiki its own.
port = {port}

# Address to listen on. "0.0.0.0" opens the wiki to your network: turn on
# [auth] enforce first, or it has no sign-in.
host = "127.0.0.1"

# Names a reverse proxy serves this wiki under, e.g. ["wiki.example.com"].
allowed_hosts = []

# Serve HTTPS from this server: absolute paths to a certificate (chain) and its key (no
# passphrase), set together. Needs [auth] enforce = true. Restart after renewing.
tls_cert = ""
tls_key = ""

# With [auth] enforce = true the server also listens on a loopback-only admin port, which
# the CLI uses on this machine. 0 means the main port + 10000.
admin_host = "127.0.0.1"
admin_port = 0

# Accept sign-in over plain HTTP from another machine (a proxy in another container, say).
# The session cookie is then not marked Secure. Leave off when you can use HTTPS.
allow_plain_http = false

# Web pages that may call this server from a browser, besides the Obsidian plugin and the
# server's own address. Full origins, e.g. ["http://localhost:5173"].
cors_origins = []

# Allow ingesting files outside the wiki folder. Only for a server no one else can reach.
allow_external_paths = false

# Allow URL ingest to reach private and local addresses, such as an intranet wiki.
allow_private_urls = false

# Use the HTTP(S)_PROXY environment variables when fetching URLs.
trust_proxy_env = false

# Seconds one background job may run before it is stopped.
job_timeout_seconds = 600

# Seconds the CLI waits for the server. Raise these for slow or local models.
# Quick requests, such as status:
client_timeout_seconds = 60
# Requests that call the model:
client_llm_timeout_seconds = 180
# Streaming answers:
client_stream_timeout_seconds = 120

[agents]
# The model used for every task. To switch, replace the active line with one below,
# and set that provider's API key (such as GEMINI_API_KEY) in your environment.
default = {{ provider = "gemini", model = "gemini-2.5-flash-lite" }}
# default = {{ provider = "anthropic", model = "claude-haiku-5-5" }}
# default = {{ provider = "anthropic", model = "claude-sonnet-5-5", effort = "low" }}
# default = {{ provider = "minimax", model = "MiniMax-M3", thinking = "disabled" }}
# default = {{ provider = "deepseek", model = "deepseek-flash", thinking = "disabled" }}
# default = {{ provider = "qwen", model = "qwen3.8-flash", thinking = "disabled" }}
# default = {{ provider = "kimi", model = "kimi-k3", thinking = "disabled" }}
# Local model, needs a GPU:
# default = {{ provider = "ollama", model = "qwen3.5:4b", thinking = "disabled" }}
# No API key, uses your coding tool's sign-in:
# default = {{ provider = "claude-code" }}
# default = {{ provider = "opencode", model = "opencode/big-pickle" }}

# A different model for one task: ingest, query, lint, adversarial, skill or workflow.
# lint = {{ provider = "anthropic", model = "claude-haiku-5-5" }}

# Seconds allowed for one model call. 0 = no limit from Synthadoc.
# Set e.g. 90 to fail fast when a model hangs.
llm_timeout_seconds = 0

# Output tokens for the planning step of ingest. Raise on "unparseable scaffold JSON".
scaffold_max_tokens = 32768

# Output tokens for an answer. Raise if answers are cut off.
query_max_tokens = 8192

# Output tokens for maintenance workflows. Raise on "response truncated".
workflow_max_tokens = 16384

[ingest]
# Most existing pages considered when a new source is merged into the wiki.
max_pages_per_ingest = 15

# Characters read from one source before the rest is cut off (about 8,000 tokens).
max_source_chars = 32000

# Review new pages before they join the wiki: "off", "all" or "threshold". For a shared
# wiki, "threshold" with "medium" below holds only low-confidence pages for review.
staging_policy = "off"

# With "threshold": the lowest confidence that skips review: "high", "medium" or "low".
staging_confidence_min = "high"

# Source lines the model sees when adding citations. Raise on "out_of_range" lint errors.
citation_source_lines = 400

# Output tokens for adding citations. Raise it together with the setting above.
citation_max_tokens = 8192

# Seconds to wait when fetching a URL.
fetch_timeout_seconds = 30

# Largest URL download in bytes (25 MiB).
max_download_bytes = 26214400

# After promoting staged pages, link each one to related pages (no model call).
link_on_promote = true

# Most links added to each promoted page.
link_max_per_page = 3

[query]
# Search score below which a knowledge gap is reported. Lower means fewer reports.
gap_score_threshold = 2.0

# Default size, in tokens, of a context pack.
context_token_budget = 10000

# Context window of your model in tokens. 0 = detect from the model name.
context_window = 0

# Percent of that window for wiki pages, chat history, purpose.md and the index.
# Together at most 100.
context_wiki_pct = 60
context_history_pct = 20
context_system_pct = 15
context_index_pct = 5

[search]
# Semantic search: "auto" uses it when installed (Docker has it), true, or false.
vector = "auto"

# Pages taken from keyword and from semantic search before they are combined.
vector_top_candidates = 20

[lint]
# Most concerns the adversarial review reports per page.
adversarial_max_per_page = 3

# Pages reviewed at the same time. Lower to 2-4 on rate-limited plans.
adversarial_concurrency = 8

# Hold a page for review when it has this many concerns. At most the first setting.
# Delete the line to turn this off.
adversarial_gate_threshold = 2

# Also check that URL sources still exist. Adds network requests.
check_url_availability = false

[content_health]
# Sections with fewer words are reported as short. Lower it for glossary-style wikis.
thin_section_min_words = 40

[chat]
# Earlier turns remembered within a conversation. 0 = none.
conversation_history_turns = 5

# Days before an inactive chat session is deleted.
session_retention_days = 30

# How many replies back to look for a question you have not answered yet.
clarify_lookback = 5

[cost]
# Warn when an operation costs more than this, in US dollars.
soft_warn_usd = 0.50

# Stop an operation estimated to cost more than this.
hard_gate_usd = 2.00

[queue]
# Times a failed job is tried again.
max_retries = 3

# First wait between tries, in seconds. It doubles each time.
backoff_base_seconds = 5

[web_search]
# Results fetched for each web search. Needs TAVILY_API_KEY.
max_results = 20

[audit]
# Days of page lifecycle history to keep. 0 = keep everything.
lifecycle_retention_days = 0

# Mark pages from URLs as stale this many days after ingest. 0 = never.
url_staleness_days = 0

[logs]
# Detail shown in the server's terminal: "DEBUG", "INFO", "WARNING" or "ERROR".
level = "INFO"

# Size of .synthadoc/logs/synthadoc.log before a new file starts, in MB.
max_file_mb = 5

# Old log files kept.
backup_count = 5

[auth]
# Require sign-in or an API key on every request. Off keeps the wiki as before. Before
# turning it on, create a user (docs/auth-handbook.md); change it with the server stopped.
enforce = false

# What a new password must satisfy: "length" (12+ characters, not common), or "complexity"
# (also upper, lower, digit and symbol).
password_rules = "length"

# A sensitive wiki refuses cross-wiki reads unless the caller's wiki id is listed below.
sensitive = false
cross_wiki_allow = []

[security]
# Scan pages for keys, emails, card numbers and similar, and replace them with [REDACTED].
sensitive_scan_enabled = true

# Days between scans.
scan_interval_days = 7

# Your own patterns:
# [[security.custom_patterns]]
# name = "internal_token"
# pattern = "INTERNAL-[A-Z0-9]{{16}}"
# flags = ""
"""

_GITIGNORE = ".synthadoc/\n__pycache__/\n*.pyc\n.env\n"

_PURPOSE_MD = (
    "# Wiki Purpose\n\n"
    "This wiki covers: {domain}.\n\n"
    "Include: topics directly related to {domain}.\n"
    + SESSION_TRANSCRIPTS_LINE + "\n"
    "Exclude: unrelated domains. When in doubt, ingest and review.\n"
)

_DASHBOARD_MD = """\
---
title: Dashboard
tags: [dashboard]
status: active
confidence: high
created: '{created}'
sources: []
---

# {domain} — Dashboard

> Requires the **Dataview** community plugin (Settings → Community plugins → Browse → "Dataview").

---

## Contradicted pages — need review

```dataview
TABLE dateformat(created, "MMM dd, yyyy HH:mm:ss") AS "Created", status, confidence
FROM "wiki"
WHERE status = "contradicted"
SORT created DESC
```

*These pages were flagged during ingest as conflicting with a newer source.
Open each one, resolve the conflict, then change `status` to `active`.*

---

## Orphan pages — no inbound links

```dataview
TABLE dateformat(created, "MMM dd, yyyy HH:mm:ss") AS "Created", status
FROM "wiki"
WHERE orphan = true
SORT created DESC
```

*These pages exist but nothing links to them.
Orphan status is set by `synthadoc lint run` — run it first to populate this list.
Add `[[page-name]]` to a related content page to integrate it into the graph.*

---

## Recently added

```dataview
TABLE dateformat(created, "MMM dd, yyyy HH:mm:ss") AS "Added", status, confidence
FROM "wiki"
WHERE file.name != "index" AND file.name != "dashboard" AND file.name != "purpose"
SORT created DESC
LIMIT 10
```

---

## Recently updated

```dataview
TABLE dateformat(date(updated), "MMM dd, yyyy HH:mm:ss") AS "Updated", status, confidence
FROM "wiki"
WHERE updated
  AND file.name != "index" AND file.name != "dashboard" AND file.name != "purpose"
SORT date(updated) DESC
LIMIT 10
```

*Pages that have been re-ingested with new source material since their initial creation.*

---

## Recently archived

```dataview
TABLE dateformat(file.mtime, "MMM dd, yyyy HH:mm:ss") AS "Archived", confidence
FROM "wiki"
WHERE status = "archived"
SORT file.mtime DESC
LIMIT 10
```

*Pages retired from active use. To restore a page, change `status` back to `active`.*
"""


def init_wiki(root: Path, domain: str = "General", port: int = 7070) -> None:
    from datetime import date
    (root / "wiki").mkdir(parents=True, exist_ok=True)
    (root / "raw_sources").mkdir(exist_ok=True)
    (root / "hooks").mkdir(exist_ok=True)
    (root / ".synthadoc" / "logs").mkdir(parents=True, exist_ok=True)
    (root / ".obsidian").mkdir(exist_ok=True)
    (root / ".obsidian" / "app.json").write_text(
        '{\n  "userIgnoreFilters": [\n    "raw_sources"\n  ]\n}\n',
        encoding="utf-8", newline="\n")
    _skill_file_kwargs = dict(domain=domain, guidelines=_DEFAULT_GUIDELINES, port=port)
    (root / "AGENTS.md").write_text(
        _AGENTS_MD.format(**_skill_file_kwargs), encoding="utf-8", newline="\n")
    (root / "CLAUDE.md").write_text(
        _CLAUDE_MD.format(**_skill_file_kwargs), encoding="utf-8", newline="\n")
    (root / "GEMINI.md").write_text(
        _GEMINI_MD.format(**_skill_file_kwargs), encoding="utf-8", newline="\n")
    (root / "wiki" / "index.md").write_text(
        "# Index\n\n", encoding="utf-8", newline="\n")
    (root / "wiki" / "purpose.md").write_text(
        _PURPOSE_MD.format(domain=domain), encoding="utf-8", newline="\n")
    (root / "wiki" / "dashboard.md").write_text(
        _DASHBOARD_MD.format(domain=domain, created=date.today().isoformat()),
        encoding="utf-8", newline="\n")
    (root / "log.md").write_text(
        "# Activity Log\n\n", encoding="utf-8", newline="\n")
    (root / ".synthadoc" / "config.toml").write_text(
        _CONFIG_TOML.format(domain=domain, port=port,
                            display_name=_toml_escape(root.name)),
        encoding="utf-8", newline="\n")
    (root / ".gitignore").write_text(_GITIGNORE, encoding="utf-8", newline="\n")
