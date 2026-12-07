# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
from __future__ import annotations

from typing import Optional

import typer

from synthadoc.cli._http import get, post
from synthadoc.cli._wiki import resolve_wiki
from synthadoc.storage.wiki import LifecycleState, TriggerSource
from synthadoc.utils import fmt_ts

lifecycle_app = typer.Typer(name="lifecycle", help="Manage page lifecycle states.")


def _transition_cmd(slug: str, to_state: str, wiki: str, reason: str,
                     superseded_by: Optional[str] = None) -> None:
    body = {"slug": slug, "to_state": to_state, "reason": reason}
    if superseded_by:
        body["superseded_by"] = superseded_by
    result = post(wiki, "/lifecycle/transition", body)
    if "slug" in result:  # success: {slug, from_state, to_state, timestamp}
        typer.echo(f"  {slug}: {result['from_state']} -> {result['to_state']}")
        affected = result.get("cascade_links_removed_from", [])
        if affected:
            typer.echo(
                f"  Cascade: [[{slug}]] removed from {len(affected)} page(s): "
                + ", ".join(affected)
            )
    else:
        typer.echo(f"  Error: {result.get('detail', 'unknown error')}", err=True)
        raise typer.Exit(1)


@lifecycle_app.command("activate")
def lifecycle_activate(
    slug: str = typer.Argument(..., help="Page slug to activate"),
    wiki: Optional[str] = typer.Option(None, "--wiki", "-w"),
    reason: str = typer.Option(..., "--reason", help="Reason for activation (required)"),
) -> None:
    """Promote a draft page to active."""
    _transition_cmd(slug, LifecycleState.ACTIVE, resolve_wiki(wiki), reason)


@lifecycle_app.command("archive")
def lifecycle_archive(
    slug: str = typer.Argument(..., help="Page slug to archive"),
    wiki: Optional[str] = typer.Option(None, "--wiki", "-w"),
    reason: str = typer.Option(..., "--reason", help="Reason for archiving (required)"),
    superseded_by: Optional[str] = typer.Option(
        None, "--superseded-by", help="Slug of the page that replaces this one"
    ),
) -> None:
    """Archive a page (retain for reference)."""
    _transition_cmd(slug, LifecycleState.ARCHIVED, resolve_wiki(wiki), reason,
                     superseded_by=superseded_by)


@lifecycle_app.command("restore")
def lifecycle_restore(
    slug: str = typer.Argument(..., help="Page slug to restore"),
    wiki: Optional[str] = typer.Option(None, "--wiki", "-w"),
    reason: str = typer.Option(..., "--reason", help="Reason for restoring (required)"),
) -> None:
    """Restore an archived page to draft."""
    _transition_cmd(slug, LifecycleState.DRAFT, resolve_wiki(wiki), reason)


@lifecycle_app.command("log")
def lifecycle_log(
    slug: Optional[str] = typer.Argument(None, help="Page slug (omit for all pages)"),
    wiki: Optional[str] = typer.Option(None, "--wiki", "-w"),
    state: Optional[str] = typer.Option(None, "--state", help="Filter by to_state"),
    limit: int = typer.Option(50, "--limit"),
    offset: int = typer.Option(0, "--offset"),
) -> None:
    """Show lifecycle event history."""
    params: dict = {"limit": limit, "offset": offset}
    if slug:
        params["slug"] = slug
    if state:
        params["to_state"] = state
    result = get(resolve_wiki(wiki), "/lifecycle/events", **params)
    events = result.get("events", [])
    if not events:
        typer.echo("No lifecycle events found.")
        return
    typer.echo(f"{'Slug':<25} {'From':<14} {'To':<14} {'By':<12} {'Timestamp':<22} Reason")
    typer.echo("-" * 100)
    for e in events:
        typer.echo(
            f"{e['slug']:<25} {(e['from_state'] or 'null'):<14} {e['to_state']:<14}"
            f" {e['triggered_by']:<12} {fmt_ts(e['timestamp'], fmt='%Y-%m-%d %H:%M:%S'):<22} {e.get('reason', '')}"
        )


@lifecycle_app.command("history")
def lifecycle_history(
    slug: str = typer.Argument(..., help="Page slug"),
    wiki: Optional[str] = typer.Option(None, "--wiki", "-w"),
    index: Optional[int] = typer.Option(None, "--index", help="Snapshot index (1 = newest)"),
    show_content: bool = typer.Option(False, "--show-content", help="Print full snapshot body"),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable JSON output"),
) -> None:
    """List content snapshots for a page, or view a specific one."""
    params: dict = {}
    if index is not None:
        params["index"] = index
        if show_content:
            params["include_content"] = "true"

    result = get(resolve_wiki(wiki), f"/pages/{slug}/history", **params)

    if as_json:
        import json as _json
        typer.echo(_json.dumps(result, indent=2))
        return

    if index is not None:
        # Single snapshot view
        ts = fmt_ts(result.get("timestamp"), fmt="%Y-%m-%d %H:%M:%S")
        typer.echo(f"Snapshot {result['index']}  {ts}  {result.get('from_state','?')} -> {result['to_state']}")
        typer.echo(f"Reason: {result.get('reason', '')}")
        typer.echo(f"Content: {result.get('content_length', 0):,} chars")
        if show_content and "content" in result:
            typer.echo("\n" + result["content"])
        return

    # List view
    snapshots = result.get("snapshots", [])
    if not snapshots:
        typer.echo(f"No snapshots recorded for '{slug}'.")
        return
    typer.echo(f"{'Index':>5}  {'Timestamp':<20}  {'From -> To':<28}  {'Content':<16}  Reason")
    typer.echo("-" * 100)
    for s in snapshots:
        ts = fmt_ts(s.get("timestamp"), fmt="%Y-%m-%d %H:%M:%S")
        transition = f"{s.get('from_state') or 'null'} -> {s['to_state']}"
        chars = f"{s.get('content_length', 0):,} chars"
        reason = (s.get("reason") or "")[:40]
        typer.echo(f"{s['index']:>5}  {ts:<20}  {transition:<28}  {chars:<16}  {reason}")


@lifecycle_app.command("rollback")
def lifecycle_rollback(
    slug: str = typer.Argument(..., help="Page slug to restore"),
    wiki: Optional[str] = typer.Option(None, "--wiki", "-w"),
    index: int = typer.Option(..., "--index", help="Snapshot index to restore (1 = newest)"),
    reason: str = typer.Option(..., "--reason", help="Reason for rollback (required)"),
) -> None:
    """Restore page content to a previous snapshot. State is unchanged."""
    result = post(resolve_wiki(wiki), f"/pages/{slug}/rollback", {
        "index": index,
        "reason": reason,
    })
    ts = fmt_ts(result.get("snapshot_timestamp"), fmt="%Y-%m-%d %H:%M:%S")
    typer.echo(f"Rolled back {slug} to snapshot {index} ({ts})")
    typer.echo(f"Restored {result.get('restored_chars', 0):,} chars.")
    rb_idx = result.get("rollback_event_index")
    if rb_idx:
        typer.echo(f"Pre-rollback content saved as snapshot {rb_idx}. Use --index {rb_idx} to undo.")
