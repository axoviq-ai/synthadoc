# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
from __future__ import annotations

import webbrowser
from urllib.parse import urlparse
from typing import Optional

import httpx
import typer

from synthadoc.cli.main import app


@app.command("web")
def web_cmd(
    wiki: Optional[str] = typer.Option(None, "--wiki", "-w",
        help="Wiki name. Omit when a default wiki is set with `synthadoc use`."),
    no_browser: bool = typer.Option(False, "--no-browser",
        help="Print the URL without opening a browser tab."),
):
    """Open the web chat UI for a wiki in your browser.

    The port is read from the wiki's config — no need to remember it:

        synthadoc web -w history-of-computing
        synthadoc web          # when `synthadoc use` is set
    """
    from synthadoc.cli._wiki import resolve_wiki
    from synthadoc.cli._http import server_local, _no_server
    wiki = resolve_wiki(wiki)
    local, _cfg = server_local(wiki)
    base = local.url
    try:
        httpx.get(f"{base}/", timeout=2, verify=local.verify, trust_env=False)
    except httpx.ConnectError:
        _no_server(wiki)
    except httpx.RequestError:
        pass  # connected but transport issue — server is running, proceed
    url = f"{base}/app"
    if not local.verify:
        port = urlparse(base).port
        typer.echo("This server uses HTTPS. Its certificate names the address people use to reach it, "
                   "not 127.0.0.1, so a browser opened here would warn about the name: browser not opened.")
        typer.echo("Open the web UI at the name on the certificate:")
        typer.echo(f"  self-signed or lab certificate:  https://localhost:{port}/app")
        typer.echo("  behind a proxy or a real name:   https://wiki.example.com/app")
        return
    typer.echo(f"Opening Synthadoc web UI at {url}")
    if not no_browser:
        webbrowser.open(url)
    else:
        typer.echo("(--no-browser: browser not opened)")
