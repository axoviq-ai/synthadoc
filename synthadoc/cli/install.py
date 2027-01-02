# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
from __future__ import annotations

import asyncio
import json
import shutil
import sys
from datetime import date
from pathlib import Path
from typing import Optional

import typer

from synthadoc.cli._port import assign_wiki_port as _assign_wiki_port, _DEFAULT_PORT
from synthadoc.cli._wiki import _normalise_wiki_name, extract_purpose_summary
from synthadoc.core.purpose import SHORT_DESCRIPTION_WORDS, no_scope_purpose, scoped_purpose
from synthadoc import errors as E
from synthadoc.cli._ownership import cannot_write, not_writable_hint
from synthadoc.core.citation_backfill import backfill_claim_citations
from synthadoc.core.state_home import state_path

_REGISTRY = state_path("wikis.json")

_DEMOS = {
    "history-of-computing": Path(__file__).parent.parent / "demos" / "history-of-computing",
    "ai-research": Path(__file__).parent.parent / "demos" / "ai-research",
}


def _read_registry() -> dict:
    """Read registry from this module's _REGISTRY path (monkeypatchable in tests)."""
    if _REGISTRY.exists():
        return json.loads(_REGISTRY.read_text(encoding="utf-8"))
    return {}


def resolve_wiki_path(wiki: str) -> Path:
    """Resolve a wiki name or path to an absolute Path via the install registry."""
    wiki = _normalise_wiki_name(wiki)
    registry = _read_registry()
    if wiki in registry:
        return Path(registry[wiki]["path"])
    return Path(wiki)


def _write_registry(data: dict) -> None:
    _REGISTRY.parent.mkdir(parents=True, exist_ok=True)
    _REGISTRY.write_text(json.dumps(data, indent=2), encoding="utf-8", newline="\n")


def _write_origin(wiki_root: Path, *, demo: Optional[str], template: Optional[str],
                  wiki_name: Optional[str] = None) -> None:
    """Write .synthadoc/origin.json recording how this wiki was installed.

    Used by ``templates sync`` and ``plugin upgrade`` in Docker where the
    host registry (~/.synthadoc/wikis.json) is not available.

    ``wiki_name`` is the registry name. Inside a container the wiki folder is always
    ``/wiki``, so ``templates sync`` reads the name back from here to fill the ``<wiki>``
    placeholder in seeds.md instead of writing ``-w wiki``.
    """
    origin: dict[str, str] = {"installed": date.today().isoformat()}
    if wiki_name:
        origin["wiki_name"] = wiki_name
    if demo:
        origin.update({"type": "demo", "name": demo})
    elif template:
        origin.update({"type": "template", "ref": template})
    else:
        origin["type"] = "custom"
    origin_file = wiki_root / ".synthadoc" / "origin.json"
    origin_file.parent.mkdir(parents=True, exist_ok=True)
    origin_file.write_text(json.dumps(origin, indent=2), encoding="utf-8", newline="\n")


def _get_reserved_ports() -> set[int]:
    """Return all ports currently assigned to registered wikis.

    Reads the ``port`` field from each registry entry when present. Falls back
    to parsing ``.synthadoc/config.toml`` for older entries that pre-date port
    tracking.  Missing wikis or unreadable configs are silently skipped.
    """
    import tomllib
    registry = _read_registry()
    ports: set[int] = set()
    for entry in registry.values():
        if "port" in entry:
            ports.add(int(entry["port"]))
            continue
        config_path = Path(entry.get("path", "")) / ".synthadoc" / "config.toml"
        if config_path.exists():
            try:
                data = tomllib.loads(config_path.read_text(encoding="utf-8"))
                p = data.get("server", {}).get("port")
                if p:
                    ports.add(int(p))
            except Exception:
                pass
    return ports


_DOMAIN_MAX_LEN = 48


def _domain_from_name(wiki_name: str) -> str:
    """Derive a display-friendly domain label from the wiki install name.

    Used when neither --domain nor --template is provided so config.toml
    gets a meaningful value instead of the generic "General" fallback.

    "my-investment-wiki"    → "My Investment Wiki"
    "acme-corp-legal"       → "Acme Corp Legal"
    "history-of-computing"  → "History Of Computing"
    """
    return wiki_name.replace("-", " ").replace("_", " ").title()


def _sanitize_domain(domain: str, max_len: int = _DOMAIN_MAX_LEN) -> str:
    """Strip whitespace and truncate at a word boundary if needed.

    Truncation rules:
    - If the character at position max_len is a space (clean word boundary),
      return domain[:max_len] with no trailing space.
    - Otherwise find the last space before max_len and cut there.
    - If there is no space at all (one long word), hard-truncate at max_len.
    """
    domain = domain.strip()
    if not domain or len(domain) <= max_len:
        return domain
    if domain[max_len] == " ":
        return domain[:max_len]
    truncated = domain[:max_len]
    boundary = truncated.rfind(" ")
    return truncated[:boundary] if boundary > 0 else truncated


from synthadoc.cli.main import app  # noqa: E402
from synthadoc.cli._init import (  # noqa: E402
    init_wiki, _CONFIG_TOML, _toml_escape, _AGENTS_MD, _CLAUDE_MD, _GEMINI_MD,
)
from synthadoc.core.template_engine import (  # noqa: E402
    apply_template, get_template_guidelines,
)
from synthadoc.cli._utils import _patch_toml  # noqa: E402
from synthadoc.core.scheduler import Scheduler  # noqa: E402
from synthadoc.cli._uninstall import delete_wiki, forget_name  # noqa: E402
from synthadoc.cli.plugin import (  # noqa: E402
    _install_plugin_into,
    _DATAVIEW_ID,
    _PLUGIN_ID,
    _PLUGIN_SRC,
)




def _at_a_terminal() -> bool:
    """True when a person can be asked a question (also replaced in tests)."""
    return sys.stdin.isatty() and sys.stdout.isatty()


def _refuse_if_short(description: str) -> None:
    words = len(description.split())
    if words >= SHORT_DESCRIPTION_WORDS:
        return
    E.cli_error(
        E.WIKI_INVALID,
        f"The description is too short ({words} {'word' if words == 1 else 'words'}). "
        f"It needs at least {SHORT_DESCRIPTION_WORDS} words: one or two sentences on what the "
        "wiki covers and leaves out.",
        "Run the install again with a fuller --description, or leave --description out to "
        "install with no scope (you can write one later in wiki/purpose.md).",
    )


def _ask_for_description(description: Optional[str], may_ask: bool = True) -> Optional[str]:
    """The description to use, or None for no scope. A description that is given, or typed at the
    prompt, must have enough words or the install stops before anything is created. Without a
    description nothing blocks: at a terminal the person is asked once and Enter skips, and
    without a terminal, or when --domain was given (a deliberate short form), nothing is asked."""
    if description:
        _refuse_if_short(description)
        return description
    if may_ask and _at_a_terminal():
        answer = " ".join(typer.prompt("In one or two sentences, what is this wiki for? "
                                       "(Enter to skip)", default="", show_default=False).split())
        if answer:
            _refuse_if_short(answer)
        return answer or None
    return None


def _write_scope(dest: Path, domain: Optional[str], description: Optional[str]) -> bool:
    """Write wiki/purpose.md for a wiki that was not made from a demo or template. Returns True
    when no scope was set. A domain label alone is too thin to filter sources on (it is often
    narrower than the wiki's real subject), so without a description nothing is filtered."""
    purpose = dest / "wiki" / "purpose.md"
    if description:
        purpose.write_text(scoped_purpose(domain, description), encoding="utf-8", newline="\n")
        return False
    purpose.write_text(no_scope_purpose(domain), encoding="utf-8", newline="\n")
    return True


@app.command("install")
def install_cmd(
    name: str = typer.Argument(help="Name for the new wiki"),
    target: str = typer.Option(..., "--target", "-t", help="Parent directory to install into"),
    demo: bool = typer.Option(False, "--demo", "-d", help="Install from a demo template matching <name>"),
    domain: Optional[str] = typer.Option(
        None, "--domain",
        help=(
            "Knowledge domain label written to config.toml and skill files "
            "(default: derived from --template slug, or from the wiki name). "
            f"Truncated to {_DOMAIN_MAX_LEN} chars at a word boundary when longer."
        ),
    ),
    description: Optional[str] = typer.Option(
        None, "--description",
        help=(
            "Recommended. One or two full sentences (at least 10 words; fewer is refused) on what the wiki covers "
            "and leaves out. It is the source for wiki/purpose.md, the wiki's scope: ingest skips "
            "sources outside it. Without it (and without --template) no scope is set, even with "
            "--domain, which is only a short label, and every source is accepted."
        ),
    ),
    port: Optional[int] = typer.Option(None, "--port", help="Server port (default: auto-detect from 7070)"),
    template: Optional[str] = typer.Option(
        None,
        "--template", "-T",
        help=(
            'Domain template to apply (e.g. finance/investment). '
            'Run "synthadoc templates list" to see all options.'
        ),
    ),
):
    """Create a new wiki, optionally from a demo template.

    Examples:

      synthadoc install my-research --target ~/wikis --description "Papers and notes on battery chemistry: cell types, degradation, and recycling."

      synthadoc install history-of-computing --target ~/wikis --demo
    """
    dest = (Path(target) / name).resolve()

    # Registry check first - same name cannot be installed twice regardless of --target path
    registry = _read_registry()
    if name in registry:
        entry = registry[name]
        kind = f"demo ({entry['demo']})" if entry.get("demo") else "wiki"
        E.cli_error(
            E.WIKI_ALREADY_EXISTS,
            f"'{name}' is already installed as a {kind} at {entry['path']}.",
            f"To reinstall: synthadoc uninstall {name}  then install again.",
        )

    if dest.exists():
        E.cli_error(
            E.WIKI_ALREADY_EXISTS,
            f"'{name}' already exists at {dest} but is not tracked by synthadoc.",
            f"It may be a leftover from a previous install. To remove it:\n"
            f"  rm -rf \"{dest}\"    # Linux / macOS\n"
            f"  Remove-Item -Recurse -Force \"{dest}\"    # Windows PowerShell\n"
            f"Then run install again.",
        )

    if cannot_write(dest.parent):
        E.cli_error(E.WIKI_NOT_WRITABLE, f"Cannot create the wiki in {dest.parent}.",
                    not_writable_hint(dest.parent))

    if demo and template:
        E.cli_error(
            E.WIKI_INVALID,
            "--demo and --template cannot be used together.",
            "Use --demo for built-in demo wikis, or --template for a domain template.",
        )

    description = " ".join(description.split()) if description else None
    if description and (demo or template):
        E.cli_error(
            E.WIKI_INVALID,
            "--description cannot be used with --demo or --template: they come with their own scope.",
            "Edit wiki/purpose.md after the install, or install without --demo and --template.",
        )
    no_scope = False
    if not (demo or template):
        description = _ask_for_description(description, may_ask=domain is None)

    # -- Domain resolution --------------------------------------------------------
    # Priority (highest to lowest):
    #   1. Explicit --domain value from the user (sanitized to max 48 chars).
    #   2. Derived from the --template slug:
    #        "education/corporate-training" → "Corporate Training"
    #        "finance/investment"           → "Investment"
    #   3. Derived from the wiki name argument:
    #        "my-investment-wiki"           → "My Investment Wiki"
    #        "acme-corp-legal"              → "Acme Corp Legal"
    #      This replaces the old "General" fallback so config.toml always holds
    #      a meaningful label even when no template is chosen.
    domain_given = domain is not None
    if domain is None:
        if template:
            slug = template.split("/")[-1]  # last path component
            domain = slug.replace("-", " ").title()
        else:
            domain = _domain_from_name(name)
    else:
        domain = _sanitize_domain(domain)

    # Validate template ref before creating any directories - an invalid ref must
    # not leave an orphaned unregistered directory on disk.
    if template:
        try:
            guidelines = get_template_guidelines(template)
        except (ValueError, FileNotFoundError) as exc:
            E.cli_error(E.WIKI_INVALID, str(exc), 'Run "synthadoc templates list" for available templates.')

    # -- Port resolution -------------------------------------------------------
    if port is not None:
        effective_port = port
    else:
        effective_port = _assign_wiki_port(_get_reserved_ports(), _DEFAULT_PORT)
        if effective_port != _DEFAULT_PORT:
            typer.echo(
                f"Port {_DEFAULT_PORT} is already assigned or in use. "
                f"Using port {effective_port} for '{name}'.\n"
                f"Tip: use --port <N> to override."
            )

    if demo:
        if name not in _DEMOS:
            E.cli_error(
                E.WIKI_DEMO_NOT_FOUND,
                f"No demo template named '{name}'.",
                f"Available demos: {', '.join(_DEMOS)}",
            )
        shutil.copytree(_DEMOS[name], dest, ignore=shutil.ignore_patterns("_*", "__pycache__"))
        # Ensure operational directories exist - the demo template may not include
        # empty dirs (git doesn't track them) and shutil.copytree won't create them.
        (dest / ".synthadoc" / "logs").mkdir(parents=True, exist_ok=True)
        # Write config.toml - .synthadoc/ is git-ignored so it can't be bundled
        # in the demo template; generate it here the same way init_wiki does.
        (dest / ".synthadoc" / "config.toml").write_text(
            _CONFIG_TOML.format(domain=domain, port=effective_port,
                                display_name=_toml_escape(dest.name)),
            encoding="utf-8", newline="\n",
        )
        # The demo's pages already carry ^[file:lines] citations but the audit database is
        # new and empty, so the provenance view would show none of them. Read them back.
        try:
            asyncio.run(backfill_claim_citations(dest))
        except Exception as exc:
            typer.echo(f"Warning: could not fill provenance for the demo pages ({exc}). "
                       f"Run: synthadoc audit backfill-citations -w {name}", err=True)
    else:
        init_wiki(dest, domain, port=effective_port)
        no_scope = _write_scope(dest, domain if domain_given else None, description)

    if template:
        # `guidelines` already resolved before init_wiki - ref is valid at this point

        # Overwrite skill files with domain-specific guidelines
        skill_kw = dict(domain=domain, guidelines=guidelines, port=effective_port)
        for fname, tmpl in [
            ("AGENTS.md", _AGENTS_MD),
            ("CLAUDE.md", _CLAUDE_MD),
            ("GEMINI.md", _GEMINI_MD),
        ]:
            (dest / fname).write_text(tmpl.format(**skill_kw), encoding="utf-8", newline="\n")

        try:
            apply_template(dest, template, wiki_name=name)
        except ValueError as exc:
            E.cli_error(E.WIKI_INVALID, str(exc), 'Run "synthadoc templates list" for available templates.')
        except FileNotFoundError as exc:
            E.cli_error(E.WIKI_INVALID, f"Template '{template}' is missing a required file: {exc}", "")

        # Enable staging: all new ingests land in candidates/ for review
        _patch_toml(
            dest / ".synthadoc" / "config.toml",
            "ingest",
            {"staging_policy": "all"},
        )

        # Pre-register weekly maintenance schedule (no-op until content is ingested)
        try:
            sched = Scheduler(wiki=name, wiki_root=str(dest))
            sched.add(op="lint run", cron="0 2 * * 0")   # weekly Sunday 2am
            sched.add(op="scaffold", cron="0 3 * * 0")   # weekly Sunday 3am
        except Exception:
            pass  # scheduler DB may not exist until first server run - non-fatal

    registry = _read_registry()
    registry[name] = {
        "path": str(dest),
        "demo": name if demo else None,
        "installed": date.today().isoformat(),
        "port": effective_port,
        "purpose_summary": extract_purpose_summary(dest),
        **({"category": template.split("/")[0], "template": template.split("/")[1]}
           if template else {}),
    }
    _write_registry(registry)
    _write_origin(dest, demo=name if demo else None, template=template, wiki_name=name)

    # -- Obsidian plugin -------------------------------------------------------
    _plugin_ok = False
    _dataview_status = "skipped"
    if _PLUGIN_SRC.exists():
        copied = _install_plugin_into(dest)
        if copied:
            from synthadoc.cli.plugin import (
                _install_dataview,
                _update_community_plugins,
                _set_reading_view_default,
                _patch_workspace_reading_view,
            )
            _dataview_status = _install_dataview(dest)
            _update_community_plugins(dest, _DATAVIEW_ID, _PLUGIN_ID)
            _set_reading_view_default(dest)
            _patch_workspace_reading_view(dest)
            _plugin_ok = True

    typer.echo(f"Wiki '{name}' installed.")
    typer.echo(f"  Port   {effective_port}")
    if _plugin_ok:
        if _dataview_status in ("installed", "skipped"):
            typer.echo(f"  Plugin Obsidian plugin ready")
        else:
            typer.echo(f"  Plugin Obsidian plugin installed")
            typer.echo(f"  Warn   Dataview unavailable (GitHub unreachable).")
            typer.echo(f"         To complete setup: synthadoc plugin install -w {name}")
    if not demo:
        typer.echo()
        typer.echo(f"Next steps:")
        typer.echo(f"  1. Edit {name}/.synthadoc/config.toml - set your LLM provider and API key")
        typer.echo(f"     (or use a coding tool provider like Opencode / Claude Code - no API key needed)")
        typer.echo(f"  2. Set as default wiki:   synthadoc use {name}")
        typer.echo(f"  3. Start the server:      synthadoc serve")
        if template:
            typer.echo(f"  4. Open seeds.md - starter ingest commands and first-steps checklist")
            typer.echo(f"     Obsidian: launch app, open vault at  {dest}")
            typer.echo(f"               then open seeds.md from the file pane")
            typer.echo(f"     Editor:   {dest / 'seeds.md'}")
            typer.echo(f"  5. Generate index:        synthadoc scaffold")
        else:
            typer.echo(f"  4. Ingest your sources:   synthadoc ingest <file>")
            typer.echo(f"  5. Generate index:        synthadoc scaffold")
        if no_scope:
            typer.echo()
            typer.echo(f"No scope is set yet, so every source is accepted. To set one, edit "
                       f"{name}/wiki/purpose.md.")
            typer.echo(f"(A new wiki can take it at install: --description \"what this wiki is for\".)")

    if template:
        typer.echo()
        typer.echo(f"  Template: {template}")
        typer.echo(f"  Staging:  enabled (all ingests land in candidates/ for review)")
        typer.echo(f"  Schedule: weekly lint + scaffold registered (active after first serve)")


@app.command("list")
def list_cmd():
    """List all installed wikis."""
    registry = _read_registry()
    if not registry:
        typer.echo("No wikis installed. Run 'synthadoc install' to create one.")
        return

    show_type = any(e.get("category") for e in registry.values())

    if show_type:
        typer.echo(f"{'NAME':<30}  {'INSTALLED':<12}  {'PORT':<6}  TYPE")
        typer.echo("-" * 70)
        for name, entry in registry.items():
            cat = entry.get("category", "")
            tmpl = entry.get("template", "")
            if cat and tmpl:
                type_col = f"{cat}/{tmpl}"
            elif entry.get("demo"):
                type_col = "demo"
            else:
                type_col = "-"
            installed = entry.get("installed", "")
            port_str = str(entry["port"]) if entry.get("port") else "-"
            typer.echo(f"{name:<30}  {installed:<12}  {port_str:<6}  {type_col}")
    else:
        for name, entry in registry.items():
            demo_tag = "  [demo]" if entry.get("demo") else ""
            installed = entry.get("installed", "")
            port_str = f"  port: {entry['port']}" if entry.get("port") else ""
            typer.echo(f"{name:<30}  installed: {installed}{port_str}{demo_tag}")


def _find_wiki_at_default_location(name: str) -> Optional[Path]:
    """Return ~/wikis/<name> if it looks like a valid wiki (has .synthadoc/config.toml), else None."""
    candidate = Path.home() / "wikis" / name
    if candidate.exists() and (candidate / ".synthadoc" / "config.toml").exists():
        return candidate
    return None


@app.command("uninstall")
def uninstall_cmd(
    name: str = typer.Argument(help="Name of the wiki to remove"),
):
    """Permanently delete an installed wiki, with its keys, users and cross-wiki links.

    Requires two confirmations: a y/N prompt followed by typing the wiki name.
    There is no --yes flag - this operation is irreversible.
    """
    name = _normalise_wiki_name(name)
    registry = _read_registry()

    if name not in registry:
        # Not in host registry — may be a Docker-installed wiki whose registry
        # lived only inside the (now gone) container. Check the default location.
        candidate = _find_wiki_at_default_location(name)
        if candidate is not None:
            typer.echo(
                f"Wiki '{name}' is not registered on this host (it was likely installed "
                f"via Docker).\nThe wiki folder was found at: {candidate}"
            )
            typer.confirm(
                f"\nDelete wiki '{name}' at {candidate} and all its contents?",
                abort=True,
            )
            typed = typer.prompt(f"Type '{name}' to confirm permanent deletion")
            if typed != name:
                typer.echo("Name did not match - aborted. Nothing was deleted.")
                raise typer.Exit(1)
            delete_wiki(name, candidate, registry)
            typer.echo(f"Wiki '{name}' removed.")
            raise typer.Exit(0)

        E.cli_error(
            E.WIKI_NOT_REGISTERED,
            f"Wiki '{name}' is not in the registry.",
            f"It may have already been uninstalled or was never installed via `synthadoc install`.\n"
            f"If the directory still exists, remove it manually:\n"
            f"  rm -rf <path-to-wiki>    # Linux / macOS\n"
            f"  Remove-Item -Recurse -Force <path-to-wiki>    # Windows PowerShell",
        )

    dest = Path(registry[name]["path"])

    if not dest.exists():
        # Registered path is stale (e.g. Docker container path vs. host path mismatch).
        # Check the default location before giving up.
        candidate = _find_wiki_at_default_location(name)
        if candidate is not None:
            typer.echo(
                f"Wiki '{name}' was registered at {dest} which no longer exists.\n"
                f"The wiki folder was found at: {candidate}\n"
                f"(This can happen when a Docker-installed wiki used a different path.)"
            )
            typer.confirm(
                f"\nDelete wiki '{name}' at {candidate} and all its contents?",
                abort=True,
            )
            typed = typer.prompt(f"Type '{name}' to confirm permanent deletion")
            if typed != name:
                typer.echo("Name did not match - aborted. Nothing was deleted.")
                raise typer.Exit(1)
            delete_wiki(name, candidate, registry)
            del registry[name]
            _write_registry(registry)
            typer.echo(f"Wiki '{name}' removed.")
            raise typer.Exit(0)

        typer.echo(f"Wiki '{name}' no longer exists on disk - removing from registry.")
        del registry[name]
        _write_registry(registry)
        forget_name(name)
        raise typer.Exit(0)

    # First confirmation
    typer.confirm(
        f"Delete wiki '{name}' at {dest} and all its contents?",
        abort=True,
    )

    # Second confirmation - must type the exact name
    typed = typer.prompt(f"Type '{name}' to confirm permanent deletion")
    if typed != name:
        typer.echo("Name did not match - aborted. Nothing was deleted.")
        raise typer.Exit(1)

    delete_wiki(name, dest, registry)
    del registry[name]
    _write_registry(registry)
    typer.echo(f"Wiki '{name}' removed.")
