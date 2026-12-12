# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""``synthadoc key create | list | revoke``, ``synthadoc user add | passwd | ...`` and
``synthadoc wiki rebind``.

These commands open the API-key store directly. What authorises them is the operating
system: the secret directory is private to the current user, so whoever can run the CLI as
the wiki's owner can create the first admin key (and replace a lost one) with no existing
credential.
"""
from __future__ import annotations

import logging
import sys
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Optional

import typer

from synthadoc import errors as E
from synthadoc.auth import key_age, keys, peers
from synthadoc.auth.password_policy import PolicyError, describe_rules, validate_password
from synthadoc.auth.store import AuthStore, AuthStoreError, KeyRecord, NameInUse, UserRecord
from synthadoc.config import load_config
from synthadoc.errors import ConfigError
from synthadoc.cli._wiki import resolve_wiki, resolve_wiki_path
from synthadoc.security import paths

logger = logging.getLogger(__name__)

# Hidden from --help until authentication ships (v1.6.0). The commands still work.
key_app = typer.Typer(name="key", help="Manage API keys for this wiki.", hidden=True)
user_app = typer.Typer(name="user", help="Manage the users who sign in with a password.",
                       hidden=True)
wiki_app = typer.Typer(name="wiki", help="Wiki identity and secret-storage maintenance.",
                       hidden=True)


def _when(moment: Optional[datetime], tz: Optional[tzinfo] = None) -> str:
    """Local time with a fixed-width UTC offset, e.g. ``2026-12-27 20:59 UTC-05:00``.

    The offset replaces the zone name: on Windows the name is the long ``Eastern Standard
    Time``, which broke the list columns and differs from other systems' ``EST``.
    """
    if moment is None:
        return "never"
    local = moment.astimezone(tz)
    offset = local.strftime("%z")
    return f"{local:%Y-%m-%d %H:%M} UTC{offset[:3]}:{offset[3:]}"


def _fail(message: str, code: int = 1) -> None:
    typer.echo(f"Error: {message}", err=True)
    raise typer.Exit(code)


def _secret_error(exc: paths.SecretPathError) -> None:
    """Public message and hint to the operator. The raw detail (it names local paths) is
    logged at debug level only: the CLI sets up no logging, so a warning here would print
    to the terminal through Python's fallback handler."""
    if exc.detail:
        logger.debug("secret storage: %s", exc.detail)
    _fail(f"{exc.public_message} {exc.hint}".strip())


def _wiki_root(wiki: Optional[str]) -> Path:
    """The folder of an existing wiki. Without this check a mistyped ``-w`` answered
    "No keys.", as if the wiki had none."""
    name = resolve_wiki(wiki)
    root = resolve_wiki_path(name)
    if not root.is_dir():
        E.cli_error(E.WIKI_NOT_FOUND, f"No wiki found: {name}",
                    "Check that the --wiki name matches a registered wiki, or give its folder.")
    if not (root / "wiki").is_dir():
        E.cli_error(E.WIKI_INVALID,
                    f"{name} does not look like a synthadoc wiki (missing wiki/ subfolder).")
    return root


def _open(wiki: Optional[str], *, create: bool) -> tuple[Optional[AuthStore], object]:
    root = _wiki_root(wiki)
    try:
        return AuthStore.open(root, create=create), root
    except paths.SecretPathError as exc:
        _secret_error(exc)
    except AuthStoreError as exc:
        _fail(str(exc))
    raise AssertionError("unreachable")


@key_app.command("create")
def key_create(
    name: str = typer.Option(..., "--name", help="A label, e.g. ci-ingest or alice"),
    role: Optional[str] = typer.Option(None, "--role", help="viewer, contributor, operator or admin"),
    scopes: Optional[str] = typer.Option(None, "--scopes", help="Comma list of read,write,operate,admin"),
    expires: Optional[str] = typer.Option(None, "--expires", help="30d, 12h or a date such as 2027-03-01"),
    quiet: bool = typer.Option(False, "--quiet", help="Print only the key (for scripts)"),
    wiki: Optional[str] = typer.Option(None, "--wiki", "-w"),
) -> None:
    """Create an API key. The key is shown once and cannot be shown again."""
    if (role is None) == (scopes is None):
        _fail("Give exactly one of --role or --scopes.", 2)
    try:
        keys.validate_name(name)
        if peers.is_reserved(name):
            raise ValueError("Names starting with 'peer-' are reserved for cross-wiki links "
                             "(synthadoc cross-wiki link).")
        granted = keys.scopes_for_role(role) if role is not None else keys.parse_scopes(scopes)
        expires_at = keys.parse_expiry(expires) if expires else None
    except ValueError as exc:
        _fail(str(exc), 2)
    store, _root = _open(wiki, create=True)
    try:
        made = store.create_key(name, granted, role=role.lower() if role else None,
                                expires_at=expires_at)
    except AuthStoreError as exc:
        _fail(str(exc))
    if quiet:
        typer.echo(made.key)
        return
    rec = made.record
    typer.echo(f"Created key '{rec.name}' ({rec.key_id}) with scopes: {', '.join(rec.scopes)}")
    typer.echo(f"Expires: {_when(rec.expires_at)}")
    typer.echo("")
    typer.echo(f"  {made.key}")
    typer.echo("")
    typer.echo("Store it now. It cannot be shown again; to replace it, create a new key and revoke this one.")


def _grant(rec: KeyRecord) -> str:
    return rec.role or ",".join(rec.scopes)


@key_app.command("list")
def key_list(
    all_: bool = typer.Option(False, "--all", help="Include revoked and expired keys"),
    wiki: Optional[str] = typer.Option(None, "--wiki", "-w"),
) -> None:
    """List API keys (never their secrets)."""
    store, _root = _open(wiki, create=False)
    records = store.list_keys(include_inactive=all_) if store else []
    if not records:
        typer.echo("No keys.")
        return
    now = store._clock()
    today = key_age._now()
    name_width = max(22, max(len(r.name) for r in records) + 2)    # a peer key name is 50 characters
    typer.echo(f"{'KEY ID':<13}{'NAME':<{name_width}}{'GRANTS':<26}{'STATUS':<9}{'AGE':<6}"
               f"{'EXPIRES':<38}LAST USED")
    for r in records:
        left = key_age.days_left(r, today)
        expires = _when(r.expires_at) + (f" (in {left}d)" if left is not None else "")
        typer.echo(f"{r.key_id:<13}{r.name:<{name_width}}{_grant(r):<26}{r.status(now):<9}"
                   f"{key_age.format_age(r.created_at, today):<6}{expires:<38}{_when(r.last_used_at)}")


@key_app.command("revoke")
def key_revoke(
    ident: str = typer.Argument(..., metavar="KEY_ID|NAME", help="A key id or a key name"),
    wiki: Optional[str] = typer.Option(None, "--wiki", "-w"),
) -> None:
    """Revoke a key. It stops working on the next request."""
    store, _root = _open(wiki, create=False)
    if store is None:
        typer.echo("No keys.")
        raise typer.Exit(1)
    outcome = store.revoke_key(ident)
    if outcome is None:
        _fail(f"No active key matches '{ident}'.")
    rec, changed = outcome
    typer.echo(f"{'Revoked' if changed else 'Already revoked'}: '{rec.name}' ({rec.key_id})")
    if changed and "admin" in rec.scopes and not _admin_exists(store):
        typer.echo("Note: no active admin key is left, and no enabled admin user. Run `synthadoc key create --name <name> --role admin` to make one.")


# ------------------------------------------------------------------------------ users

_PASSWORD_ATTEMPTS = 3


def _password_rules(root: Path) -> str:
    config = root / ".synthadoc" / "config.toml"
    if not config.is_file():
        return "length"
    try:
        return load_config(project_config=config).auth.password_rules
    except ConfigError as exc:
        _fail(str(exc))
    raise AssertionError("unreachable")


def _read_password(from_stdin: bool, username: str, rules: str, *, new: bool = False) -> str:
    """The password to store, checked against the policy before anything is stored.

    *new* is for a reset: the prompts say "New password" because nothing asks for the old one.

    From standard input there is one try and no hint (a script has nobody to read it). At the
    prompt the rules are shown once first; a refused password then shows which rule it broke
    and asks again, up to three times. The password is never echoed, and
    never taken from the command line.
    """
    if from_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
        if not password:
            _fail("No password was given on standard input.")
        try:
            validate_password(password, username, rules=rules)
        except PolicyError as exc:
            _fail(str(exc))
        return password
    typer.echo(describe_rules(rules), err=True)      # once, so the first answer can already be right
    for _attempt in range(_PASSWORD_ATTEMPTS):
        password = typer.prompt(f"{'New password' if new else 'Password'} for {username}",
                                hide_input=True)
        try:
            validate_password(password, username, rules=rules)
        except PolicyError as exc:
            typer.echo(f"Error: {exc}", err=True)
            continue
        if typer.prompt("Repeat the new password" if new else "Repeat the password",
                        hide_input=True) != password:
            typer.echo("Error: The two passwords do not match.", err=True)
            continue
        return password
    _fail("Too many attempts; nothing was changed.")
    raise AssertionError("unreachable")


def _check_role(role: str) -> str:
    role = role.lower()
    if role not in keys.ROLE_SCOPES:
        _fail(f"Unknown role: {role}. Choose from {', '.join(keys.ROLE_SCOPES)}.", 2)
    return role


def _no_such_user(ident: str) -> None:
    _fail(f"No user matches '{ident}'.")


def _admin_exists(store: AuthStore) -> bool:
    """An active admin API key or an enabled admin user: either one can still administer."""
    return (any("admin" in k.scopes for k in store.list_keys())
            or any(u.role == "admin" and u.status() == "active" for u in store.list_users()))


def _admin_left_note(store: AuthStore) -> None:
    if not _admin_exists(store):
        typer.echo("Note: no enabled admin user or admin key is left. On this machine, run "
                   "`synthadoc user enable <name>`, `synthadoc user role <name> admin` or "
                   "`synthadoc user add --name <name> --role admin` to restore one.")


@user_app.command("add")
def user_add(
    name: str = typer.Option(..., "--name", help="The sign-in name, e.g. alice"),
    role: str = typer.Option(..., "--role", help="viewer, contributor, operator or admin"),
    password_stdin: bool = typer.Option(False, "--password-stdin",
                                        help="Read the password from standard input (for scripts)"),
    temporary: bool = typer.Option(False, "--temporary",
                                   help="The user must change this password when first signing in"),
    wiki: Optional[str] = typer.Option(None, "--wiki", "-w"),
) -> None:
    """Create a user. The password is asked for twice, hidden; it is never an option."""
    try:
        keys.validate_name(name)
    except ValueError as exc:
        _fail(str(exc), 2)
    role = _check_role(role)
    store, root = _open(wiki, create=True)
    if store.get_user(name) is not None:
        _fail(f"A user named '{name}' already exists.")
    rules = _password_rules(root)
    password = _read_password(password_stdin, name, rules)
    try:
        user = store.create_user(name, role, password, rules=rules, temporary=temporary)
    except (NameInUse, PolicyError, ValueError) as exc:
        _fail(str(exc))
    typer.echo(f"Created user '{user.username}' ({user.user_id}) with role: {user.role}")
    if temporary:
        typer.echo("The password is temporary: the user must change it when they first sign in.")


@user_app.command("passwd")
def user_passwd(
    ident: str = typer.Argument(..., metavar="USER_ID|NAME"),
    password_stdin: bool = typer.Option(False, "--password-stdin"),
    temporary: bool = typer.Option(False, "--temporary",
                                   help="The user must change this password when next signing in"),
    wiki: Optional[str] = typer.Option(None, "--wiki", "-w"),
) -> None:
    """Set a user's password (also how a lost password is recovered). Without --temporary
    the password counts as the user's own choice."""
    store, root = _open(wiki, create=False)
    user = store.get_user(ident) if store else None
    if user is None:
        _no_such_user(ident)
    rules = _password_rules(root)
    password = _read_password(password_stdin, user.username, rules, new=True)
    try:
        store.set_password(user.user_id, password, rules=rules, temporary=temporary)
    except PolicyError as exc:
        _fail(str(exc))
    typer.echo(f"Password changed for '{user.username}'."
               + (" It is temporary: they must change it when next signing in." if temporary else ""))


def _change_status(ident: str, wiki: Optional[str], disable: bool) -> None:
    store, _root = _open(wiki, create=False)
    outcome = (store.disable_user(ident) if disable else store.enable_user(ident)) if store else None
    if outcome is None:
        _no_such_user(ident)
    user, changed = outcome
    word = "disabled" if disable else "enabled"
    typer.echo(f"{word.capitalize()}: '{user.username}' ({user.user_id})" if changed
               else f"Already {word}: '{user.username}'")
    if changed and disable and user.role == "admin":
        _admin_left_note(store)


@user_app.command("disable")
def user_disable(
    ident: str = typer.Argument(..., metavar="USER_ID|NAME"),
    wiki: Optional[str] = typer.Option(None, "--wiki", "-w"),
) -> None:
    """Stop a user signing in. Their history and id are kept."""
    _change_status(ident, wiki, True)


@user_app.command("enable")
def user_enable(
    ident: str = typer.Argument(..., metavar="USER_ID|NAME"),
    wiki: Optional[str] = typer.Option(None, "--wiki", "-w"),
) -> None:
    """Let a disabled user sign in again, with the same id and history."""
    _change_status(ident, wiki, False)


@user_app.command("role")
def user_role(
    ident: str = typer.Argument(..., metavar="USER_ID|NAME"),
    role: str = typer.Argument(..., help="viewer, contributor, operator or admin"),
    wiki: Optional[str] = typer.Option(None, "--wiki", "-w"),
) -> None:
    """Change a user's role."""
    role = _check_role(role)
    store, _root = _open(wiki, create=False)
    before = store.get_user(ident) if store else None
    if before is None:
        _no_such_user(ident)
    user = store.set_role(before.user_id, role)
    if before.role == role:
        typer.echo(f"'{user.username}' already has the role {role}.")
        return
    typer.echo(f"'{user.username}' is now {role}.")
    if before.role == "admin":
        _admin_left_note(store)


def _user_row(user: UserRecord) -> str:
    password = "temporary" if user.must_change_password else "set"
    return (f"{user.user_id:<13}{user.username:<22}{user.role:<13}{user.status():<10}"
            f"{password:<11}{_when(user.created_at)}")


@user_app.command("list")
def user_list(
    all_: bool = typer.Option(False, "--all", help="Include disabled users"),
    wiki: Optional[str] = typer.Option(None, "--wiki", "-w"),
) -> None:
    """List users (never their passwords)."""
    store, _root = _open(wiki, create=False)
    users = store.list_users(include_disabled=all_) if store else []
    if not users:
        typer.echo("No users.")
        return
    typer.echo(f"{'USER ID':<13}{'NAME':<22}{'ROLE':<13}{'STATUS':<10}{'PASSWORD':<11}CREATED")
    for user in users:
        typer.echo(_user_row(user))


@wiki_app.command("rebind")
def wiki_rebind(
    wiki_id: Optional[str] = typer.Option(
        None, "--wiki-id", help="The wiki id, for a folder restored without its .synthadoc/wiki_id"),
    wiki: Optional[str] = typer.Option(None, "--wiki", "-w"),
) -> None:
    """Point this wiki's secrets at its current folder after a move, rename or restore."""
    root = _wiki_root(wiki)
    known = paths.read_wiki_id(root)
    chosen = wiki_id or known
    if chosen is None:
        _fail("This folder has no wiki id. Pass --wiki-id with the id of the wiki it belongs to "
              "(the folder name under <SYNTHADOC_HOME>/auth/).", 2)
    try:
        paths.rebind(chosen, root)
    except paths.SecretPathError as exc:
        _secret_error(exc)
    typer.echo(f"Rebound the secrets of wiki {chosen} to {root}")
