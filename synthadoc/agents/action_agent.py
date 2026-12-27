# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncGenerator, Optional

from synthadoc.auth.path_view import hide_server_paths
from synthadoc.security.redact import redact_text
from synthadoc.auth.scope_map import FORCE_NEEDS_OPERATE, action_scope, workflow_scope
from synthadoc.agents.chat_schedule import NOT_SCHEDULED, is_chat_schedulable
from synthadoc.agents._base import BaseAgent
from synthadoc.utils import load_yaml, split_frontmatter
from synthadoc.agents.hint_engine import HintEngine
from synthadoc.agents.workflows._base import AgenticWorkflow
from synthadoc.agents.workflows._registry import ROUTED_WORKFLOWS
from synthadoc.core.queue import QueueFull
from synthadoc.providers.base import LLMProvider, Message
from synthadoc.storage.wiki import LifecycleState
from synthadoc.utils import fmt_ts

_MSG_QUEUE_FULL = "Queue is full — too many pending jobs for this caller. Retry later."

logger = logging.getLogger(__name__)

# ── lifecycle constants ───────────────────────────────────────────────────────
# Defined at module level so _do_lifecycle() doesn't rebuild them on every call.

_TO_STATE: dict[str, LifecycleState] = {
    "lifecycle_activate": LifecycleState.ACTIVE,
    "lifecycle_archive":  LifecycleState.ARCHIVED,
    "lifecycle_restore":  LifecycleState.DRAFT,
} # type: ignore
_SOURCE_STATES: dict[str, list[LifecycleState]] = {
    "lifecycle_activate": [LifecycleState.DRAFT],
    "lifecycle_archive":  [LifecycleState.ACTIVE, LifecycleState.STALE,
                           LifecycleState.DRAFT, LifecycleState.CONTRADICTED],
    "lifecycle_restore":  [LifecycleState.ARCHIVED],
} # type: ignore
_VERB: dict[str, str] = {
    "lifecycle_activate": "activate",
    "lifecycle_archive":  "archive",
    "lifecycle_restore":  "restore",
}
_MAX_CLARIFY_CANDIDATES = 15

# Fast-path regex: "re-ingest the <slug> page" → always orchestrate without LLM extraction.
# Requires "the" to avoid false positives like "what does re-ingest mean?".
# The web UI chip always emits "Re-ingest the {slug} page"; live tests use the same form.
_SLUG_REINGEST_RE = re.compile(
    r"\b(?:re[\-\s]?ingest|reingest)\s+the\s+"
    r"(?!stale\b|all\b)"
    r"[a-z0-9][a-z0-9\-_]{2,}"
    r"(?:\s+page)?\b",
    re.IGNORECASE,
)

# Union of every routed workflow's MATCH_RE pattern, built at import time so
# _ACTION_RE automatically covers any workflow added to ROUTED_WORKFLOWS.
_ROUTED_PAT = "|".join(
    wf.MATCH_RE.pattern
    for wf in ROUTED_WORKFLOWS
    if wf.MATCH_RE is not None
)

# Offered after a workflow ran out of tokens, under the advice to raise the limit.
TOKEN_LIMIT_HINTS = ("Run lint and report", "Run orphan resolver")


def routed_workflow_name(text: str) -> str | None:
    """The workflow chat runs for *text* without asking the model, or ``None``."""
    for wf_cls in ROUTED_WORKFLOWS:
        if wf_cls.MATCH_RE and wf_cls.MATCH_RE.search(text):
            return wf_cls.NAME
    return "ingest-lint" if _SLUG_REINGEST_RE.search(text) else None


_SCHEDULE_CRON_PROMPT = (
    "What schedule should this run on? (e.g. 'every night at 9 PM', 'daily at 6 AM')"
)

_MSG_LINT_ALL_CLEAR = (
    "All clear — no contradictions, orphan pages, or adversarial warnings."
)
_MSG_NO_LIFECYCLE_DATA = (
    "No lifecycle data yet. Run `synthadoc lint run` to initialise lifecycle states."
)
_TRUE_WORDS = frozenset({"true", "yes", "y", "1", "on"})


def _flag(value) -> bool:
    """A yes/no option from the model's JSON. ``bool("false")`` is True, so text is read by
    what it says: only a real yes counts, and anything unclear is no."""
    if isinstance(value, str):
        return value.strip().lower() in _TRUE_WORDS
    return value is True or (isinstance(value, int) and value == 1)


_MSG_NO_INGEST_SOURCE = "Paste the URL or file path to ingest."
# With sign-in enforced, chat is used from a browser, whose files the server cannot see.
_MSG_NO_INGEST_URL = "Paste the URL to ingest."
_MSG_NO_LOCAL_PATH = ("Chat ingests URLs only. To add a file, put it in the wiki's raw "
                      "sources folder and ingest it from the CLI or the Obsidian plugin.")
_INGEST_PREFILL = "ingest "
# A refresh is safe (it only stages) and a force is not (it writes live), so the user's own
# words decide both; the model alone can never turn one request into the other.
# Tested on one word at a time: a pattern with \S* around it is quadratic on a long word
# (CodeQL py/polynomial-redos).
_ADDRESS_OR_FILE_RE = re.compile(r"/|\\|\.\w")
_FORCE_WORD_RE = re.compile(r"(?<![\w-])(?:--)?forced?(?![\w-])", re.IGNORECASE)
_REFRESH_WORD_RE = re.compile(r"(?<![\w-])(?:--)?refresh(?![\w-])", re.IGNORECASE)
_MSG_REFRESH_OR_FORCE = (
    "Nothing was started. Say one of these:\n\n"
    "- `refresh <url>`: update the pages built from a web page that changed. The new "
    "version waits in Review.\n"
    "- `force ingest <url>`: ingest again and write to the live wiki at once, with no "
    "review (operator role)."
)


def _ordered(question: str, params: dict) -> dict:
    """*params* with force and refresh taken from what the user typed."""
    words = " ".join(w for w in question.split() if not _ADDRESS_OR_FILE_RE.search(w))
    return {**params,
            "force": _flag(params.get("force")) and bool(_FORCE_WORD_RE.search(words)),
            "refresh": bool(_REFRESH_WORD_RE.search(words))}
_JOB_KINDS = frozenset({"ingest", "lint", "scaffold"})
_MSG_NO_SCHEDULE_PARAMS = (
    "Could not parse the schedule — please provide the command and time."
)
_MSG_NO_SCHEDULE_HISTORY = (
    "No scheduled run history yet — jobs will appear here after their first run."
)
_MSG_NO_LIFECYCLE_CANDIDATES = "No page slug provided and no eligible pages found."

_STATE_FILTER_MAP: dict[str, LifecycleState] = {
    "draft":        LifecycleState.DRAFT,
    "active":       LifecycleState.ACTIVE,
    "stale":        LifecycleState.STALE,
    "contradicted": LifecycleState.CONTRADICTED,
    "archived":     LifecycleState.ARCHIVED,
} # type: ignore

_ALLOWED: set[tuple[LifecycleState, LifecycleState]] = {
    (LifecycleState.DRAFT,        LifecycleState.ACTIVE),
    (LifecycleState.DRAFT,        LifecycleState.ARCHIVED),
    (LifecycleState.ACTIVE,       LifecycleState.ARCHIVED),
    (LifecycleState.ACTIVE,       LifecycleState.STALE),
    (LifecycleState.CONTRADICTED, LifecycleState.ARCHIVED),
    (LifecycleState.STALE,        LifecycleState.DRAFT),
    (LifecycleState.STALE,        LifecycleState.ARCHIVED),
    (LifecycleState.ARCHIVED,     LifecycleState.DRAFT),
} # type: ignore

# ── action detection ───────────────────────────────────────────────────────────

# Prefix written into the stored assistant message for every clarify turn so
# detect() can recognise a chip-reply in the very next turn without a regex match.
CLARIFY_STORE_PREFIX = "[clarify] "

_REPEAT_RE = re.compile(
    r"^(run|do|execute|try)\s+(it\s+)?(again|once\s+more)\b"
    r"|^(repeat|redo)\b"
    r"|\bagain\b$"
    r"|^(run|do)\s+that\b",
    re.IGNORECASE,
)

# Short affirmatives that mean "yes, do what you just asked" in a multi-turn
# workflow session — matched only when recent history contains a RERUN_HINT.
# No \s+/\s* quantifiers here: two of them flanking a failing alternation
# caused O(n^2) backtracking on a long run of whitespace with no match
# (CodeQL py/polynomial-redos; a chat message is attacker-controlled input).
# _is_affirmative() normalizes whitespace to single spaces before matching.
_AFFIRMATIVE_RE = re.compile(
    r"^(?:yes|yeah|yep|yup|sure|ok|okay|continue|proceed|go ahead|do it|"
    r"sounds good|let(?:'s| us) (?:do it|continue|proceed)|"
    r"yes (?:please|continue|proceed|do it))[.!]?$",
    re.IGNORECASE,
)
_WHITESPACE_RE = re.compile(r"\s+")


def _is_affirmative(question: str) -> bool:
    """True if *question* is a short affirmative reply ("yes", "go ahead", ...)."""
    return bool(_AFFIRMATIVE_RE.match(_WHITESPACE_RE.sub(" ", question).strip()))

def _find_rerun_hint_in_history(
    history: list[dict],
) -> "tuple[type, str] | None":
    """Scan the most recent assistant message in *history* for a workflow RERUN_HINT.

    Returns ``(workflow_class, hint_text)`` when found, else ``None``.
    Checks only the most recent assistant message within the last 8 entries.
    """
    for msg in reversed(history[-8:]):
        if msg.get("role") == "assistant":
            content_lower = msg.get("content", "").lower()
            for wf_cls in ROUTED_WORKFLOWS:
                hint = getattr(wf_cls, "RERUN_HINT", None)
                if hint and hint.lower() in content_lower:
                    return wf_cls, hint
            break
    return None


def _format_workflow_error(exc: Exception, workflow_max_tokens: int) -> str:
    """Return a user-visible error message for a workflow loop exception.

    Distinguishes a ``workflow_max_tokens`` misconfiguration (the requested
    token budget exceeds the model's hard limit) from any other provider error,
    giving the user a concrete fix in the former case.
    """
    exc_str = str(exc)
    if "max tokens" in exc_str.lower() or "max_tokens" in exc_str.lower():
        return (
            f"⚠ The workflow could not start because `workflow_max_tokens` "
            f"({workflow_max_tokens:,}) exceeds this model's limit.\n\n"
            f"**Fix:** lower `workflow_max_tokens` in `[agents]` of your "
            f"`config.toml` to a value the model accepts, then re-run:\n\n"
            f"```toml\n[agents]\nworkflow_max_tokens = 131072\n```"
        )
    return f"⚠ The workflow encountered an unexpected error: {exc_str}"


_ACTION_RE = re.compile(
    r"^(please\s+)?(run|execute|start|trigger|perform)\b.{0,50}\b(lint|ingest|scaffold)\b"
    # "can/could you (please) run lint …"
    r"|^(can|could|would)\s+(you\s+)?(please\s+)?(run|execute|start|trigger|perform)\b.{0,50}\b(lint|ingest|scaffold)\b"
    # "auto-resolve" / "auto resolve" in any context → lint action
    r"|\bauto.?resolv\b"
    # "resolve contradiction(s)" / "resolve the contradicted page"
    r"|\bresolv\w*.{0,50}\bcontradict"
    # "fix/clear contradictions"
    r"|\b(fix|clear)\b.{0,40}\bcontradict"
    r"|(?<![a-zA-Z-])ingest\s+\S"
    r"|\brefresh\b.{0,60}https?://"
    r"|\b(rebuild|regenerate)\b.{0,20}\bscaffold\b"
    # Any mention of scheduling routes here — a false positive just falls through to
    # normal Q&A when extraction returns action="none" (see query_agent.py), so this
    # is deliberately broad: the code-level check in chat_schedule.py (not this regex
    # or the extraction prompt) is what decides whether a request may be scheduled.
    # sch\w*dul\w* (not schedul\w*) so a one-letter typo like "schdule" still matches —
    # a live test found "schdule list" falling through to Q&A, which then fabricated a
    # stale schedule table from conversation history instead of routing correctly.
    r"|\bsch\w*dul\w*\b"
    r"|\bschedule\s+(add|a|an|daily|weekly|hourly|every|at)\b"
    r"|\b(add|create|register)\b.{0,80}\bschedul"
    r"|\b(list|show|display|view)\b.{0,20}\bschedul"
    r"|\bschedul\w*.{0,30}\b(histor|run|log)\w*\b"
    r"|(?<![a-zA-Z0-9])schedul\w*.{0,150}(?<![a-zA-Z0-9])(scaffold|ingest|lint)(?![a-zA-Z0-9])"
    r"|(?<![a-zA-Z0-9])(scaffold|ingest|lint)(?![a-zA-Z0-9]).{0,150}(?<![a-zA-Z0-9])schedul\w*"
    r"|\b(activate|archive|restore)\s+\w"
    r"|\borphan\s+page"
    r"|\bpage\w*.{0,20}\borphan"
    r"|\b(list|show|what|which|find|are there).{0,60}\b(orphan|contradict|adversarial|stale).{0,40}\bpage"
    r"|\blint\s+(report|state|status|result|summary)"
    r"|\b(show|display|view|get)\b.{0,30}\blint\s+report"
    r"|\bwhat.{0,30}\b(orphan|contradict|adversarial)"
    r"|\bsynthadoc\s+status\b"
    r"|\b(show|display|view|get)\b.{0,40}\b(wiki|synthadoc)\s+status\b"
    r"|\b(wiki|page)\s+(health|summary|overview|status)\b"
    r"|\bhow many pages.{0,40}\b(draft|active|stale|contradict|archive)"
    r"|\b(draft|active|stale|contradicted|archived)\s+page\w*\s+(count|summary|stat)"
    # job status / job list
    r"|\bjob\w*\s+(status|detail|list|progress|result)\b"
    r"|\b(show|list|display|view|check|get)\b.{0,30}\bjob\w*\b"
    r"|\bwhat.{0,20}\b(status|progress).{0,20}\bjob\b"
    # routed-workflow fast-path phrases — auto-derived from ROUTED_WORKFLOWS
    r"|" + _ROUTED_PAT,
    re.IGNORECASE,
)

# ── extraction prompt ─────────────────────────────────────────────────────────

_EXTRACT_PROMPT_TEMPLATE = (
    "You are an action parser for Synthadoc. Extract the intended action and its "
    "parameters from the user request below.\n\n"
    "Return ONLY a JSON object — no explanation, no markdown fences.\n\n"
    'Schema: {{"action": "<lint|lint_report|wiki_status|ingest|scaffold|schedule_add|schedule_list|'
    'schedule_history|lifecycle_activate|lifecycle_archive|lifecycle_restore|job_list|job_status|orchestrate|none>", "params": {{...}}}}\n\n'
    "params keys by action:\n"
    "  lint          : scope (all|contradictions|orphans|stale|citations), auto_resolve (bool)\n"
    "                  Use lint for ANY request to RUN the linter or auto-resolve issues:\n"
    "                  'run lint', 'run lint and auto resolve', 'auto-resolve', 'auto resolve contradictions',\n"
    "                  'resolve contradictions', 'fix contradictions', 'clear contradictions'.\n"
    "                  When 'auto-resolve' / 'auto resolve' / 'resolve' appears → set auto_resolve=true.\n"
    "                  When 'contradiction' appears → set scope='contradictions'.\n"
    "  lint_report   : focus (optional: 'contradicted'|'orphans'|'adversarial'|'truncated'|'stale'|null)\n"
    "                  Shows current lint/lifecycle state; no server needed. Set focus to the specific category the user asks about.\n"
    "                  Use lint_report for ANY question asking what orphan/contradicted/adversarial/truncated/stale pages exist NOW.\n"
    "                  Examples: 'list contradicted pages' → focus='contradicted'\n"
    "                            'what pages are orphans?' → focus='orphans'\n"
    "                            'show adversarial warnings' → focus='adversarial'\n"
    "                            'which sources were truncated?' → focus='truncated'\n"
    "                            'what are these stale pages?' → focus='stale'\n"
    "                            'list stale pages' / 'which pages are stale?' → focus='stale'\n"
    "                            'show lint report' / 'full lint report' → focus=null (show all)\n"
    "  wiki_status   : (no params — live page counts grouped by lifecycle state: draft/active/stale/contradicted/archived)\n"
    "                  Use wiki_status for: 'show synthadoc status', 'wiki health', 'how many pages are active?',\n"
    "                  'page lifecycle summary', 'synthadoc status result'\n"
    "  ingest        : source (URL or path), force (bool)\n"
    "                  'refresh <url>' is ingest with force=false. Set force=true only when "
    "the user says 'force'.\n"
    "  scaffold      : domain (string or null)\n"
    "                  Use scaffold for: 'run scaffold', 'rebuild scaffold', 'regenerate scaffold',\n"
    "                  'scaffold a computing wiki', 'please scaffold'\n"
    "  schedule_add  : op (the command to schedule, as CLI words), cron (parsed cron expression), "
    "schedule_description (original natural language)\n"
    "                  For lint/scaffold/ingest: op is 'lint run', 'scaffold', or "
    "'ingest <url or path inside the wiki>' with their options, e.g. 'ingest --batch sources/' "
    "(lint requires the 'run' subcommand — op must be 'lint run', never just 'lint').\n"
    "                  For ANY OTHER scheduling request — a different command, removing/listing "
    "a schedule by some other phrasing, a path outside the wiki, anything not covered above — "
    "ALWAYS still use schedule_add and set op to whatever the user asked for, as literal CLI-like "
    "words. NEVER return action='none' or treat a scheduling request as a question to answer: the "
    "system checks the requested op in code and replies with exactly what can and cannot be "
    "scheduled from chat, so every scheduling request must reach schedule_add.\n"
    "  schedule_list    : (no params) — use for 'list schedules', 'show scheduled tasks', 'what schedules exist',\n"
    "                     'list scheduled jobs', 'show my scheduled jobs' — a SCHEDULED job is a schedule entry,\n"
    "                     so 'scheduled' (or 'recurring', 'cron') plus 'jobs' is schedule_list, NOT job_list\n"
    "  schedule_history : (no params) — use for 'schedule history', 'show schedule history',\n"
    "                     'view scheduled run history', 'recent scheduled runs'\n"
    "                     IMPORTANT: if the word 'history' or 'run' or 'log' appears with 'schedule', use schedule_history not schedule_list\n"
    "  lifecycle_activate / lifecycle_archive / lifecycle_restore : slug, reason, "
    "state_filter (optional — set only when user explicitly names a lifecycle state; "
    "valid: draft|active|stale|contradicted|archived)\n"
    "  IMPORTANT: 'Activate/Archive/Restore a/an <state> page' is ALWAYS a lifecycle action, never a question.\n"
    "  Examples: 'Activate a draft page' → lifecycle_activate, state_filter='draft'\n"
    "            'Archive a stale page'  → lifecycle_archive,  state_filter='stale'\n"
    "            'Restore an archived page' → lifecycle_restore, state_filter='archived'\n"
    "            'Archive the alan-turing page' → lifecycle_archive, slug='alan-turing'\n"
    "  job_list      : status_filter (list of pending|running|completed|failed|dead|skipped, or null) —\n"
    "                  use for 'list jobs', 'show failed jobs', 'show failed and skipped jobs' (the queue of runs,\n"
    "                  never schedules: 'scheduled jobs' is schedule_list).\n"
    "                  Set status_filter to a JSON array when user names one or more states, e.g.\n"
    "                  'failed jobs' → [\"failed\"], 'failed and skipped' → [\"failed\",\"skipped\"].\n"
    "                  Use null for 'all jobs'.\n"
    "  job_status    : job_id (string or null) — use for 'show job status', 'check job <id>',\n"
    "                  'what is the status of my last job'. Resolve job_id from history when the user\n"
    "                  says 'the last job', 'that job', or picks a number from a previous list.\n"
    "                  Leave job_id null when no specific job is mentioned.\n"
    "  orchestrate   : intent (str) — use ONLY for operational requests to re-ingest or fix stale pages, "
    "re-ingest a specific page by slug, run guided wiki maintenance, or orchestrate multi-step operations from the chat.\n"
    "                  Do NOT use orchestrate for informational questions about which pages are stale — use lint_report focus='stale' instead.\n"
    "                  Examples: 're-ingest stale pages' → orchestrate, intent='reingest'\n"
    "                            'fix my stale pages' → orchestrate, intent='reingest'\n"
    "                            're-ingest the alan-turing page' → orchestrate, intent='reingest'\n"
    "                            'reingest wiki page my-slug' → orchestrate, intent='reingest'\n"
    "                            'run agentic maintenance workflow' → orchestrate, intent='maintenance'\n"
    "                            'what are these stale pages?' → lint_report, focus='stale' (NOT orchestrate)\n"
    "  none          : (no params)\n\n"
    "Cron parsing: 'daily at 6am'='0 6 * * *', 'every Sunday at 7pm'='0 19 * * 0', "
    "'every weekday at 9am'='0 9 * * 1-5', 'every hour'='0 * * * *'\n\n"
    "Repeat intents: if the user says 'run it again', 'do it again', 'again', 'repeat', "
    "'try again', 'once more', 'do that', 'redo' etc. — look at the conversation history "
    "to identify the last action performed and return that same action with the same params. "
    "If you cannot determine the previous action from history, return action='none'.\n\n"
    "User request: {question}"
)

# ── result ────────────────────────────────────────────────────────────────────

@dataclass
class ActionResult:
    action_type: str
    success: bool
    message: str
    job_id: Optional[str] = None
    data: dict = field(default_factory=dict)
    needs_clarification: bool = False
    clarify_prompt: str = ""
    clarify_candidates: list[str] = field(default_factory=list)


# ── agent ─────────────────────────────────────────────────────────────────────

def _refusal(needed: str | None) -> str:
    """Why chat will not run this. Names the missing scope; never cached."""
    if needed is None:
        return "**Not permitted.** This action is not available through chat."
    return (f"**Not permitted.** Your role cannot run this action; it needs the {needed} scope. "
            "Ask someone whose role includes it.")


# An order to decide on a staged page: the verb, then what to decide on, and nothing else.
# A single word or name (group "name") counts only if it names a page: see below.
_CANDIDATE_CMD_RE = re.compile(
    r"^\s*(?:please\s+|(?:can|could|would)\s+you\s+(?:please\s+)?)?(?:promote|discard)\s+"
    r"(?:(?:all\s+)?(?:the\s+)?candidates?(?:\s+pages?)?"
    r"|candidate\s+[\w-]+"
    r"|[\"'\[]*(?P<name>[\w-]+)(?:\.md)?[\"'\]]*)"
    r"\s*(?:[.!?]\s*)?$",            # one way to match a run of spaces: no backtracking
    re.IGNORECASE,
)


# An order to re-ingest one page: the verb, the page (or its source file), and nothing else.
_REINGEST_CMD_RE = re.compile(
    r"^\s*(?:please\s+|(?:can|could|would)\s+you\s+(?:please\s+)?)?re[\s-]?ingest\s+"
    r"(?:the\s+)?(?:(?:page|source)\s+)?"
    r"[\"'\[]*(?P<target>[\w-]+(?:\.[A-Za-z0-9]{1,8})?)[\"'\]]*"
    r"(?:\s+page)?\s*(?:[.!?]\s*)?$",
    re.IGNORECASE,
)


def _page_named(folder: Path, name: str) -> Optional[str]:
    """The slug of the page in *folder* called *name*, ignoring case, or ``None``.

    *name* comes from a chat message, so it is compared with the files that exist and never
    made into a path."""
    wanted = name.casefold()
    return next((p.stem for p in folder.glob("*.md") if p.stem.casefold() == wanted), None)


def is_candidate_command(question: str, wiki_root: Path) -> bool:
    """True for "promote <page>" and the like. Chat never carries these out: promoting is
    approving text, so it is done where the text can be read.

    "promote edvac" and "promote open-source" look alike; only a staged or wiki page of that
    name makes it an order."""
    match = _CANDIDATE_CMD_RE.match(question)
    if match is None:
        return False
    name = match.group("name")
    return name is None or any(
        _page_named(wiki_root / "wiki" / folder, name) for folder in ("candidates", ""))


def reingest_page(question: str, wiki_root: Path) -> Optional[str]:
    """The slug of the page *question* orders re-ingested, or ``None``.

    Only a page that exists counts, named by its slug or by one of its source files, so
    "re-ingest everything" and "re-ingest with --force" are left alone."""
    match = _REINGEST_CMD_RE.match(question)
    if match is None:
        return None
    target = match.group("target")
    pages = wiki_root / "wiki"
    if "." not in target:
        return _page_named(pages, target)
    wanted = target.casefold()
    for path in sorted(pages.glob("*.md")):
        split = split_frontmatter(path.read_text(encoding="utf-8", errors="replace"))
        if split is None:
            continue
        try:
            sources = (load_yaml(split[0]) or {}).get("sources") or []
            names = [str(s.get("file", "")) for s in sources]
        except Exception:
            continue                              # unreadable front matter names no source
        if any(n.replace("\\", "/").rsplit("/", 1)[-1].casefold() == wanted for n in names):
            return path.stem
    return None


class ActionAgent(BaseAgent):
    """Detects action-intent queries and dispatches them to the Synthadoc orchestrator."""

    def __init__(
        self,
        provider: LLMProvider,
        orchestrator: Any,
        wiki_root: Path,
        scopes: frozenset[str] = frozenset(),
        show_server_paths: bool = False,
        owner: str | None = None,
    ) -> None:
        """Nothing is granted unless the caller says so, so a new in-process user of this
        agent cannot change anything by accident."""
        super().__init__(provider)
        self._orch = orchestrator
        self._wiki_root = wiki_root
        self._scopes = frozenset(scopes)
        self._owner = owner  # recorded on each pending workflow run, so only it can confirm
        self._show_server_paths = show_server_paths

    def _shown(self, text: str) -> str:
        if self._show_server_paths:
            return text
        return hide_server_paths(text, self._wiki_root)

    def _candidate_reply(self) -> str:
        if "operate" in self._scopes:
            return ("Chat does not promote or discard pages. Open the **Review** tab, "
                    "read the page, and use the button there.")
        return "Only an operator or admin can promote or discard. Ask one of them."

    # ── public ────────────────────────────────────────────────────────────────

    def detect(self, question: str, history: list[dict] | None = None) -> bool:
        """Fast regex pre-check — True if question looks like an action request.

        Also returns True when a recent assistant turn was a clarify (stored with
        CLARIFY_STORE_PREFIX), so chip replies route back to the action agent
        even after one or more answers have been appended to the history.
        """
        if (_ACTION_RE.search(question) or is_candidate_command(question, self._wiki_root)
                or reingest_page(question, self._wiki_root)):
            return True
        if history and _REPEAT_RE.search(question):
            # "run it again" / "repeat" / "again" — route to action agent so the
            # LLM can look at history and re-run the previous action.
            return True
        if history and _is_affirmative(question):
            if _find_rerun_hint_in_history(history) is not None:
                return True
        if history:
            lookback = (
                self._orch._cfg.chat.clarify_lookback
                if self._orch is not None and hasattr(self._orch, "_cfg")
                else 5
            )
            checked = 0
            for msg in reversed(history):
                if msg.get("role") == "assistant":
                    if msg.get("content", "").startswith(CLARIFY_STORE_PREFIX):
                        return True
                    checked += 1
                    if checked >= lookback:
                        break
        return False

    async def _extract_action(
        self, question: str, history: list[dict] | None,
    ) -> Optional[tuple[str, dict]]:
        """Resolve repeat-intent phrasing and run LLM extraction.

        Returns (action, params) when the question is a genuine action, or
        None when it isn't — including when detect()'s fast regex pre-check
        false-positived (e.g. "how do I roll back a Kubernetes deployment?"
        matches the literal "roll back" substring that routes rollback
        requests, but isn't actually one).
        """
        # For repeat intents ("run it again", "repeat", etc.) resolve the previous action
        # from history before calling the LLM, which cannot reliably infer it from vague phrasing.
        effective_question = question
        if _REPEAT_RE.search(question) and history:
            for msg in reversed(history):
                if msg.get("role") == "user" and _ACTION_RE.search(msg.get("content", "")):
                    effective_question = msg["content"]
                    break
        extraction = await self._extract(effective_question, history=history or [])
        if not extraction:
            return None
        action = extraction.get("action", "none")
        if action == "none":
            return None
        return action, extraction.get("params", {})

    async def classify(self, question: str, history: list[dict] | None = None) -> Optional[str]:
        """Like run(), but only classifies — never dispatches, so it has no
        side effects (no job starts, no lifecycle change, nothing written).

        For callers that only need to know *whether* a question is a genuine
        action request (e.g. cross-wiki's pre-flight check, which must not
        fire a real action's side effects while still correctly letting a
        detect() false positive fall through to normal query handling).
        """
        resolved = await self._extract_action(question, history)
        return resolved[0] if resolved else None

    async def _run(self, question: str, history: list[dict] | None = None) -> Optional[ActionResult]:
        """Extract action + params from question and execute. Returns None if not an action."""
        if is_candidate_command(question, self._wiki_root):
            return ActionResult(action_type="candidate_review", success=True,
                                message=self._candidate_reply())
        resolved = await self._extract_action(question, history)
        if resolved is None:
            return None
        action, params = resolved
        try:
            return await self._dispatch(action, params)
        except Exception as exc:
            logger.warning("action dispatch failed (%s): %s", action, exc)
            return ActionResult(
                action_type=action,
                success=False,
                message=self._shown(f"Could not complete the action: {exc}"),
            )

    def candidate_reply_for(self, question: str) -> Optional[str]:
        """The answer to "promote <page>" and the like, or ``None`` for anything else."""
        return self._candidate_reply() if is_candidate_command(question, self._wiki_root) else None

    def _safe_default(self) -> None:  # type: ignore[override]
        """Return None when _run raises (treated as 'not an action')."""
        return None

    def _match_fast_path(
        self,
        question: str,
        history: list[dict] | None,
    ) -> "tuple[AgenticWorkflow | None, str] | None":
        """Return (workflow_instance, effective_question) if a routing fast path matched.

        Returns None when no fast path applies — caller should fall through to LLM
        extraction.  A None workflow with a non-None return means slug-reingest
        (``_run_orchestrate`` defaults to IngestLintWorkflow when workflow=None).
        """
        # 1. Short affirmative + recent RERUN_HINT in history → re-trigger that workflow.
        if history and _is_affirmative(question):
            match = _find_rerun_hint_in_history(history)
            if match is not None:
                wf_cls, hint = match
                return wf_cls(), hint

        # A named page first, rewritten to the one form every later reader understands.
        slug = reingest_page(question, self._wiki_root)
        if slug is not None:
            return None, f"re-ingest the {slug} page"

        # 2. Workflow MATCH_RE on the question itself.
        for wf_cls in ROUTED_WORKFLOWS:
            if wf_cls.MATCH_RE and wf_cls.MATCH_RE.search(question):
                return wf_cls(), question

        # 3. Slug-based reingest (no specific workflow — defaults to IngestLintWorkflow).
        if _SLUG_REINGEST_RE.search(question):
            return None, question

        return None

    async def run_gen(
        self,
        question: str,
        history: list[dict] | None = None,
        session_id: str | None = None,
        session_mode: str = "POWER_USER",
    ) -> "AsyncGenerator[dict, None]":
        """Like run(), but yields SSE event dicts for streaming.

        Handles all actions including orchestrate. For non-orchestrate actions,
        wraps the ActionResult in the standard SSE event sequence.
        """
        # Emit immediately so the UI shows activity while _extract() waits for the LLM.
        yield {"event": "tool_progress", "data": {"tool": "_init", "message": "Analyzing your request..."}}

        if is_candidate_command(question, self._wiki_root):
            yield {"event": "token", "data": {"text": self._candidate_reply()}}
            yield {"event": "citations", "data": {"citations": []}}
            yield {"event": "done", "data": {"citations": [], "gap": False, "cacheable": False}}
            return

        # Fast-path routing: affirmative-rerun, MATCH_RE, and slug-reingest.
        _fast = self._match_fast_path(question, history)
        if _fast is not None:
            _wf, _q = _fast
            async for evt in self._run_orchestrate(_q, session_id=session_id, workflow=_wf, session_mode=session_mode):
                yield evt
            return

        extraction = await self._extract(question, history=history or [])
        if extraction is None:
            return
        action = extraction.get("action", "none")
        params = extraction.get("params", {})
        if action == "none":
            return
        if action == "orchestrate":
            async for evt in self._run_orchestrate(question, session_id=session_id, session_mode=session_mode):
                yield evt
            return
        try:
            result = await self._dispatch(action, params)
        except Exception as exc:
            logger.warning("action dispatch failed in run_gen (%s): %s", action, exc)
            result = ActionResult(
                action_type=action, success=False,
                message=self._shown(f"Could not complete the action: {exc}"),
            )
        if result is None:
            return
        if result.needs_clarification:
            yield {"event": "clarify", "data": {
                "prompt": result.clarify_prompt,
                "candidates": result.clarify_candidates,
                "action": result.action_type,
            }}
            yield {"event": "done", "data": {}}
            return
        yield {"event": "token", "data": {"text": result.message}}
        yield {"event": "citations", "data": {"citations": []}}
        from synthadoc.agents.query_agent import _build_pre_prompt  # lazy — avoids circular import
        _pre_prompt = _build_pre_prompt(result.message)
        _done_data: dict = {
            "citations": [],
            "next_hints": HintEngine.after_response(result.message, session_mode), # type: ignore
            "gap": not result.success,
            "job_id": result.job_id,
            "cacheable": False,
        }
        if result.job_id and result.action_type in _JOB_KINDS:
            _done_data["job_kind"] = result.action_type
        if result.action_type == "ingest" and not result.success and result.message in (_MSG_NO_INGEST_SOURCE, _MSG_NO_INGEST_URL):
            _pre_prompt = _INGEST_PREFILL
        if _pre_prompt:
            _done_data["pre_prompt"] = _pre_prompt
        yield {"event": "done", "data": _done_data}

    async def _run_orchestrate(
        self,
        question: str,
        session_id: str | None = None,
        workflow: "AgenticWorkflow | None" = None,
        session_mode: str = "POWER_USER",
    ) -> "AsyncGenerator[dict, None]":
        """Run an AgenticWorkflow via the tool-call loop and yield SSE dicts.

        Defaults to IngestLintWorkflow when *workflow* is not provided.

        CLI providers (claude-code, opencode) that cannot follow the JSON
        wire-format tool-call loop are routed to the workflow's
        ``run_for_cli_provider`` method when the workflow opts in via
        ``SUPPORTS_CLI_PROVIDER = True``.  Otherwise a clear error is shown.
        """
        # Every workflow, fast paths included, comes through here and changes pages.
        _needed = workflow_scope(getattr(workflow, "NAME", None) or "ingest-lint")
        if _needed not in self._scopes:
            yield {"event": "token", "data": {"text": _refusal(_needed)}}
            yield {"event": "citations", "data": {"citations": []}}
            yield {"event": "done", "data": {"citations": [], "gap": False, "cacheable": False}}
            return

        import asyncio as _asyncio
        from synthadoc.agents.workflows._base import AgenticWorkflow, WorkflowContext
        from synthadoc.agents.workflows._loop import run_tool_call_loop
        from synthadoc.agents.workflows.ingest_lint import IngestLintWorkflow
        from synthadoc.storage.log import AuditDB

        # Use an asyncio.Queue so side-channel events (tool_progress,
        # confirm_request) reach the HTTP stream immediately rather than being
        # held in a list until the next run_tool_call_loop yield.  This is
        # critical for tool_confirm: the confirm_request SSE must reach the
        # client before the 120-second gate timeout fires.  With the old
        # sse_buffer approach the gate always timed out because run_tool_call_loop
        # was blocked inside tool_confirm and never yielded to flush the buffer.
        sse_queue: _asyncio.Queue = _asyncio.Queue()
        _SENTINEL = object()

        async def _send(event: str, data: dict) -> None:
            await sse_queue.put({"event": event, "data": data})

        audit_db = getattr(self._orch, "_audit", None)
        if audit_db is None:
            audit_path = self._wiki_root / ".synthadoc" / "audit.db"
            audit_db = AuditDB(audit_path)

        import uuid as _uuid
        _session_id = session_id or str(_uuid.uuid4())
        _run_id = str(_uuid.uuid4())
        _owners = getattr(self._orch, "_confirm_owner_registry", None)
        if isinstance(_owners, dict):
            _owners[_run_id] = self._owner
        _cfg = getattr(self._orch, "_cfg", None)
        _domain = getattr(getattr(_cfg, "wiki", None), "domain", "") or ""
        from synthadoc.providers.coding_tool import CodingToolCLIProvider  # noqa: PLC0415

        # Use the [agents].workflow provider when one is configured; otherwise
        # the session provider. An explicitly configured workflow provider that
        # cannot be built (e.g. its API key is missing) is an error, never a
        # silent fallback: running on a different provider than the one the
        # operator chose would misreport which model did the work and who
        # received the wiki content.
        _workflow_provider: LLMProvider = self._provider
        if getattr(getattr(_cfg, "agents", None), "workflow", None) is not None:
            try:
                from synthadoc.providers import make_provider as _mp
                _workflow_provider = _mp("workflow", _cfg)
            except Exception as _exc:
                logger.error("workflow provider could not be built: %s", _exc)
                _wf_cfg = _cfg.agents.resolve("workflow")
                yield {"event": "token", "data": {"text": (
                    f"**Cannot start the workflow: the configured workflow provider "
                    f"`{_wf_cfg.provider}` is unavailable.**\n\n{_exc}\n\n"
                    f"Fix `[agents].workflow` in `.synthadoc/config.toml`, or remove it "
                    f"to run workflows on the default provider."
                )}}
                yield {"event": "done", "data": {"citations": [], "hints": [], "cacheable": False}}
                return

        ctx = WorkflowContext(
            session_id=_session_id,
            wiki_root=self._wiki_root,
            queue=getattr(self._orch, "queue", None),
            store=getattr(self._orch, "_store", None),
            audit_db=audit_db,
            send_sse_event=_send,
            confirm_registry=getattr(self._orch, "_confirm_registry", {}),
            confirm_result_registry=getattr(self._orch, "_confirm_result_registry", {}),
            domain=_domain,
            bump_epoch=getattr(self._orch, "_bump_epoch", None),
            invalidate_search=getattr(
                getattr(self._orch, "_search", None), "invalidate_index", None
            ),
            search=getattr(self._orch, "_search", None),
            is_cli_provider=isinstance(_workflow_provider, CodingToolCLIProvider),
            run_id=_run_id,
            thin_section_min_words=getattr(
                getattr(_cfg, "content_health", None), "thin_section_min_words", 40),
            submitter=self._owner,
        )

        # Cancel any previous workflow still running on this session so its
        # orphaned confirm gates can't interfere with the new run.
        if not hasattr(self._orch, "_workflow_tasks"):
            self._orch._workflow_tasks = {}
        _prev = self._orch._workflow_tasks.get(_session_id)
        if _prev is not None and not _prev.done():
            _prev.cancel()

        wf = workflow if workflow is not None else IngestLintWorkflow()

        _agents_cfg = getattr(_cfg, "agents", None)
        _workflow_max_tokens = int(
            getattr(_agents_cfg, "workflow_max_tokens", 16384) or 16384
        )

        # Record which provider/model does the work, so an operator (or a demo
        # viewer) can see the [agents].workflow split in action, not just in the
        # startup summary.
        from synthadoc.providers import describe_provider as _describe  # noqa: PLC0415
        _role = ("workflow" if getattr(getattr(_cfg, "agents", None), "workflow", None) is not None
                 else "session")
        logger.info("workflow %s — %s (role=%s)", wf.NAME or type(wf).__name__,
                    _describe(_workflow_provider), _role)

        # ── Provider compatibility guard ──────────────────────────────────────
        # Coding-tool CLI providers (claude-code, opencode) are themselves full
        # agents with their own identity, tool-calling mechanism, and safety
        # reasoning.  They refuse Synthadoc's JSON wire-format tool-call loop as
        # prompt injection.
        #
        # Workflows that set SUPPORTS_CLI_PROVIDER = True implement a one-shot
        # Python-driven path via ``run_for_cli_provider`` that avoids fake tools
        # entirely.  Others receive a clear error message with guidance.
        if isinstance(_workflow_provider, CodingToolCLIProvider):
            if not wf.SUPPORTS_CLI_PROVIDER:
                binary = getattr(_workflow_provider, "_tool_binary", "this CLI tool")
                msg = (
                    f"**Agentic workflows are not supported with the `{binary}` provider.**\n\n"
                    f"`{binary}` is itself an agent — it has its own identity, tool-calling "
                    f"mechanism, and safety reasoning. It correctly refuses Synthadoc's internal "
                    f"JSON wire-format tool protocol rather than fabricating tool results.\n\n"
                    f"**To use agentic workflows** (resolve contradictions, re-ingest stale "
                    f"pages, run lint), set your provider to `anthropic` "
                    f"in `.synthadoc/config.toml`:\n\n"
                    f"```toml\n"
                    f"[agents]\n"
                    f'default = {{ provider = "anthropic", model = "claude-sonnet-5" }}\n'
                    f"```\n\n"
                    f"The `{binary}` provider works well for **single-call tasks**: "
                    f"page queries, ingest analysis, lint scoring, and scaffolding — "
                    f"any operation that does not require a multi-step tool-call loop."
                )
                yield {"event": "token", "data": {"text": msg}}
                yield {"event": "done", "data": {"citations": [], "hints": [], "cacheable": False}}
                return

            # CLI-supported workflow: run the Python-driven gather → execute path
            # in a background task using the same sse_queue/drain pattern as the
            # normal tool-call loop so SSE events reach the client promptly.
            async def _run_cli() -> None:
                try:
                    async for evt in wf.run_for_cli_provider(ctx, question, _workflow_provider):
                        await sse_queue.put(evt)
                finally:
                    await sse_queue.put(_SENTINEL)

            task = _asyncio.create_task(_run_cli())

        else:
            # Normal JSON wire-format tool-call loop (Anthropic API, Ollama, …)
            system_prompt = await wf.build_system_prompt()
            tool_fns = wf.build_guarded_tool_fns(ctx)
            budget = wf.get_tool_budget()

            async def _run_loop() -> None:
                try:
                    async for evt in run_tool_call_loop(
                        system_prompt=system_prompt,
                        initial_message=wf.build_initial_message(question),
                        tool_fns=tool_fns,
                        provider=_workflow_provider,
                        ctx=ctx,
                        budget=budget,
                        max_tokens=_workflow_max_tokens,
                        rerun_hint=getattr(wf, "RERUN_HINT", None),
                    ):
                        await sse_queue.put(evt)
                except Exception as _exc:
                    # Surface provider-level errors as user-visible messages
                    # instead of silent task failure.
                    _err = _format_workflow_error(_exc, _workflow_max_tokens)
                    logger.error("workflow loop error (%s): %s", wf.NAME, _exc)
                    await sse_queue.put({"event": "token", "data": {"text": _err}})
                    await sse_queue.put({"event": "final_text", "data": {"text": _err}})
                finally:
                    await sse_queue.put(_SENTINEL)

            task = _asyncio.create_task(_run_loop())

        # Register so the NEXT run on this session can cancel this one promptly.
        self._orch._workflow_tasks[_session_id] = task

        # ── Drain the sse_queue (shared for CLI and normal paths) ─────────────
        try:
            while True:
                evt = await sse_queue.get()
                if evt is _SENTINEL:
                    break
                if evt.get("event") == "final_text":
                    # Token chunks were already streamed via the sse_queue → do NOT
                    # re-emit the full text here or the client receives it twice.
                    # Run _build_pre_prompt on the final text so workflows that
                    # surface orphan pages, contradicted pages, stale pages, or
                    # broken wikilinks produce a pre-filled next-step suggestion
                    # in the Ask field — same as the regular query path.
                    from synthadoc.agents.query_agent import _build_pre_prompt  # lazy — avoids circular import
                    _final_text = (evt.get("data") or {}).get("text", "")
                    _done_data: dict = {
                        "citations": [],
                        "next_hints": HintEngine.after_response(_final_text, session_mode), # type: ignore
                        "cacheable": False,
                    }
                    # When the workflow loop emitted a token-limit error, replace
                    # the generic hints with actionable config guidance.
                    if "workflow_max_tokens" in _final_text:
                        _recommended = _workflow_max_tokens * 2
                        _done_data["next_hints"] = [
                            f"Increase workflow_max_tokens to {_recommended}",
                            *TOKEN_LIMIT_HINTS,
                        ]
                    # When the workflow hit its tool-call budget or ended with
                    # incomplete work (skipped / unresolved items), inject the
                    # workflow's own RERUN_HINT chip so the user can continue
                    # with one click instead of having to type the command.
                    _rerun_hint = getattr(wf, "RERUN_HINT", None)
                    if _rerun_hint:
                        _incomplete = (
                            "tool-call limit" in _final_text       # budget exhausted
                            or "hint chip to continue" in _final_text  # stopped on a question
                            or "Skipped (" in _final_text           # orphan-resolver skipped list
                            or "⏭ Skipped" in _final_text
                            or "Unresolved (" in _final_text        # any workflow unresolved list
                            or "⚠ Unresolved" in _final_text
                        )
                        if _incomplete and _rerun_hint not in _done_data.get("next_hints", []):
                            _done_data["next_hints"] = [_rerun_hint] + list(
                                _done_data.get("next_hints", [])[:2]
                            )
                    _wf_pre_prompt = _build_pre_prompt(_final_text)
                    if _wf_pre_prompt:
                        _done_data["pre_prompt"] = _wf_pre_prompt
                    yield {"event": "done", "data": _done_data}
                else:
                    yield evt
        finally:
            if isinstance(_owners, dict):
                _owners.pop(_run_id, None)
            if not task.done():
                task.cancel()
                try:
                    await task
                except _asyncio.CancelledError:
                    pass
            # Deregister so a future run doesn't try to cancel an already-done task.
            if self._orch._workflow_tasks.get(_session_id) is task:
                self._orch._workflow_tasks.pop(_session_id, None)

    # ── private ───────────────────────────────────────────────────────────────

    async def _extract(self, question: str, history: list[dict] | None = None) -> Optional[dict]:
        history_block = ""
        if history:
            lines = "\n".join(f"{m['role'].capitalize()}: {m['content']}" for m in history)
            history_block = (
                f"\nConversation history (use to resolve references like '1', '2', page names, "
                f"or to identify the last action when the user says 'again' / 'repeat'):\n"
                f"{lines}\n"
            )
        prompt = _EXTRACT_PROMPT_TEMPLATE.format(question=question) + history_block
        resp = await self._provider.complete(
            messages=[Message(role="user", content=prompt)],
            temperature=0.0,
        )
        try:
            text = resp.text.strip()
            # Strip markdown fences if present
            if text.startswith("```"):
                text = re.sub(r"^```[a-z]*\n?", "", text)
                text = re.sub(r"\n?```$", "", text.strip())
            extraction = json.loads(text)
            if extraction.get("action") == "ingest":
                extraction["params"] = _ordered(question, extraction.get("params") or {})
            return extraction
        except Exception as exc:
            logger.debug("action extraction JSON parse failed: %s — raw: %r", exc, resp.text[:200])
            return None

    async def _dispatch(self, action: str, params: dict) -> ActionResult:
        """The one place a (non-workflow) action runs, so the one place it is permitted."""
        needed = action_scope(action)
        if needed is None or needed not in self._scopes:
            # success=True: a refusal is not a knowledge gap, which a failure would signal.
            return ActionResult(action_type=action, success=True, message=_refusal(needed))
        result = await self._perform(action, params)
        if not self._show_server_paths:
            result.message = self._shown(result.message)
        return result

    async def _perform(self, action: str, params: dict) -> ActionResult:
        if action == "lint":
            return await self._do_lint(params)
        if action == "lint_report":
            return await self._do_lint_report(params)
        if action == "wiki_status":
            return await self._do_wiki_status()
        if action == "ingest":
            return await self._do_ingest(params)
        if action == "scaffold":
            return await self._do_scaffold(params)
        if action == "schedule_add":
            return await self._do_schedule_add(params)
        if action == "schedule_list":
            return await self._do_schedule_list()
        if action == "schedule_history":
            return await self._do_schedule_history()
        if action in ("lifecycle_activate", "lifecycle_archive", "lifecycle_restore"):
            return await self._do_lifecycle(action, params)
        if action == "job_list":
            return await self._do_job_list(params)
        if action == "job_status":
            return await self._do_job_status(params)
        if action == "orchestrate":
            # Agentic workflows only run on the streaming path (run_gen / query/stream).
            # The blocking path cannot handle multi-step tool-call loops or confirmation gates.
            return ActionResult(
                action_type="orchestrate",
                success=False,
                message=(
                    "**Re-ingest and agentic maintenance workflows** require the streaming "
                    "chat interface and cannot run in `--no-stream` mode.\n\n"
                    "Each ingest step can take several seconds and the workflow pauses for "
                    "a user confirmation before touching any page.\n\n"
                    "Use the web UI, Obsidian plugin, or the streaming CLI:\n"
                    "```bash\n"
                    "synthadoc query 're-ingest stale pages'\n"
                    "```"
                ),
            )
        return ActionResult(action_type=action, success=False,
                            message=f"Unknown action type: `{action}`")

    async def _do_lint_report(self, params: dict | None = None) -> ActionResult:
        from synthadoc.agents.lint_agent import LintFocus, read_current_lint_state
        focus = (params or {}).get("focus") or None

        if focus == LintFocus.STALE:
            audit_path = self._wiki_root / ".synthadoc" / "audit.db"
            if not audit_path.exists():
                return ActionResult(
                    action_type="lint_report", success=True,
                    message="**Stale pages (0)** — no lifecycle data yet. Run `synthadoc lint run` first.",
                )
            from synthadoc.storage.log import AuditDB
            from synthadoc.agents.lint_agent import LINT_SKIP_SLUGS
            _audit = AuditDB(audit_path)
            await _audit.init()
            _live = lambda slug: slug not in LINT_SKIP_SLUGS and self._orch._store.page_exists(slug)
            all_states = await _audit.get_live_page_states(_live)
            stale = [p for p in all_states if p.get("state") == "stale"]
            if not stale:
                return ActionResult(
                    action_type="lint_report", success=True,
                    message="**Stale pages (0)** — no stale pages found.",
                )
            lines = [f"**Stale pages ({len(stale)})** — source changed, re-ingest to refresh:\n"]
            for p in stale:
                since = (p.get("updated_at") or "unknown")[:10]
                lines.append(f"- `{p['slug']}` (stale since {since})")
            return ActionResult(
                action_type="lint_report", success=True,
                message="\n".join(lines),
            )

        state = read_current_lint_state(self._orch._store)
        parts: list[str] = []

        if focus in (None, LintFocus.CONTRADICTED):
            if state.contradicted:
                lines = [
                    f"**Contradicted pages ({len(state.contradicted)})** — "
                    f"resolve conflict and set `status: active`:\n"
                ]
                for slug in state.contradicted:
                    lines.append(f"- `{slug}`")
                parts.append("\n".join(lines))
            elif focus == LintFocus.CONTRADICTED:
                parts.append("**Contradicted pages (0)** — no contradictions found.")

        if focus in (None, LintFocus.CONTRADICTED, LintFocus.ADVERSARIAL) and state.held:
            lines = [
                f"**Held by the adversarial check ({len(state.held)})** — no source "
                f"conflict is recorded; fix the flagged claims and re-run lint:\n"
            ]
            for slug in state.held:
                lines.append(f"- `{slug}`")
            parts.append("\n".join(lines))

        if focus in (None, LintFocus.ORPHANS):
            if state.orphans:
                lines = [f"**Orphan pages ({len(state.orphans)})** — no inbound links:\n"]
                for slug in state.orphans:
                    lines.append(f"- `{slug}`")
                parts.append("\n".join(lines))
            else:
                parts.append("**Orphan pages (0)** — all pages have at least one inbound link.")

        if focus in (None, LintFocus.ADVERSARIAL):
            if state.adv_pages:
                total = sum(len(p["warnings"]) for p in state.adv_pages)
                lines = [
                    f"**Adversarial warnings** ({total} across {len(state.adv_pages)} pages):\n"
                ]
                for entry in state.adv_pages:
                    lines.append(f"- `{entry['slug']}`:")
                    for w in entry["warnings"]:
                        claim = w.get("claim") or ""
                        concern = w.get("concern") or ""
                        if claim:
                            lines.append(f'  - "{claim}" — {concern}')
                        else:
                            lines.append(f"  - {concern}")
                parts.append("\n".join(lines))
            elif focus == LintFocus.ADVERSARIAL:
                parts.append("**Adversarial warnings (0)** — no adversarial warnings found.")

        if focus in (None, LintFocus.TRUNCATED):
            if state.truncated_pages:
                lines = [
                    f"**Truncated sources ({len(state.truncated_pages)})** — "
                    f"source exceeded max_source_chars at ingest time:\n"
                ]
                for entry in state.truncated_pages:
                    lines.append(
                        f"- `{entry['slug']}` ← `{redact_text(entry['file'])}` ({entry['size']:,} chars)"
                    )
                parts.append("\n".join(lines))
            elif focus == LintFocus.TRUNCATED:
                parts.append("**Truncated sources (0)** — no sources were truncated.")

        _any_issues = bool(
            state.contradicted or state.orphans or state.adv_pages or state.truncated_pages
        )
        if not _any_issues:
            message = _MSG_LINT_ALL_CLEAR
        else:
            message = "\n\n".join(parts)
        return ActionResult(action_type="lint_report", success=True, message=message)

    async def _do_wiki_status(self) -> ActionResult:
        from synthadoc.storage.log import AuditDB
        from synthadoc.storage.wiki import LifecycleState
        audit_path = self._wiki_root / ".synthadoc" / "audit.db"
        if not audit_path.exists():
            total = len(self._orch._store.list_pages())
            return ActionResult(
                action_type="wiki_status",
                success=True,
                message=(
                    f"**Wiki status** — {total} page{'s' if total != 1 else ''} total\n\n"
                    + _MSG_NO_LIFECYCLE_DATA
                ),
            )
        from synthadoc.agents.lint_agent import LINT_SKIP_SLUGS
        audit = AuditDB(audit_path)
        await audit.init()
        _live = lambda slug: slug not in LINT_SKIP_SLUGS and self._orch._store.page_exists(slug)
        counts = await audit.get_live_lifecycle_summary(_live)
        from synthadoc.agents.lint_agent import split_held_from_lifecycle_counts
        await split_held_from_lifecycle_counts(counts, audit, self._orch._store, _live)
        all_pages = [s for s in self._orch._store.list_pages() if s not in LINT_SKIP_SLUGS]
        total = len(all_pages)
        unlinted = total - sum(counts.values())
        if unlinted > 0:
            counts["unlinted"] = unlinted
        state_order = [
            LifecycleState.DRAFT,
            LifecycleState.ACTIVE,
            LifecycleState.STALE,
            LifecycleState.CONTRADICTED,
            LifecycleState.ARCHIVED,
        ]
        _NOTES = {
            LifecycleState.DRAFT:        "awaiting lint review",
            LifecycleState.ACTIVE:       "published, included in queries and exports",
            LifecycleState.STALE:        "source changed — re-ingest to refresh",
            LifecycleState.CONTRADICTED: "conflicting sources — manual review required",
            LifecycleState.ARCHIVED:     "excluded from queries and exports",
            "unlinted":                  "never linted — run `synthadoc lint run`",
        }
        lines = [f"**Wiki status** — {total} page{'s' if total != 1 else ''} total\n",
                 "| State | Count | Note |", "|---|---|---|"]
        for state in state_order:
            n = counts.get(state, 0)
            lines.append(f"| {state} | {n} | {_NOTES[state]} |")
        if counts.get("held", 0) > 0:
            lines.append(
                f"| held (adversarial check) | {counts['held']} | "
                f"no source conflict — fix the flagged claims, then re-run lint |")
        if unlinted > 0:
            lines.append(f"| unlinted | {unlinted} | {_NOTES['unlinted']} |")
        if counts.get(LifecycleState.STALE, 0) > 0:
            all_states = await audit.get_live_page_states(_live)
            stale_pages = [p for p in all_states if p.get("state") == "stale"]
            if stale_pages:
                lines.append("")
                lines.append(f"**Stale pages ({len(stale_pages)}):**")
                for p in stale_pages:
                    since = (p.get("updated_at") or "unknown")[:10]
                    lines.append(f"- `{p['slug']}` (stale since {since})")
        return ActionResult(action_type="wiki_status", success=True, message="\n".join(lines))

    async def _do_lint(self, params: dict) -> ActionResult:
        scope = params.get("scope", "all")
        auto_resolve = _flag(params.get("auto_resolve"))
        try:
            job_id = await self._orch.lint(scope=scope, auto_resolve=auto_resolve, owner=self._owner)
        except QueueFull:
            return ActionResult(action_type="lint", success=False, message=_MSG_QUEUE_FULL)
        flags = []
        if scope != "all":
            flags.append(f"--scope {scope}")
        if auto_resolve:
            flags.append("--auto-resolve")
        flag_str = " " + " ".join(flags) if flags else ""
        return ActionResult(
            action_type="lint",
            success=True,
            job_id=job_id,
            message=(
                f"Lint job started (`synthadoc lint run{flag_str}`).\n\n"
                f"**Job ID:** `{job_id}`\n\n"
                f"Ask \"What is the status of job {job_id}?\" to see how it is going."
            ),
        )

    async def _do_ingest(self, params: dict) -> ActionResult:
        source = params.get("source", "")
        if not source:
            return ActionResult(
                action_type="ingest", success=False,
                message=_MSG_NO_INGEST_URL if self._enforce_on() else _MSG_NO_INGEST_SOURCE)
        if self._enforce_on():
            from synthadoc.agents.skill_agent import SkillAgent
            if SkillAgent().needs_path_resolution(source):
                return ActionResult(action_type="ingest", success=False,
                                    message=_MSG_NO_LOCAL_PATH)
        force = _flag(params.get("force"))
        refresh = _flag(params.get("refresh"))
        is_url = str(source).lower().startswith(("http://", "https://"))
        if refresh and (force or not is_url):
            return ActionResult(action_type="ingest", success=True, message=_MSG_REFRESH_OR_FORCE)
        if force and "operate" not in self._scopes:
            # success=True: a refusal is not a knowledge gap, which a failure would signal.
            hint = f"\n\nIn chat you can say `refresh {source}` instead." if is_url else ""
            return ActionResult(action_type="ingest", success=True,
                                message=FORCE_NEEDS_OPERATE + hint)
        try:
            job_id = await self._orch.ingest(
                source=source, force=force, refresh=refresh, owner=self._owner)
        except QueueFull:
            return ActionResult(action_type="ingest", success=False, message=_MSG_QUEUE_FULL)
        flag_str = " --force" if force else " --refresh" if refresh else ""
        if refresh:
            effect = ("Pages built from it are checked, and anything that changed waits in "
                      "Review. The live wiki stays as it is until someone promotes it.")
        elif force:
            effect = ("This writes to the live wiki at once, with no review. To check a "
                      "changed URL first, say `refresh <url>`.")
        else:
            effect = ("It is skipped if already ingested; new pages follow the staging "
                      "policy.")
        return ActionResult(
            action_type="ingest",
            success=True,
            job_id=job_id,
            message=(
                f"Ingest job started for `{source}`{flag_str}.\n\n"
                f"{effect}\n\n"
                f"**Job ID:** `{job_id}`\n\n"
                f"Ask \"What is the status of job {job_id}?\" to see how it is going."
            ),
        )

    async def _do_scaffold(self, params: dict) -> ActionResult:
        domain = params.get("domain") or getattr(
            getattr(self._orch, "_cfg", None), "wiki", None
        ) and self._orch._cfg.wiki.domain or ""
        try:
            job_id = await self._orch._queue.enqueue(
                "scaffold", {"domain": domain or ""}, submitter=self._owner)
        except QueueFull:
            return ActionResult(action_type="scaffold", success=False, message=_MSG_QUEUE_FULL)
        return ActionResult(
            action_type="scaffold",
            success=True,
            job_id=job_id,
            message=(
                f"Scaffold job started.\n\n"
                f"**Job ID:** `{job_id}`\n\n"
                f"Ask \"What is the status of job {job_id}?\" to see how it is going."
            ),
        )

    def _enforce_on(self) -> bool:
        """``self._orch._cfg.auth.enforce`` read defensively: ``is True``, not truthy, so a
        test double (e.g. a bare MagicMock orchestrator) that never set this up deliberately
        defaults to enforcement off rather than looking "on" by accident."""
        cfg = getattr(self._orch, "_cfg", None)
        return getattr(getattr(cfg, "auth", None), "enforce", False) is True

    async def _do_schedule_add(self, params: dict) -> ActionResult:
        from synthadoc.core.scheduler import Scheduler as ScheduleDB
        op = params.get("op", "")
        # Normalise known ops that require a subcommand: "lint" → "lint run"
        if op.strip() == "lint":
            op = "lint run"
        if not op:
            return ActionResult(action_type="schedule_add", success=False,
                                message=_MSG_NO_SCHEDULE_PARAMS)
        # Check whether op may be scheduled at all BEFORE asking for a missing
        # cron time. A request with no schedulable op — e.g. "delete scheduled
        # task X", which has nothing to run on a schedule in the first place —
        # must refuse here, not ask "what schedule should this run on?".
        if not is_chat_schedulable(op):
            # success=True: a refusal is not a knowledge gap, which a failure would signal.
            return ActionResult(action_type="schedule_add", success=True, message=NOT_SCHEDULED)
        cron = (params.get("cron") or "").strip()
        if not cron:
            return ActionResult(
                action_type="schedule_add",
                success=False,
                needs_clarification=True,
                clarify_prompt=_SCHEDULE_CRON_PROMPT,
                clarify_candidates=[],
                message=_SCHEDULE_CRON_PROMPT,
            )
        desc = params.get("schedule_description", cron)
        wiki_name = self._wiki_root.name
        db = ScheduleDB(wiki=wiki_name, wiki_root=str(self._wiki_root), enforce=self._enforce_on())
        # Capped at this principal's own scopes at creation time (step 7 design doc, 4.1) —
        # schedule_add itself already requires admin (step 8's convention), so self._owner is
        # never None/empty here.
        entry_id = await asyncio.to_thread(
            db.add, op=op, cron=cron, creator=self._owner or "local:local", scopes=self._scopes)
        schedule_table = _format_schedule_list(await asyncio.to_thread(db.list))
        return ActionResult(
            action_type="schedule_add",
            success=True,
            data={"entry_id": entry_id},
            message=(
                f"Scheduled **`{op}`** {desc} (`cron: {cron}`).\n\n"
                f"**Schedule ID:** `{entry_id}`\n\n"
                f"{schedule_table}\n\n"
                f"Manage with `synthadoc schedule list` or `synthadoc schedule remove {entry_id}`."
            ),
        )

    async def _do_schedule_list(self) -> ActionResult:
        from synthadoc.core.scheduler import Scheduler as ScheduleDB
        wiki_name = self._wiki_root.name
        db = ScheduleDB(wiki=wiki_name, wiki_root=str(self._wiki_root), enforce=self._enforce_on())
        # list() must not run directly on this (the server's) event loop: it may open the
        # secret store and AuthStore (blocking sqlite I/O) to compute each entry's state, and
        # its own _fetch_last_runs calls asyncio.run() internally, which raises if called on
        # an already-running loop — silently emptying last-run info otherwise (step 7 design
        # doc, 4.8; a pre-existing bug this fix also closes).
        entries = await asyncio.to_thread(db.list)
        schedule_table = _format_schedule_list(entries)
        return ActionResult(
            action_type="schedule_list",
            success=True,
            message=schedule_table,
        )

    async def _do_schedule_history(self) -> ActionResult:
        from synthadoc.storage.log import AuditDB
        audit_path = self._wiki_root / ".synthadoc" / "audit.db"
        if not audit_path.exists():
            return ActionResult(
                action_type="schedule_history",
                success=True,
                message=_MSG_NO_SCHEDULE_HISTORY,
            )
        audit = AuditDB(audit_path)
        await audit.init()
        runs = await audit.list_scheduled_runs(limit=20)
        if not runs:
            return ActionResult(
                action_type="schedule_history",
                success=True,
                message=_MSG_NO_SCHEDULE_HISTORY,
            )
        lines = [
            "**Recent scheduled runs:**\n",
            "| Run ID | Op | Started | Duration | Status |",
            "|---|---|---|---|---|",
        ]
        for r in runs:
            started = (r.get("started_at") or "")[:16].replace("T", " ")
            dur = f"{r['duration_s']:.1f}s" if r.get("duration_s") is not None else "—"
            status = r.get("status") or "—"
            err = r.get("error") or ""
            if status == "failed" and err:
                status_cell = f"❌ {err[:60]}"
            elif status == "success":
                status_cell = "✅"
            else:
                status_cell = status
            lines.append(
                f"| `{r['run_id']}` | `{r['op']}` | {started} | {dur} | {status_cell} |"
            )
        return ActionResult(action_type="schedule_history", success=True, message="\n".join(lines))

    async def _do_lifecycle(self, action: str, params: dict) -> ActionResult:
        from synthadoc.storage.log import AuditDB

        slug = (params.get("slug") or "").strip()
        reason = (params.get("reason") or "requested via chat").strip() or "requested via chat"

        if not slug:
            state_filter_str = (params.get("state_filter") or "").strip().lower()
            source_states = _SOURCE_STATES[action]
            filtered_state = _STATE_FILTER_MAP.get(state_filter_str)
            if filtered_state is not None and filtered_state in source_states:
                source_states = [filtered_state]

            all_candidates = sorted(
                s for s in self._orch._store.list_pages()
                if (pg := self._orch._store.read_page(s)) and pg.status in source_states
            )

            if not all_candidates:
                if filtered_state is not None:
                    return ActionResult(
                        action_type=action, success=False,
                        message=(
                            f"There are no **{state_filter_str}** pages to {_VERB[action]}. "
                            f"Run `synthadoc lint run` to update lifecycle states."
                        ),
                    )
                return ActionResult(action_type=action, success=False,
                                    message=_MSG_NO_LIFECYCLE_CANDIDATES)

            overflow = len(all_candidates) - _MAX_CLARIFY_CANDIDATES
            candidates = all_candidates[:_MAX_CLARIFY_CANDIDATES]

            article = "an" if state_filter_str[:1].lower() in "aeiou" else "a"
            state_label = f"{article} {state_filter_str} " if filtered_state is not None else "a "
            overflow_note = (
                f" ({_MAX_CLARIFY_CANDIDATES} of {len(all_candidates)} shown —"
                f" type a name if yours is not listed)"
                if overflow > 0 else ""
            )
            prompt = (
                f"Select {state_label}page to {_VERB[action]} below, "
                f"or type a name or number in the box above.{overflow_note}"
            )
            return ActionResult(
                action_type=action,
                success=False,
                needs_clarification=True,
                clarify_prompt=prompt,
                clarify_candidates=candidates,
                message=prompt,
            )

        to_state = _TO_STATE[action]
        page = self._orch._store.read_page(slug)
        if not page:
            return ActionResult(action_type=action, success=False,
                                message=f"Page not found: `{slug}`")
        from_state = page.status
        if (from_state, to_state) not in _ALLOWED:
            return ActionResult(
                action_type=action, success=False,
                message=(
                    f"Cannot transition `{slug}` from **{from_state}** to **{to_state}**. "
                    f"That transition is not permitted."
                ),
            )
        page.status = to_state
        self._orch._store.write_page(slug, page)
        audit = AuditDB(self._wiki_root / ".synthadoc" / "audit.db")
        await audit.init()
        await audit.set_page_state(slug, to_state, "user") # type: ignore
        await audit.record_lifecycle_event(slug, from_state, to_state, reason, "user", # type: ignore
                                            content_snapshot=page.content, force=True)
        await self._orch.wiki_changed()
        return ActionResult(
            action_type=action,
            success=True,
            message=(
                f"Page **`{slug}`** transitioned from **{from_state}** → **{to_state}**.\n\n"
                f"Reason: {reason}"
            ),
        )

    # ── job helpers ───────────────────────────────────────────────────────────

    async def _fetch_jobs(self):
        from synthadoc.auth.jobs import visible_jobs
        jobs = await self._orch.queue.list_jobs()
        return visible_jobs(jobs, submitter=self._owner, scopes=self._scopes)

    def _why_no_jobs(self) -> str:
        """Why an empty job list may not mean "nothing has run": only an operator sees every
        job, so say so to the others instead of leaving it to look like an error."""
        if "operate" in self._scopes:
            return ""
        if "write" in self._scopes:
            return " You can only see jobs you submitted."
        return " The viewer role cannot submit jobs, so there is nothing to list."

    @staticmethod
    def _fmt_job_status(status) -> str:
        val = status.value if hasattr(status, "value") else str(status)
        return {"in_progress": "running"}.get(val, val)

    async def _do_job_list(self, params: dict | None = None) -> ActionResult:
        from synthadoc.core.queue import JobStatus
        raw_filter = (params or {}).get("status_filter")
        if isinstance(raw_filter, str):
            raw_filter = [raw_filter]
        statuses: list[JobStatus] | None = None
        if raw_filter:
            statuses = [JobStatus(s) for s in raw_filter if s in JobStatus._value2member_map_]
        from synthadoc.auth.jobs import visible_jobs
        jobs = await self._orch.queue.list_jobs(status=statuses or None)
        jobs = visible_jobs(jobs, submitter=self._owner, scopes=self._scopes)
        label = "/".join(s.value for s in statuses) + " " if statuses else ""
        if not jobs:
            return ActionResult(action_type="job_list", success=True,
                                message=f"No {label}jobs found.{self._why_no_jobs()}")
        has_errors = any(j.error for j in jobs)
        if has_errors:
            lines = ["| ID | Operation | Status | Started | Error |", "|---|---|---|---|---|"]
            for j in jobs:
                err = _table_cell(j.error)
                lines.append(
                    f"| `{j.id}` | {j.operation} | {self._fmt_job_status(j.status)}"
                    f" | {fmt_ts(str(j.created_at))} | {err} |"
                )
        else:
            lines = ["| ID | Operation | Status | Started |", "|---|---|---|---|"]
            for j in jobs:
                lines.append(
                    f"| `{j.id}` | {j.operation} | {self._fmt_job_status(j.status)} | {fmt_ts(str(j.created_at))} |"
                )
        return ActionResult(action_type="job_list", success=True,
                            message="\n".join(lines))

    async def _do_job_status(self, params: dict) -> ActionResult:
        job_id = (params.get("job_id") or "").strip()
        jobs = await self._fetch_jobs()
        if not jobs:
            return ActionResult(action_type="job_status", success=True,
                                message=f"No jobs found.{self._why_no_jobs()}")

        if job_id:
            job = next((j for j in jobs if j.id == job_id), None)
            if not job:
                return ActionResult(action_type="job_status", success=False,
                                    message=f"Job `{job_id}` not found.")
            lines = [
                f"**Job `{job.id}`**\n",
                f"- **Operation:** {job.operation}",
                f"- **Status:** {self._fmt_job_status(job.status)}",
                f"- **Started:** {fmt_ts(str(job.created_at))}",
            ]
            if job.error:
                lines.append(f"- **Error:** {job.error}")
            result = job.result or {}
            if result.get("pages_created"):
                lines.append(f"- **Pages created:** {', '.join(f'`{p}`' for p in result['pages_created'])}")
            if result.get("pages_updated"):
                lines.append(f"- **Pages updated:** {', '.join(f'`{p}`' for p in result['pages_updated'])}")
            if result.get("pages_flagged"):
                lines.append(f"- **Pages flagged:** {', '.join(f'`{p}`' for p in result['pages_flagged'])}")
            # Lint-specific outcome — without this, a lint job just shows
            # "completed" with no indication a contradiction is still
            # unresolved, or why (see issue #584).
            if "contradictions_resolved" in result or "contradictions_found" in result:
                lines.append(
                    f"- **Contradictions:** {result.get('contradictions_resolved', 0)} resolved, "
                    f"{result.get('contradictions_found', 0)} found"
                )
            for item in result.get("contradictions_unresolved") or []:
                lines.append(f"  - `{item['slug']}` still contradicted: {item['reason']}")
            for slug in result.get("adversarial_gate_skipped_resolve") or []:
                page = self._orch._store.read_page(slug)
                note = (page.unresolved_note if page else None) or (
                    "the adversarial gate blocked auto-resolve"
                )
                lines.append(f"  - `{slug}` still contradicted: {note}")
            if result.get("adversarial_held"):
                lines.append(
                    f"- **Held by adversarial gate (no source conflict):** "
                    f"{', '.join(f'`{s}`' for s in result['adversarial_held'])}"
                )
            if result.get("tokens_used"):
                lines.append(f"- **Tokens used:** {result['tokens_used']}")
            return ActionResult(action_type="job_status", success=True,
                                message="\n".join(lines))

        # No job_id — show table and ask which one
        table_lines = ["| ID | Operation | Status | Started |", "|---|---|---|---|"]
        candidates: list[str] = []
        for j in jobs:
            table_lines.append(
                f"| `{j.id}` | {j.operation} | {self._fmt_job_status(j.status)} | {fmt_ts(str(j.created_at))} |"
            )
            candidates.append(j.id)
        prompt = "Which job would you like to see the status for?"
        message = "\n".join(table_lines) + f"\n\n{prompt}"
        return ActionResult(
            action_type="job_status",
            success=False,
            needs_clarification=True,
            clarify_prompt=prompt,
            clarify_candidates=candidates[:_MAX_CLARIFY_CANDIDATES],
            message=message,
        )


# ── helpers ───────────────────────────────────────────────────────────────────

_CELL_MAX = 160


def _table_cell(value: object, limit: int = _CELL_MAX) -> str:
    """Text made safe for one cell of a markdown table: a newline would end the row and a bare
    ``|`` would start a new cell, so whitespace runs become one space and ``|`` is escaped. A long
    value (a job error can be a whole paragraph) is cut with an ellipsis; the full text stays in
    ``synthadoc jobs status``."""
    text = " ".join(str(value or "").split())
    if len(text) > limit:
        text = text[:limit].rstrip() + "…"
    return text.replace("|", "\\|")


def _format_schedule_list(entries: list) -> str:
    if not entries:
        return "**Scheduled tasks:** none. Add one with `synthadoc schedule add`."
    lines = ["**Scheduled tasks:**\n", "| ID | Command | Cron | Next run | Last result |",
             "|---|---|---|---|---|"]
    for e in entries:
        lines.append(
            f"| `{e.id}` | `{e.op}` | `{e.cron}` "
            f"| {e.next_run or '—'} | {_table_cell(e.last_result) or '—'} |"
        )
    return "\n".join(lines)
