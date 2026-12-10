# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
from __future__ import annotations

import re as _re
from typing import Optional

import typer

from synthadoc.cli.main import app
from synthadoc.cli._http import get, get_stream, post

# Queries that route to the agentic workflow (orchestrate action).
# These need a much longer server timeout and interactive confirm handling.
_WORKFLOW_RE = _re.compile(
    r"\bre.?ingest\b|\bstale\s+pages?\b|\borchestrat|\bagentic\s+workflow"
    r"|\bcontradiction.{0,30}\bresolv|\bresolv.{0,30}\bcontradict"
    r"|\bfix\s+contradicted\b|\bcontradiction\s+resolver\b",
    _re.IGNORECASE,
)
_WORKFLOW_TIMEOUT = 3600  # seconds — contradiction resolver can run for up to 1 hour


def print_cross_wiki_result(result: dict, wiki: str) -> None:
    """Print a cross-wiki query result: answer, citations, offline warning, skip footnote."""
    typer.echo(result["answer"])
    if result.get("citations"):
        typer.echo("\nSources: " + ", ".join(f"[[{c}]]" for c in result["citations"]))
    if result.get("cross_wiki_offline"):
        offline = ", ".join(result["cross_wiki_offline"])
        typer.echo(f"\n⚠  {offline} offline — results from available wikis only.")
        typer.echo(f"   Run `synthadoc serve --all --background` to include them.")
    if result.get("routing_warning"):
        typer.echo(f"\n⚠  {result['routing_warning']}")
    if result.get("cross_wiki_skipped"):
        typer.echo(f"\n[Ran on {wiki} only — {result.get('cross_wiki_skip_reason', 'operation detected')}]")
    if result.get("knowledge_gap") and result.get("suggested_searches"):
        typer.echo(_format_gap_callout(result["suggested_searches"], wiki))


def _format_gap_callout(suggested_searches: list[str], wiki: str) -> str:
    """Build the Obsidian [!tip] callout for a knowledge gap."""
    terminal_cmds = "\n".join(
        f'synthadoc ingest "search for: {s}" -w {wiki}'
        for s in suggested_searches
    )
    return (
        "\n---\n\n"
        "> [!tip] Knowledge Gap Detected\n"
        "> Your wiki doesn't have enough on this topic yet. Enrich it with a web search:\n"
        ">\n"
        "> **From Obsidian:** Open Command Palette (`Cmd+P` / `Ctrl+P`) "
        "→ **Synthadoc: Ingest...** → Web search tab\n"
        ">\n"
        "> **From the terminal:**\n"
        "> ```bash\n"
        + "\n".join(f"> {cmd}" for cmd in terminal_cmds.splitlines()) + "\n"
        "> ```\n"
        ">\n"
        "> After ingesting, re-run your query to get a richer answer."
    )


def _stream_query(wiki: str, question: str, no_cache: bool, timeout: int | None) -> None:
    """Stream the query response via SSE and print tokens as they arrive."""
    citations = []
    suggested = []
    knowledge_gap = False
    params: dict = {"q": question}
    if timeout is not None:
        params["timeout_seconds"] = timeout
    if no_cache:
        params["no_cache"] = "true"
    try:
        for event_name, data in get_stream(wiki, "/query/stream", timeout=timeout, **params):
            if event_name == "token":
                typer.echo(data.get("text", ""), nl=False)
            elif event_name == "tool_progress":
                msg = data.get("message", "")
                if msg:
                    typer.echo(f"  {msg}", err=True)
            elif event_name == "confirm_request":
                _handle_confirm(wiki, data)
            elif event_name == "scoped_edit_confirm":
                _handle_scoped_confirm(wiki, data)
            elif event_name == "citations":
                citations = data.get("citations", [])
            elif event_name == "gap":
                knowledge_gap = True
                suggested = data.get("suggested_searches", [])
            elif event_name == "error":
                msg = data.get("message", "unknown error")
                typer.echo(f"\nError: {msg}", err=True)
                if "timed out" in msg.lower() and not _WORKFLOW_RE.search(question):
                    _hint_t = (timeout * 2) if timeout is not None else 240
                    typer.echo(
                        f"Tip: local models on CPU-only machines are significantly slower than GPU-accelerated "
                        f"or cloud inference. Pass --timeout {_hint_t} to allow more time, or switch to a "
                        f"cloud provider (e.g. gemini-2.5-flash-lite is free).",
                        err=True,
                    )
                return
    except (typer.Exit, SystemExit):
        raise
    except Exception as _exc:
        typer.echo(f"\nError: stream interrupted ({type(_exc).__name__}: {_exc})", err=True)
    typer.echo("")  # newline after streamed tokens
    if citations:
        typer.echo("\nSources: " + ", ".join(f"[[{c}]]" for c in citations))
    if knowledge_gap and suggested:
        typer.echo(_format_gap_callout(suggested, wiki)) # type: ignore


def _stream_cross_wiki_query(
    wiki: str, question: str, no_cache: bool = False, timeout: int | None = None
) -> None:
    """Stream a cross-wiki query via SSE, handling cross-wiki-specific events."""
    citations: list[str] = []
    cross_wiki_offline: list[str] = []
    cross_wiki_skipped = False
    cross_wiki_skip_reason = ""
    routing_warning = ""
    knowledge_gap = False
    suggested: list[str] = []
    params: dict = {"q": question}
    if timeout is not None:
        params["timeout_seconds"] = timeout
    if no_cache:
        params["no_cache"] = "true"
    try:
        for event_name, data in get_stream(wiki, "/cross-wiki/query/stream", timeout=timeout, **params):
            if event_name == "token":
                typer.echo(data.get("text", ""), nl=False)
            elif event_name == "wikis_querying":
                wikis = data.get("wikis", [])
                if wikis:
                    typer.echo(f"Searching: {', '.join(wikis)}...", err=True)
            elif event_name == "wikis_result":
                responded = data.get("responded", [])
                offline = data.get("offline", [])
                if offline:
                    typer.echo(
                        f"Searched: {', '.join(responded)} · {', '.join(offline)} offline",
                        err=True,
                    )
            elif event_name == "tool_progress":
                msg = data.get("message", "")
                if msg:
                    typer.echo(f"  {msg}", err=True)
            elif event_name == "citations":
                citations = data.get("citations", []) # type: ignore
            elif event_name == "gap":
                knowledge_gap = True
                suggested = data.get("suggested_searches", []) # type: ignore
            elif event_name == "done":
                cross_wiki_offline = data.get("cross_wiki_offline", []) # type: ignore
                cross_wiki_skipped = data.get("cross_wiki_skipped", False)
                cross_wiki_skip_reason = data.get("cross_wiki_skip_reason", "")
                routing_warning = data.get("routing_warning", "")
            elif event_name == "error":
                msg = data.get("message", "unknown error")
                typer.echo(f"\nError: {msg}", err=True)
                return
    except (typer.Exit, SystemExit):
        raise
    except Exception as _exc:
        typer.echo(f"\nError: stream interrupted ({type(_exc).__name__}: {_exc})", err=True)
    typer.echo("")  # newline after streamed tokens
    if citations:
        typer.echo("\nSources: " + ", ".join(f"[[{c}]]" for c in citations))
    if cross_wiki_offline:
        offline_str = ", ".join(cross_wiki_offline)
        typer.echo(f"\n⚠  {offline_str} offline — results from available wikis only.")
        typer.echo(f"   Run `synthadoc serve --all --background` to include them.")
    if routing_warning:
        typer.echo(f"\n⚠  {routing_warning}")
    if cross_wiki_skipped:
        typer.echo(f"\n[Ran on {wiki} only — {cross_wiki_skip_reason or 'operation detected'}]")
    if knowledge_gap and suggested:
        typer.echo(_format_gap_callout(suggested, wiki))


def _handle_confirm(wiki: str, data: dict) -> None:
    """Print a confirmation prompt and POST the user's response to /action/confirm.

    The ``diff`` field (unified diff string) is included in the SSE payload by
    tool_propose_and_apply so the web UI can render a diff viewer.  The CLI
    prints it before the prompt so users see what changed before approving.
    """
    message = data.get("message", "Proceed?")
    session_id = data.get("session_id", "")
    run_id = data.get("run_id", "")
    yes_label = data.get("yes_label", "Yes")
    no_label = data.get("no_label", "No")
    diff = data.get("diff", "")
    typer.echo(f"\n{message}")
    if diff:
        typer.echo("\n  Changes:\n")
        for line in diff.splitlines():
            typer.echo(f"  {line}")
        typer.echo("")
    response = typer.prompt(f"  [{yes_label}/{no_label}]", default="y", prompt_suffix=" > ")
    confirmed = response.strip().lower() in ("y", "yes", yes_label.lower())
    if session_id:
        try:
            post(wiki, "/action/confirm", {"session_id": session_id, "run_id": run_id, "confirmed": confirmed})
        except Exception:
            pass  # Confirm gate will time out on the server if the POST fails


def _handle_scoped_confirm(wiki: str, data: dict) -> None:
    """Print a scoped-edit block summary and POST the response to /action/confirm-scoped.

    The ``scoped_edit_confirm`` SSE event carries applied/rejected blocks.
    The CLI lists each applied block (old_text → new_text, truncated to 60
    characters), prompts for approval, then POSTs to the confirm-scoped gate
    using the same HTTP client as :func:`_handle_confirm`.
    """
    session_id = data.get("session_id", "")
    run_id = data.get("run_id", "")
    header_message = data.get("header_message", "Edits ready")
    blocks = data.get("blocks", [])
    applied = [b for b in blocks if b.get("status") == "applied"]

    typer.echo(f"\n{header_message}")
    if applied:
        typer.echo(f"  {len(applied)} edit(s) to apply:")
        for b in applied:
            old_raw = (b.get("old_text") or "").replace("\n", " ")
            new_raw = (b.get("new_text") or "").replace("\n", " ")
            old_snippet = old_raw[:60] + ("…" if len(old_raw) > 60 else "")
            new_snippet = new_raw[:60] + ("…" if len(new_raw) > 60 else "")
            typer.echo(f"    \"{old_snippet}\" → \"{new_snippet}\"")

    n = len(applied)
    response = typer.prompt(f"  Apply all {n} edit(s)? [y/N]", default="n", prompt_suffix=" > ")
    confirmed = response.strip().lower() in ("y", "yes")

    if session_id:
        try:
            post(wiki, "/action/confirm-scoped", {
                "session_id": session_id,
                "run_id": run_id,
                "confirmed": confirmed,
                "mode": "blocks",
                "included_block_ids": [b["id"] for b in applied] if confirmed else [],
                "page_body": None,
            })
        except Exception:
            pass  # Confirm gate will time out on the server if the POST fails


@app.command("query")
def query_cmd(
    question: str = typer.Argument(..., help="Question to ask the wiki"),
    save: bool = typer.Option(False, "--save", help="Save answer as wiki page"),
    wiki: Optional[str] = typer.Option(None, "--wiki", "-w"),
    timeout: Optional[int] = typer.Option(None, "--timeout", help="Seconds to wait for the LLM (default: client_stream_timeout_seconds from config, typically 120; increase for slow providers)"),
    no_stream: bool = typer.Option(False, "--no-stream", help="Use blocking endpoint (for scripts/pipes)"),
    no_cache: bool = typer.Option(False, "--no-cache", help="Skip cache, always call LLM"),
    cross_wiki: bool = typer.Option(False, "--cross-wiki", help="Query across all relevant registered wikis"),
):
    """Query the wiki. Requires synthadoc serve to be running."""
    from synthadoc.cli._wiki import resolve_wiki
    wiki = resolve_wiki(wiki)
    if _WORKFLOW_RE.search(question) and (timeout is None or timeout < _WORKFLOW_TIMEOUT):
        timeout = _WORKFLOW_TIMEOUT
    if no_stream:
        if cross_wiki:
            result = post(wiki, "/cross-wiki/query", {"question": question, "history": []}, timeout=timeout, llm=True)
            print_cross_wiki_result(result, wiki)
            return
        params: dict = {"q": question}
        if timeout is not None:
            params["timeout_seconds"] = timeout
        if no_cache:
            params["no_cache"] = "true"
        result = get(wiki, "/query", timeout=timeout, **params)
        typer.echo(result["answer"])
        if result.get("citations"):
            typer.echo("\nSources: " + ", ".join(f"[[{c}]]" for c in result["citations"]))
        if result.get("knowledge_gap") and result.get("suggested_searches"):
            typer.echo(_format_gap_callout(result["suggested_searches"], wiki))
    else:
        if cross_wiki:
            _stream_cross_wiki_query(wiki, question, no_cache=no_cache, timeout=timeout)
            return
        _stream_query(wiki, question, no_cache=no_cache, timeout=timeout)
