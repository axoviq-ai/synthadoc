# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
from __future__ import annotations

import os
import signal
from pathlib import Path
from typing import Optional

import httpx
import typer

from synthadoc.auth.middleware import UNAUTHENTICATED_DETAIL, UNAVAILABLE_DETAIL
from synthadoc.cli.main import app
from synthadoc.cli._credentials import NoCredential, target_for
from synthadoc.cli._wiki import read_registry_all, resolve_wiki_path


def _stop_wiki(wiki_name: str, *, allow_env: bool = True) -> bool:
    """Stop wiki by name. Returns True if stopped, False if not running. ``allow_env=False``
    is for ``--all``: one wiki's API key must not be sent to every other wiki's port."""
    try:
        path = resolve_wiki_path(wiki_name)
    except Exception:
        typer.echo(f"  {wiki_name}: not found in registry", err=True)
        return False

    # Try POST /shutdown first
    pid_file = path / ".synthadoc" / "server.pid"
    config_path = path / ".synthadoc" / "config.toml"
    refused = False
    no_credential = False
    if config_path.exists():
        try:
            from synthadoc.config import load_config
            cfg = load_config(project_config=config_path)
            target = target_for(path, cfg, allow_env=allow_env)
            resp = httpx.post(f"{target.url}/shutdown", headers=target.headers or None,
                              timeout=5, trust_env=False, verify=target.verify)
            if resp.status_code in (200, 204):
                typer.echo(f"  {wiki_name}: stopped")
                if pid_file.exists():
                    pid_file.unlink(missing_ok=True)
                return True
            # Our own authentication refusal means it is running. Another service on the
            # port can answer 401 or 503 too, so the message has to match.
            refused = (resp.status_code in (401, 503)
                       and resp.json().get("detail") in (UNAUTHENTICATED_DETAIL,
                                                         UNAVAILABLE_DETAIL))
        except NoCredential:
            no_credential = True
        except Exception:
            pass

    # Fallback: kill via PID file
    if pid_file.exists():
        try:
            pid = int(pid_file.read_text().strip())
            os.kill(pid, signal.SIGTERM)
            pid_file.unlink(missing_ok=True)
            typer.echo(f"  {wiki_name}: stopped (via PID {pid})")
            return True
        except (ProcessLookupError, ValueError, OSError, PermissionError):
            pid_file.unlink(missing_ok=True)

    if no_credential:
        how = ("Set SYNTHADOC_API_KEY" if allow_env else
               f"Set SYNTHADOC_API_KEY and run synthadoc stop -w {wiki_name}")
        typer.echo(f"  {wiki_name}: this wiki requires a key and the CLI has no key to send. "
                   f"{how}, or press Ctrl+C in the server's terminal.")
    elif refused:
        typer.echo(f"  {wiki_name}: running, but the server refused the stop request. "
                   "Press Ctrl+C in its terminal.")
    else:
        typer.echo(f"  {wiki_name}: not running")
    return False


@app.command("stop")
def stop_cmd(
    wiki: Optional[str] = typer.Option(None, "--wiki", "-w", help="Wiki name to stop"),
    all_wikis: bool = typer.Option(False, "--all", help="Stop all running wikis"),
):
    """Stop a running wiki server."""
    if all_wikis:
        registry = read_registry_all()
        if not registry:
            typer.echo("No wikis registered.")
            return
        for name in registry:
            _stop_wiki(name, allow_env=False)
        return

    if wiki:
        _stop_wiki(wiki)
        return

    # No args: try resolve from cwd
    from synthadoc.cli._wiki import resolve_wiki
    resolved = resolve_wiki(None)
    if resolved:
        _stop_wiki(resolved)
    else:
        typer.echo("Error: specify -w <wiki> or --all", err=True)
        raise typer.Exit(1)
