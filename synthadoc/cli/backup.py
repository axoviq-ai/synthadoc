# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
from __future__ import annotations

import zipfile
from datetime import date
from pathlib import Path
from typing import Optional

import typer

from synthadoc import __version__
from synthadoc.cli.main import app
from synthadoc.cli.install import (
    resolve_wiki_path,
    _read_registry,
    _write_registry,
    _get_reserved_ports,
    _DEMOS,
)
from synthadoc.cli._port import assign_wiki_port, _DEFAULT_PORT
from synthadoc.cli._wiki import resolve_wiki, _raise_wiki_not_registered
from synthadoc.core.backup_engine import (
    create_backup,
    mkdir_private,
    mkdir_restored,
    short_wiki_name,
    read_manifest,
    validate_manifest,
    verify_checksum,
    extract_backup,
    rewrite_config,
)
from synthadoc.core.cache import CACHE_VERSION
from synthadoc.storage.log import DB_SCHEMA_VERSION
from synthadoc import errors as E


@app.command("backup")
def backup_cmd(
    wiki: Optional[str] = typer.Option(None, "--wiki", "-w"),
    output: str = typer.Option(".", "--output", "-o", help="Directory to write the backup zip"),
    no_sources: bool = typer.Option(False, "--no-sources", help="Exclude raw_sources/"),
    no_exports: bool = typer.Option(False, "--no-exports", help="Exclude exports/"),
    no_cache: bool = typer.Option(False, "--no-cache", help="Exclude cache.db"),
) -> None:
    """Backup a wiki domain to a portable compressed zip file.

    \b
    Examples:
      synthadoc backup -w history-of-computing
      synthadoc backup -w history-of-computing --output ~/backups --no-sources
    """
    wiki_name = resolve_wiki(wiki)
    wiki_root = resolve_wiki_path(wiki_name)

    if not (wiki_root / ".synthadoc" / "config.toml").exists():
        _raise_wiki_not_registered(wiki_name, "Run 'synthadoc list' to see registered wikis.")

    output_dir = Path(output).resolve()
    mkdir_private(output_dir)

    typer.echo(f"Backing up '{wiki_name}'...")

    zip_path = create_backup(
        wiki_root=wiki_root,
        output_dir=output_dir,
        wiki_name=wiki_name,
        synthadoc_version=__version__,
        db_schema_version=DB_SCHEMA_VERSION,
        cache_version=CACHE_VERSION,
        include_sources=not no_sources,
        include_exports=not no_exports,
        include_cache=not no_cache,
    )

    size_mb = zip_path.stat().st_size / 1_048_576
    manifest = read_manifest(zip_path)
    typer.echo(f"\nOK {zip_path.name}  ({size_mb:.1f} MB)")
    typer.echo(f"  Pages:    {manifest.get('page_count', '?')}")
    typer.echo(f"  Sources:  {'excluded  (use --no-sources to skip next time)' if no_sources else 'included'}")
    typer.echo(f"  Exports:  {'excluded' if no_exports else 'included'}")
    typer.echo(f"  Cache:    {'excluded' if no_cache else 'included'}")
    typer.echo(f"  Path:     {zip_path}")


@app.command("restore")
def restore_cmd(
    backup_file: str = typer.Argument(help="Path to the backup zip file"),
    name: Optional[str] = typer.Option(None, "--name", help="Override wiki name on restore"),
    target: Optional[str] = typer.Option(None, "--target", "-t", help="Parent directory for the restored wiki (default: same folder as the zip)"),
    port: Optional[int] = typer.Option(None, "--port", help="Override server port"),
    force: bool = typer.Option(False, "--force", help="Extract over a folder that already holds a wiki (files not in the backup stay)"),
    skip_server_check: bool = typer.Option(
        False, "--skip-server-check",
        help="With --force: go ahead when the only sign of a server is a program answering on the "
             "wiki's port, or a lock file this account cannot read. A server that holds the wiki's "
             "lock is never skipped: stop it."),
) -> None:
    """Restore a wiki domain from a backup zip.

    \b
    Examples:
      synthadoc restore synthadoc-backup-history-of-computing-20260624.zip
      synthadoc restore backup.zip --name my-wiki --target ~/wikis --port 7071
    """
    zip_path = Path(backup_file).resolve()
    if not zip_path.exists():
        E.cli_error(E.WIKI_NOT_FOUND, f"Backup file not found: {zip_path}", "")

    # Read and validate manifest
    try:
        manifest = read_manifest(zip_path)
    except Exception as exc:
        E.cli_error(E.WIKI_INVALID, f"Cannot read manifest: {exc}", "")

    try:
        validate_manifest(manifest, DB_SCHEMA_VERSION)
    except ValueError as exc:
        E.cli_error(E.BACKUP_INCOMPATIBLE, str(exc), "")

    if not verify_checksum(zip_path, manifest.get("checksum_sha256", "")):
        E.cli_error(
            E.WIKI_INVALID,
            "Backup checksum mismatch - archive may be corrupted.",
            "Use a fresh backup copy.",
        )

    # Backups made in a container hold the path "/wiki" here; use its last part.
    original_name: str = short_wiki_name(manifest["wiki_name"])
    wiki_name: str = name or original_name

    # Where the wiki will be restored to (the folder is made further down)
    planned_root = (Path(target.strip()).resolve() if target is not None
                    else zip_path.parent) / wiki_name

    # Name conflict check
    registry = _read_registry()
    stale_port: int | None = None
    if wiki_name in registry:
        existing_path = registry[wiki_name]["path"]
        if Path(existing_path).exists():
            if force and Path(existing_path).resolve() == planned_root.resolve():
                # The wiki's own folder: this is what --force is for. Its port is its own.
                raw_port = registry[wiki_name].get("port")
                if raw_port:
                    stale_port = int(raw_port)
            else:
                E.cli_error(
                    E.WIKI_ALREADY_EXISTS,
                    f"Wiki '{wiki_name}' is already registered at {existing_path}.",
                    (f"To restore over that folder, add --force (stop its server first).\n"
                     if Path(existing_path).resolve() == planned_root.resolve() else "")
                    + f"Use --name to choose a different name, or uninstall first (this deletes "
                      f"the wiki):\n  synthadoc uninstall {wiki_name}",
                )
        else:
            raw_port = registry[wiki_name].get("port")
            if raw_port:
                stale_port = int(raw_port)
            typer.echo(
                f"  Note: '{wiki_name}' was registered at {existing_path} "
                f"but that path no longer exists - proceeding with restore.",
                err=True,
            )

    # Demo wiki rename warning
    if wiki_name != original_name and original_name in _DEMOS:
        typer.echo(
            f"\nWARNING: This backup is the '{original_name}' demo wiki.\n"
            f"Renaming it to '{wiki_name}' will break 'synthadoc demo sync {original_name}'.",
            err=True,
        )
        if not typer.confirm("Continue?", default=False):
            typer.echo("Restore aborted.")
            raise typer.Exit(0)

    # Resolve target directory - default to same folder as the zip
    if target is None:
        target_dir = zip_path.parent
        typer.echo(f"Restoring to: {target_dir}")
    else:
        target_dir = Path(target.strip()).resolve()
    try:
        mkdir_restored(target_dir)
    except OSError as exc:
        E.cli_error(
            E.WIKI_INVALID,
            f"Cannot create target directory '{target_dir}': {exc.strerror}",
            "Check the path is valid and you have write permission.",
        )

    # Extracting over a wiki would mix old and new files, and overwrite audit.db under a running
    # server. Stop unless the person asks for it.
    existing = target_dir / wiki_name
    if force and (existing / ".synthadoc" / "config.toml").exists():
        kind, in_use = _server_using(existing)
        if kind == "held" or (kind and not skip_server_check):
            hint = ("Stop the server (synthadoc stop, or Ctrl+C where it runs), then run the "
                    "restore again.")
            if kind != "held":
                hint += (" If you know no server is serving this wiki, add --skip-server-check "
                         "to restore anyway (the wiki gets another port if this one is taken: "
                         "pass --port N to keep it).")
            E.cli_error(E.WIKI_ALREADY_EXISTS, f"Cannot restore over {existing}: {in_use}.", hint)
    if not force and (existing / ".synthadoc" / "config.toml").exists():
        E.cli_error(
            E.WIKI_ALREADY_EXISTS,
            f"{existing} already holds a wiki. Restoring into it would mix old and new files.",
            "Restore into a new folder (--target or --name). To extract over it anyway, stop "
            "its server and add --force: files that are not in the backup stay.",
        )

    # Port resolution
    if port is not None:
        effective_port = port
    else:
        backed_up_port = _read_backed_up_port(zip_path)
        reserved = _get_reserved_ports()
        if stale_port is not None:
            reserved.discard(stale_port)
        effective_port = assign_wiki_port(reserved, start=backed_up_port)
        if effective_port != backed_up_port:
            raw = typer.prompt(
                f"Port {backed_up_port} is taken. Suggested: {effective_port} "
                f" -  press Enter to accept or type a different port",
                default=str(effective_port),
            )
            try:
                effective_port = int(raw)
            except ValueError:
                pass

    # Extract
    typer.echo(f"\nRestoring '{wiki_name}' to {target_dir / wiki_name} ...")
    mode_warnings: list[str] = []
    wiki_root = extract_backup(zip_path, target_dir, wiki_name, on_warning=mode_warnings.append)
    if mode_warnings:
        what = (mode_warnings[0] if len(mode_warnings) == 1 else
                f"The access of {len(mode_warnings)} files could not be set (first: {mode_warnings[0]})")
        typer.echo(f"  Warning: {what} The files were restored; check who can read them.", err=True)

    # Rewrite config.toml
    config_path = wiki_root / ".synthadoc" / "config.toml"
    if config_path.exists():
        new_domain = wiki_name if wiki_name != original_name else None
        rewrite_config(config_path, effective_port, new_domain)

    # Update registry
    registry[wiki_name] = {
        "path": str(wiki_root),
        "demo": wiki_name if wiki_name in _DEMOS else None,
        "installed": date.today().isoformat(),
        "port": effective_port,
    }
    _write_registry(registry)

    # Re-apply scheduled jobs (non-fatal)
    _apply_schedules(wiki_root, wiki_name)

    # Auto-reinstall Obsidian plugin if it was present when the backup was made.
    plugin_reinstalled = False
    if manifest.get("obsidian_plugin"):
        from synthadoc.cli.plugin import _install_plugin_into, _update_community_plugins, _PLUGIN_SRC, _DATAVIEW_ID, _PLUGIN_ID
        if _PLUGIN_SRC.exists():
            try:
                _install_plugin_into(wiki_root)
                _update_community_plugins(wiki_root, _DATAVIEW_ID, _PLUGIN_ID)
                plugin_reinstalled = True
            except OSError as exc:      # files of another account: the wiki itself is restored
                typer.echo(f"  Warning: could not reinstall the Obsidian plugin ({exc.strerror or exc}). "
                           f"Run: synthadoc plugin install -w {wiki_name}", err=True)

    typer.echo(f"\nOK Restored '{wiki_name}' on port {effective_port}")
    typer.echo(f"  Path: {wiki_root}")
    if plugin_reinstalled:
        typer.echo(f"  OK Obsidian plugin reinstalled")
    typer.echo(f"\nNext steps:")
    typer.echo(f"  - Set your LLM API key in your shell environment")
    typer.echo(f"  - Start the server:   synthadoc serve -w {wiki_name}")
    if plugin_reinstalled:
        typer.echo(f"  - Open the vault in Obsidian - plugin is ready")


def _server_using(wiki_root: Path) -> tuple[str | None, str]:
    """(kind, why) for a server that looks to be using *wiki_root*; (None, "") when nothing does.
    kind is "held" (its lock is held: certain), "unknown" (the lock file cannot be opened, so
    nobody can tell) or "port" (something answers on the wiki's port: it may be another program).
    The port also catches a server from before the lock existed that runs on this machine. None of
    this reaches a server the lock cannot be seen from (see synthadoc.core.server_lock), so a wiki
    can still be in use when this finds nothing."""
    from synthadoc.core.server_lock import server_lock_status
    status = server_lock_status(wiki_root)
    if status == "held":
        return "held", "a server is running on this wiki (it holds .synthadoc/server.lock)"
    if status == "unknown":
        return "unknown", ("cannot tell whether a server is running: .synthadoc/server.lock "
                           "exists and this account cannot open it")
    port = _configured_port(wiki_root / ".synthadoc" / "config.toml")
    if port is not None and _port_answers(port):
        return "port", (f"something is answering on port {port}, this wiki's port. It may be the "
                        f"wiki's server or another program")
    return None, ""


def _configured_port(config_path: Path) -> int | None:
    import tomllib
    try:
        with open(config_path, "rb") as fh:
            return int(tomllib.load(fh).get("server", {}).get("port"))
    except (OSError, ValueError, TypeError, tomllib.TOMLDecodeError):
        return None


def _port_answers(port: int) -> bool:
    import socket
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def _read_backed_up_port(zip_path: Path) -> int:
    """Extract server port from config.toml inside the zip, fallback to 7070."""
    import tomllib
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            data = tomllib.loads(zf.read(".synthadoc/config.toml").decode("utf-8"))
            return int(data.get("server", {}).get("port", _DEFAULT_PORT))
    except Exception:
        return _DEFAULT_PORT


def _apply_schedules(wiki_root: Path, wiki_name: str) -> None:
    """Re-apply OS scheduled tasks from config.toml - non-fatal on error."""
    import subprocess
    import sys
    try:
        subprocess.run(
            [sys.executable, "-m", "synthadoc", "schedule", "apply", "--wiki", str(wiki_root)],
            timeout=30,
            check=False,
            capture_output=True,
        )
    except Exception:
        typer.echo(
            f"  Warning: could not re-apply scheduled tasks.\n"
            f"  Run manually: synthadoc schedule apply -w {wiki_name}",
            err=True,
        )
