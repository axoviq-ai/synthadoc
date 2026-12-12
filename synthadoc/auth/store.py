# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""The API-key and user store: ``auth.db`` in the wiki's private secret directory.

The database lives under ``paths.secret_dir("auth", wiki_id, wiki_root=...)``, outside the
wiki folder, so it is never synced, committed or backed up with the wiki. Only a hash of
each key's secret is stored. Connections are short-lived and always closed
(``contextlib.closing``: ``with conn:`` alone only commits). Callers on the event loop
must reach this module through ``asyncio.to_thread``.
"""
from __future__ import annotations

import getpass
import hmac
import json
import logging
import os
import secrets
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import quote

from synthadoc.auth import audit_mirror, keys, passwords, session_token
from synthadoc.auth.password_policy import validate_password
from synthadoc.auth.principal import Principal
from synthadoc.security import paths

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 3

# A sign-in session ends after 12 hours without a request, and 7 days after it began
# whatever happens in between. Fixed values.
IDLE_LIMIT = timedelta(hours=12)
ABSOLUTE_LIMIT = timedelta(days=7)
_BUSY_TIMEOUT_MS = 5000

_SCHEMA = """
CREATE TABLE schema_meta (version INTEGER NOT NULL);
CREATE TABLE api_keys (
    key_id       TEXT PRIMARY KEY,
    secret_hash  TEXT NOT NULL,
    name         TEXT NOT NULL,
    role         TEXT,
    scopes       TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    created_by   TEXT NOT NULL,
    expires_at   TEXT,
    revoked_at   TEXT,
    revoked_by   TEXT,
    last_used_at TEXT,
    last_used_ip TEXT
);
CREATE UNIQUE INDEX api_keys_active_name ON api_keys(name COLLATE NOCASE) WHERE revoked_at IS NULL;
CREATE TABLE key_events (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    at     TEXT NOT NULL,
    actor  TEXT NOT NULL,
    event  TEXT NOT NULL,
    key_id TEXT,
    detail TEXT
);
CREATE TRIGGER key_events_no_update BEFORE UPDATE ON key_events
    BEGIN SELECT RAISE(ABORT, 'key_events is append only'); END;
CREATE TRIGGER key_events_no_delete BEFORE DELETE ON key_events
    BEGIN SELECT RAISE(ABORT, 'key_events is append only'); END;
"""

# Schema upgrades, applied in order to a file older than SCHEMA_VERSION (and to a new file
# after _SCHEMA). Version 2 adds users.
_MIGRATIONS: dict[int, str] = {2: """
CREATE TABLE users (
    user_id             TEXT PRIMARY KEY,
    username            TEXT NOT NULL,
    password_hash       TEXT NOT NULL,
    role                TEXT NOT NULL CHECK (role IN ('viewer','contributor','operator','admin')),
    created_at          TEXT NOT NULL,
    created_by          TEXT NOT NULL,
    password_changed_at TEXT NOT NULL,
    must_change_password INTEGER NOT NULL DEFAULT 0,
    disabled_at         TEXT,
    disabled_by         TEXT
);
CREATE UNIQUE INDEX users_name ON users(username COLLATE NOCASE);
CREATE TABLE user_events (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    at      TEXT NOT NULL,
    actor   TEXT NOT NULL,
    event   TEXT NOT NULL,
    user_id TEXT,
    detail  TEXT
);
CREATE TRIGGER user_events_no_update BEFORE UPDATE ON user_events
    BEGIN SELECT RAISE(ABORT, 'user_events is append only'); END;
CREATE TRIGGER user_events_no_delete BEFORE DELETE ON user_events
    BEGIN SELECT RAISE(ABORT, 'user_events is append only'); END;
""", 3: """
CREATE TABLE sessions (
    session_id   TEXT PRIMARY KEY,
    token_hash   TEXT NOT NULL,
    user_id      TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    created_at   TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    expires_at   TEXT NOT NULL,
    created_ip   TEXT
);
CREATE INDEX sessions_user ON sessions(user_id);
"""}

# Compared against when a key id is unknown, so a miss costs the same as a wrong secret.
_DUMMY_HASH = keys.hash_secret("0" * 64)
_DUMMY_SESSION_HASH = session_token.hash_secret("0" * 64)


class AuthStoreError(Exception):
    """A store problem whose message is safe to show to the operator."""


class NameInUse(AuthStoreError):
    pass


@dataclass(frozen=True)
class KeyRecord:
    key_id: str
    name: str
    role: Optional[str]
    scopes: tuple[str, ...]
    created_at: datetime
    created_by: str
    expires_at: Optional[datetime]
    revoked_at: Optional[datetime]
    revoked_by: Optional[str]
    last_used_at: Optional[datetime]
    last_used_ip: Optional[str]

    def status(self, now: Optional[datetime] = None) -> str:
        now = now or datetime.now(timezone.utc)
        if self.revoked_at is not None:
            return "revoked"
        if self.expires_at is not None and self.expires_at <= now:
            return "expired"
        return "active"


@dataclass(frozen=True)
class CreatedKey:
    """What ``create_key`` returns. ``key`` is the only copy of the secret there will ever be."""
    record: KeyRecord
    key: str


@dataclass(frozen=True)
class KeyEvent:
    id: int
    at: datetime
    actor: str
    event: str
    key_id: Optional[str]
    detail: dict


@dataclass(frozen=True)
class UserRecord:
    """A user as stored, without the password hash."""
    user_id: str
    username: str
    role: str
    created_at: datetime
    created_by: str
    password_changed_at: datetime
    disabled_at: Optional[datetime]
    disabled_by: Optional[str]
    must_change_password: bool = False   # set when an administrator chose the password

    def status(self) -> str:
        return "disabled" if self.disabled_at is not None else "active"

    def principal(self, wiki_id: Optional[str] = None, *,
                  session_id: Optional[str] = None) -> Principal:
        return Principal(self.user_id, "user", self.username, self.role,
                         frozenset(keys.ROLE_SCOPES[self.role]), wiki_id,
                         session_id=session_id, must_change_password=self.must_change_password)


@dataclass(frozen=True)
class SessionRecord:
    """A sign-in session as stored, without its token hash."""
    session_id: str
    user_id: str
    created_at: datetime
    last_seen_at: datetime
    expires_at: datetime


@dataclass(frozen=True)
class UserEvent:
    id: int
    at: datetime
    actor: str
    event: str
    user_id: Optional[str]
    detail: dict


def cli_actor() -> str:
    """``cli:<os user>``. ``os.getlogin`` fails in containers, so use getpass, then the uid."""
    try:
        user = getpass.getuser()
    except Exception:  # noqa: BLE001 - no passwd entry, no env vars
        user = str(os.getuid()) if hasattr(os, "getuid") else "unknown"
    return f"cli:{user}"


def _opt_utc(text: Optional[str]) -> Optional[datetime]:
    return keys.parse_utc(text) if text else None


def _session(row: sqlite3.Row) -> SessionRecord:
    return SessionRecord(row["session_id"], row["user_id"], keys.parse_utc(row["created_at"]),
                         keys.parse_utc(row["last_seen_at"]), keys.parse_utc(row["expires_at"]))


def _user(row: sqlite3.Row) -> UserRecord:
    return UserRecord(
        user_id=row["user_id"], username=row["username"], role=row["role"],
        created_at=keys.parse_utc(row["created_at"]), created_by=row["created_by"],
        password_changed_at=keys.parse_utc(row["password_changed_at"]),
        disabled_at=_opt_utc(row["disabled_at"]), disabled_by=row["disabled_by"],
        must_change_password=bool(row["must_change_password"]))


def _record(row: sqlite3.Row) -> KeyRecord:
    return KeyRecord(
        key_id=row["key_id"], name=row["name"], role=row["role"],
        scopes=tuple(s for s in row["scopes"].split(",") if s),
        created_at=keys.parse_utc(row["created_at"]), created_by=row["created_by"],
        expires_at=_opt_utc(row["expires_at"]), revoked_at=_opt_utc(row["revoked_at"]),
        revoked_by=row["revoked_by"], last_used_at=_opt_utc(row["last_used_at"]),
        last_used_ip=row["last_used_ip"])


class _MirroringConnection(sqlite3.Connection):
    """Holds the events a transaction wants copied to the wiki audit log, and releases them
    only when it commits: a rolled-back change must leave no row there."""

    pending: list
    wiki_root: Optional[Path]

    def execute(self, sql, *args, **kwargs):
        cursor = super().execute(sql, *args, **kwargs)
        word = sql.lstrip()[:8].upper()
        if word.startswith("ROLLBACK"):
            self.pending.clear()
        elif word.startswith("COMMIT") and self.pending:
            batch, self.pending[:] = list(self.pending), []
            for event, metadata, actor in batch:
                _mirror(self.wiki_root, event, metadata, actor)
        return cursor


def _mirror(wiki_root: Optional[Path], event: str, metadata: dict, actor: Optional[str]) -> None:
    if wiki_root is None:
        return
    try:
        audit_mirror.write_audit_event(wiki_root, event, metadata, actor)
    except Exception as exc:                          # noqa: BLE001 - never fail the command
        logger.warning("could not copy the %s event to the audit log: %s", event, exc)


# Housekeeping that is not something a person did.
_NOT_MIRRORED = frozenset({"password_rehashed"})


class AuthStore:
    def __init__(self, db_path: Path, *, clock: Optional[Callable[[], datetime]] = None) -> None:
        self._db = Path(db_path)
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._wiki_root: Optional[Path] = None        # set by ``open``; where events are copied

    @property
    def path(self) -> Path:
        return self._db

    # ------------------------------------------------------------------- opening

    @classmethod
    def open(cls, wiki_root: Path, *, create: bool = True,
             clock: Optional[Callable[[], datetime]] = None) -> Optional["AuthStore"]:
        """Open the store for *wiki_root*.

        With ``create=True`` the wiki id, the secret directory and ``auth.db`` are created
        as needed, and ``wiki_id_created`` is recorded when this call made the id.
        ``paths.secret_dir`` is called exactly once. With ``create=False`` nothing is ever
        created: if there is no wiki id or no ``auth.db`` yet, the result is ``None``
        ("no keys").
        """
        wiki_root = Path(wiki_root)
        if not create:
            wiki_id = paths.read_wiki_id(wiki_root)
            if wiki_id is None:
                return None
            if not (paths.synthadoc_home() / "auth" / wiki_id / "auth.db").is_file():
                return None
            directory = paths.secret_dir("auth", wiki_id, wiki_root=wiki_root)
            store = cls(directory / "auth.db", clock=clock)
            store._wiki_root = wiki_root
            store._init_schema()
            return store

        created: list[str] = []
        wiki_id = paths.ensure_wiki_id(wiki_root, on_created=created.append)
        directory = paths.secret_dir("auth", wiki_id, wiki_root=wiki_root)
        store = cls(directory / "auth.db", clock=clock)
        store._wiki_root = wiki_root
        store._init_schema()
        if created:
            with closing(store._connect()) as conn:
                store._event(conn, cli_actor(), "wiki_id_created", None, {})
        return store

    def _connect(self, *, create: bool = True) -> sqlite3.Connection:
        """``create=False`` fails on a missing file: serving a request must never leave an
        empty ``auth.db`` behind."""
        if create:
            if not self._db.exists() and os.name != "nt":
                os.close(os.open(self._db, os.O_CREAT | os.O_WRONLY, 0o600))
            target, uri = str(self._db), False
        else:
            target, uri = _existing_uri(self._db), True
        conn = sqlite3.connect(target, timeout=_BUSY_TIMEOUT_MS / 1000, isolation_level=None,
                               uri=uri, factory=_MirroringConnection)
        conn.pending, conn.wiki_root = [], self._wiki_root
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _init_schema(self) -> None:
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                has_meta = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_meta'"
                ).fetchone()
                if not has_meta:
                    for statement in _split_statements(_SCHEMA):
                        conn.execute(statement)
                    conn.execute("INSERT INTO schema_meta(version) VALUES (1)")
                    version = 1
                else:
                    version = conn.execute("SELECT version FROM schema_meta").fetchone()[0]
                    if version > SCHEMA_VERSION:
                        raise AuthStoreError(
                            "auth.db was written by a newer Synthadoc; upgrade Synthadoc to use it.")
                for target in range(version + 1, SCHEMA_VERSION + 1):
                    for statement in _split_statements(_MIGRATIONS[target]):
                        conn.execute(statement)
                    conn.execute("UPDATE schema_meta SET version = ?", (target,))
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise

    # -------------------------------------------------------------------- writes

    def _event(self, conn: sqlite3.Connection, actor: str, event: str,
               key_id: Optional[str], detail: dict) -> None:
        conn.execute(
            "INSERT INTO key_events(at, actor, event, key_id, detail) VALUES (?,?,?,?,?)",
            (keys.format_utc(self._clock()), actor, event, key_id, json.dumps(detail, sort_keys=True)))
        self._queue_mirror(conn, event, {"key_id": key_id, **detail}, actor)

    def create_key(self, name: str, scopes: tuple[str, ...], *, role: Optional[str] = None,
                   expires_at: Optional[datetime] = None, actor: Optional[str] = None,
                   allow_reserved: bool = False) -> CreatedKey:
        keys.validate_name(name)
        if not allow_reserved and name.lower().startswith(keys.PEER_PREFIX):
            # The name is the only identity a sensitive wiki checks for a cross-wiki peer, so
            # whatever creates keys (a CLI, a later route) cannot forge one by naming a key.
            raise AuthStoreError("Names starting with 'peer-' are reserved for cross-wiki links "
                                 "(synthadoc cross-wiki link).")
        actor = actor or cli_actor()
        now = keys.format_utc(self._clock())
        expires = keys.format_utc(expires_at) if expires_at else None
        scope_text = ",".join(scopes)
        with closing(self._connect()) as conn:
            for _attempt in range(5):
                new = keys.generate_key()
                conn.execute("BEGIN IMMEDIATE")
                try:
                    conn.execute(
                        "INSERT INTO api_keys(key_id, secret_hash, name, role, scopes, created_at,"
                        " created_by, expires_at) VALUES (?,?,?,?,?,?,?,?)",
                        (new.key_id, new.secret_hash, name, role, scope_text, now, actor, expires))
                    self._event(conn, actor, "key_created", new.key_id,
                                {"name": name, "role": role, "scopes": scope_text, "expires_at": expires})
                    conn.execute("COMMIT")
                except sqlite3.IntegrityError as exc:
                    conn.execute("ROLLBACK")
                    if "api_keys.key_id" in str(exc):
                        continue                      # one-in-2^48 id collision: draw again
                    raise NameInUse(f"A key named '{name}' is already in use. "
                                    "Revoke it first or pick another name.") from None
                except BaseException:
                    conn.execute("ROLLBACK")
                    raise
                row = conn.execute("SELECT * FROM api_keys WHERE key_id = ?", (new.key_id,)).fetchone()
                return CreatedKey(_record(row), new.key)
        raise AuthStoreError("Could not generate a unique key id; try again.")

    def revoke_key(self, ident: str, *, actor: Optional[str] = None) -> Optional[tuple[KeyRecord, bool]]:
        """Revoke by key id or by name. ``(record, changed)``; ``changed`` is False when the
        key was already revoked. ``None`` when nothing matches."""
        actor = actor or cli_actor()
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                if keys.looks_like_key_id(ident):
                    row = conn.execute("SELECT * FROM api_keys WHERE key_id = ?", (ident.lower(),)).fetchone()
                else:
                    row = conn.execute(
                        "SELECT * FROM api_keys WHERE name = ? COLLATE NOCASE AND revoked_at IS NULL",
                        (ident,)).fetchone()
                if row is None:
                    conn.execute("ROLLBACK")
                    return None
                if row["revoked_at"] is not None:
                    conn.execute("ROLLBACK")
                    return _record(row), False
                conn.execute("UPDATE api_keys SET revoked_at = ?, revoked_by = ? WHERE key_id = ?",
                             (keys.format_utc(self._clock()), actor, row["key_id"]))
                self._event(conn, actor, "key_revoked", row["key_id"], {"name": row["name"]})
                conn.execute("COMMIT")
            except BaseException:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.OperationalError:
                    pass                              # already rolled back above
                raise
            row = conn.execute("SELECT * FROM api_keys WHERE key_id = ?", (row["key_id"],)).fetchone()
            return _record(row), True

    def touch(self, key_id: str, ip: Optional[str]) -> None:
        """Record when and from where a key was last used."""
        with closing(self._connect(create=False)) as conn:
            conn.execute("UPDATE api_keys SET last_used_at = ?, last_used_ip = ? WHERE key_id = ?",
                         (keys.format_utc(self._clock()), ip, key_id))

    # --------------------------------------------------------------------- reads

    def verify_key(self, presented: object) -> Optional[KeyRecord]:
        """The key's record when *presented* is a live key, else ``None`` (one answer for
        every failure: malformed, unknown, wrong secret, revoked, expired)."""
        parsed = keys.parse_key(presented)
        if parsed is None:
            return None
        key_id, secret = parsed
        with closing(self._connect(create=False)) as conn:
            row = conn.execute("SELECT * FROM api_keys WHERE key_id = ?", (key_id,)).fetchone()
        stored = row["secret_hash"] if row is not None else _DUMMY_HASH
        matched = hmac.compare_digest(stored, keys.hash_secret(secret))
        if row is None or not matched:
            return None
        record = _record(row)
        return record if record.status(self._clock()) == "active" else None

    def list_keys(self, *, include_inactive: bool = False) -> list[KeyRecord]:
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT * FROM api_keys ORDER BY rowid").fetchall()
        records = [_record(r) for r in rows]
        if include_inactive:
            return records
        now = self._clock()
        return [r for r in records if r.status(now) == "active"]

    # --------------------------------------------------------------------- users

    def _user_event(self, conn: sqlite3.Connection, actor: str, event: str,
                    user_id: Optional[str], detail: dict) -> None:
        conn.execute(
            "INSERT INTO user_events(at, actor, event, user_id, detail) VALUES (?,?,?,?,?)",
            (keys.format_utc(self._clock()), actor, event, user_id, json.dumps(detail, sort_keys=True)))
        if event not in _NOT_MIRRORED:
            self._queue_mirror(conn, event, {"user_id": user_id, **detail}, actor)

    def _queue_mirror(self, conn, event: str, metadata: dict, actor: str) -> None:
        """Copy the event to the wiki audit log once its transaction commits (at once when
        there is no transaction)."""
        if self._wiki_root is None or not isinstance(conn, _MirroringConnection):
            return
        if conn.in_transaction:
            conn.pending.append((event, metadata, actor))
        else:
            _mirror(self._wiki_root, event, metadata, actor)

    @staticmethod
    def _find_user(conn: sqlite3.Connection, ident: str) -> Optional[sqlite3.Row]:
        row = conn.execute("SELECT * FROM users WHERE user_id = ?", (ident.lower(),)).fetchone()
        if row is None:
            row = conn.execute("SELECT * FROM users WHERE username = ? COLLATE NOCASE",
                               (ident,)).fetchone()
        return row

    def create_user(self, username: str, role: str, password: str, *, rules: str,
                    actor: Optional[str] = None, temporary: bool = False) -> UserRecord:
        """Create a user. Raises ``ValueError`` for a bad name or role, ``PolicyError`` for a
        password the policy refuses, ``NameInUse`` for a taken name (disabled users keep theirs).
        ``rules`` is required, so a caller cannot skip the configured ``[auth] password_rules``.
        ``temporary`` marks a password an administrator chose: the user must replace it."""
        keys.validate_name(username)
        if role not in keys.ROLE_SCOPES:
            raise ValueError(f"Unknown role: {role}. Choose from {', '.join(keys.ROLE_SCOPES)}.")
        validate_password(password, username, rules=rules)
        stored = passwords.hash_password(password)          # slow: before any lock is taken
        actor = actor or cli_actor()
        now = keys.format_utc(self._clock())
        with closing(self._connect()) as conn:
            for _attempt in range(5):
                user_id = secrets.token_hex(6)
                conn.execute("BEGIN IMMEDIATE")
                try:
                    conn.execute(
                        "INSERT INTO users(user_id, username, password_hash, role, created_at,"
                        " created_by, password_changed_at, must_change_password) VALUES (?,?,?,?,?,?,?,?)",
                        (user_id, username, stored, role, now, actor, now, int(temporary)))
                    self._user_event(conn, actor, "user_created", user_id,
                                     {"username": username, "role": role, "temporary": temporary})
                    conn.execute("COMMIT")
                except sqlite3.IntegrityError as exc:
                    conn.execute("ROLLBACK")
                    if "users.user_id" in str(exc):
                        continue
                    raise NameInUse(f"A user named '{username}' already exists.") from None
                except BaseException:
                    conn.execute("ROLLBACK")
                    raise
                return _user(conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone())
        raise AuthStoreError("Could not generate a unique user id; try again.")

    def _change_user(self, ident: str, actor: Optional[str], event: str, build):
        """Apply ``build(row) -> (sql, args, detail) | None`` to one user in a
        transaction and log *event*. ``None`` from ``build`` means "nothing to change"."""
        actor = actor or cli_actor()
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._find_user(conn, ident)
                if row is None:
                    conn.execute("ROLLBACK")
                    return None, False
                change = build(row)
                if change is None:
                    conn.execute("ROLLBACK")
                    return _user(row), False
                sql, args, detail = change
                conn.execute(sql, args)
                if event in ("password_changed", "user_disabled"):
                    # In the same transaction, so a CLI change ends a running server's sessions.
                    conn.execute("DELETE FROM sessions WHERE user_id = ?", (row["user_id"],))
                self._user_event(conn, actor, event, row["user_id"], detail)
                conn.execute("COMMIT")
            except BaseException:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.OperationalError:
                    pass
                raise
            return _user(conn.execute("SELECT * FROM users WHERE user_id = ?",
                                      (row["user_id"],)).fetchone()), True

    def set_password(self, ident: str, password: str, *, rules: str,
                     actor: Optional[str] = None, temporary: bool = False) -> Optional[UserRecord]:
        """Replace a password. ``temporary`` marks it as one the user must change; without it
        the flag is cleared, as it is when a user sets their own password."""
        existing = self.get_user(ident)
        if existing is None:
            return None
        validate_password(password, existing.username, rules=rules)
        stored = passwords.hash_password(password)
        now = keys.format_utc(self._clock())
        user, _ = self._change_user(
            existing.user_id, actor, "password_changed",
            lambda row: ("UPDATE users SET password_hash = ?, password_changed_at = ?,"
                         " must_change_password = ? WHERE user_id = ?",
                         (stored, now, int(temporary), row["user_id"]), {"temporary": temporary}))
        return user

    def set_role(self, ident: str, role: str, *, actor: Optional[str] = None) -> Optional[UserRecord]:
        if role not in keys.ROLE_SCOPES:
            raise ValueError(f"Unknown role: {role}. Choose from {', '.join(keys.ROLE_SCOPES)}.")
        user, _ = self._change_user(
            ident, actor, "role_changed",
            lambda row: None if row["role"] == role else (
                "UPDATE users SET role = ? WHERE user_id = ?", (role, row["user_id"]),
                {"from": row["role"], "to": role}))
        return user

    def disable_user(self, ident: str, *, actor: Optional[str] = None) -> Optional[tuple[UserRecord, bool]]:
        who = actor or cli_actor()
        now = keys.format_utc(self._clock())
        user, changed = self._change_user(
            ident, who, "user_disabled",
            lambda row: None if row["disabled_at"] is not None else (
                "UPDATE users SET disabled_at = ?, disabled_by = ? WHERE user_id = ?",
                (now, who, row["user_id"]), {"username": row["username"]}))
        return None if user is None else (user, changed)

    def enable_user(self, ident: str, *, actor: Optional[str] = None) -> Optional[tuple[UserRecord, bool]]:
        user, changed = self._change_user(
            ident, actor, "user_enabled",
            lambda row: None if row["disabled_at"] is None else (
                "UPDATE users SET disabled_at = NULL, disabled_by = NULL WHERE user_id = ?",
                (row["user_id"],), {"username": row["username"]}))
        return None if user is None else (user, changed)

    def get_user(self, ident: str) -> Optional[UserRecord]:
        with closing(self._connect()) as conn:
            row = self._find_user(conn, ident)
        return None if row is None else _user(row)

    def list_users(self, *, include_disabled: bool = True) -> list[UserRecord]:
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT * FROM users ORDER BY rowid").fetchall()
        users = [_user(r) for r in rows]
        return users if include_disabled else [u for u in users if u.status() == "active"]

    def verify_user(self, username: str, password: str) -> Optional[UserRecord]:
        """The user when *password* is right and the user is enabled, else ``None``.

        An unknown or disabled user costs the same work as a wrong password. A hash made with
        weaker parameters, or a weaker algorithm than is now available, is replaced after a
        good check. Failures are not counted here (sign-in does that).
        ``passwords.AlgorithmUnavailable`` is not caught: it is not a wrong password.
        """
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM users WHERE username = ? COLLATE NOCASE",
                               (username,)).fetchone()
        if row is None or row["disabled_at"] is not None:
            passwords.verify_dummy(password)
            return None
        verdict = passwords.verify_password(password, row["password_hash"])
        if not verdict.ok:
            return None
        if verdict.needs_rehash:
            self._rehash(row, password)
        return _user(row)

    def _rehash(self, row: sqlite3.Row, password: str) -> None:
        replacement = passwords.hash_password(password)
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                done = conn.execute(
                    "UPDATE users SET password_hash = ? WHERE user_id = ? AND password_hash = ?",
                    (replacement, row["user_id"], row["password_hash"])).rowcount
                if done:
                    self._user_event(conn, "signin", "password_rehashed", row["user_id"], {})
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise

    # ------------------------------------------------------------------ sessions

    def create_session(self, user_id: str, ip: Optional[str]) -> tuple[str, SessionRecord]:
        """Start a session for *user_id*. Returns the token (shown once; only its hash is
        kept) and the record. Expired sessions are removed on the way."""
        made = session_token.generate_session()
        now = self._clock()
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                self._purge(conn, now)
                conn.execute(
                    "INSERT INTO sessions(session_id, token_hash, user_id, created_at,"
                    " last_seen_at, expires_at, created_ip) VALUES (?,?,?,?,?,?,?)",
                    (made.session_id, made.secret_hash, user_id, keys.format_utc(now),
                     keys.format_utc(now), keys.format_utc(now + ABSOLUTE_LIMIT), ip))
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            row = conn.execute("SELECT * FROM sessions WHERE session_id = ?",
                               (made.session_id,)).fetchone()
        return made.token, _session(row)

    def verify_session(self, token: object) -> Optional[tuple[SessionRecord, UserRecord, str]]:
        """``(session, user, secret)`` for a live session of an enabled user, else ``None``.

        One answer for a malformed token, an unknown id, a wrong secret, an expired session
        and a disabled user. The role is the user's role **now**, not when the session began.
        """
        parsed = session_token.parse_session_token(token)
        if parsed is None:
            return None
        session_id, secret = parsed
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
            user_row = (conn.execute("SELECT * FROM users WHERE user_id = ?", (row["user_id"],)).fetchone()
                        if row is not None else None)
        stored = row["token_hash"] if row is not None else _DUMMY_SESSION_HASH
        matched = hmac.compare_digest(stored, session_token.hash_secret(secret))
        if row is None or not matched or user_row is None or user_row["disabled_at"] is not None:
            return None
        record, now = _session(row), self._clock()
        if now >= record.expires_at or now - record.last_seen_at >= IDLE_LIMIT:
            return None
        return record, _user(user_row), secret

    def touch_session(self, session_id: str) -> None:
        """Note that the session was used just now (the caller limits how often)."""
        with closing(self._connect(create=False)) as conn:
            conn.execute("UPDATE sessions SET last_seen_at = ? WHERE session_id = ?",
                         (keys.format_utc(self._clock()), session_id))

    def end_session(self, session_id: str) -> bool:
        with closing(self._connect()) as conn:
            return conn.execute("DELETE FROM sessions WHERE session_id = ?",
                                (session_id,)).rowcount > 0

    def end_user_sessions(self, user_id: str) -> int:
        with closing(self._connect()) as conn:
            return conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,)).rowcount

    def purge_expired_sessions(self) -> int:
        with closing(self._connect()) as conn:
            return self._purge(conn, self._clock())

    @staticmethod
    def _purge(conn: sqlite3.Connection, now: datetime) -> int:
        return conn.execute(
            "DELETE FROM sessions WHERE expires_at <= ? OR last_seen_at <= ?",
            (keys.format_utc(now), keys.format_utc(now - IDLE_LIMIT))).rowcount

    def user_events(self) -> list[UserEvent]:
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT * FROM user_events ORDER BY id").fetchall()
        return [UserEvent(r["id"], keys.parse_utc(r["at"]), r["actor"], r["event"], r["user_id"],
                          json.loads(r["detail"] or "{}")) for r in rows]

    def events(self) -> list[KeyEvent]:
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT * FROM key_events ORDER BY id").fetchall()
        return [KeyEvent(r["id"], keys.parse_utc(r["at"]), r["actor"], r["event"], r["key_id"],
                         json.loads(r["detail"] or "{}")) for r in rows]


def _existing_uri(db: Path) -> str:
    """A SQLite URI that opens *db* read-write and refuses to create it."""
    path = db.absolute().as_posix()
    if path.startswith("//"):                     # UNC: keep SQLite from reading a host name
        path = "//" + path
    return f"file:{quote(path, safe='/:')}?mode=rw"


def _split_statements(script: str) -> list[str]:
    """Split the schema on top-level semicolons (triggers contain one inside BEGIN...END)."""
    statements, current, depth = [], [], 0
    for line in script.strip().splitlines():
        current.append(line)
        upper = line.strip().upper()
        if upper.startswith("BEGIN"):
            depth += 1
        if upper.endswith("END;"):
            depth -= 1
        if depth <= 0 and line.rstrip().endswith(";"):
            statements.append("\n".join(current))
            current = []
    return statements
