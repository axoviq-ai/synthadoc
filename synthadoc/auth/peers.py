# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Cross-wiki peers: the key a coordinator holds for each wiki it may read.

A coordinator wiki A reads wiki B through a ``read`` API key made on B and kept in A's secret
home (``SecretRef("peers", A_id, B_id)``). The key's *name* is the only identity B checks, so
the name is ``peer-<A's wiki id>.<8 hex>`` and ``key create`` refuses the ``peer-`` prefix:
only ``link`` makes such a key. The suffix exists because active key names are unique and a
rotation needs the old and the new key side by side.
"""
from __future__ import annotations

import logging
import re
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional
from urllib.parse import urlsplit

from synthadoc.auth import keys
from synthadoc.auth.admin_key import clean_key
from synthadoc.auth.store import AuthStore, cli_actor
from synthadoc.security import paths
from synthadoc.security.secret_store import (Secret, SecretRef, SecretStore, SecretStoreError,
                                             open_store)

logger = logging.getLogger(__name__)

RESERVED_PREFIX = keys.PEER_PREFIX
_NAME_RE = re.compile(
    r"^peer-([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.[0-9a-f]{8}$")


def peer_key_name(coordinator_id: str, suffix: Optional[str] = None) -> str:
    """``peer-<coordinator id>.<suffix>``; the suffix is 8 random hex digits unless given."""
    return f"{RESERVED_PREFIX}{coordinator_id}.{suffix or secrets.token_hex(4)}"


def coordinator_of(name: str) -> Optional[str]:
    """The coordinator's wiki id when *name* is a peer key name, else ``None``."""
    match = _NAME_RE.match(name) if isinstance(name, str) else None
    return match.group(1) if match else None


def is_reserved(name: str) -> bool:
    return name.lower().startswith(RESERVED_PREFIX)


# ------------------------------------------------------------------ the sensitive policy

_LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})


@dataclass(frozen=True)
class PeerPolicy:
    """What a wiki says about being read by a coordinator (from its own ``[auth]``)."""
    sensitive: bool
    allow: frozenset[str]
    unreadable: bool = False


def read_policy(peer_root: Path) -> PeerPolicy:
    """The policy in *peer_root*'s ``config.toml``. No file means the default (a wiki that
    never set the flag); a file that is there but cannot be read or parsed means
    ``sensitive``, so a mistake hides a wiki instead of exposing it."""
    config = Path(peer_root) / ".synthadoc" / "config.toml"
    try:
        try:
            import tomllib
        except ImportError:                                   # pragma: no cover (Python < 3.11)
            import tomli as tomllib                           # type: ignore[no-redef]
        from synthadoc.config import _parse_auth
        try:
            text = config.read_text(encoding="utf-8")
        except (FileNotFoundError, NotADirectoryError):
            return PeerPolicy(False, frozenset())            # nothing there: the default
        raw = tomllib.loads(text)                            # any other failure is not "absent"
        auth = _parse_auth(raw.get("auth", {}))
    except Exception:                                         # noqa: BLE001 - fail closed
        logger.warning("cannot read the cross-wiki policy of %s; treating it as sensitive",
                       Path(peer_root).name)
        return PeerPolicy(True, frozenset(), True)
    return PeerPolicy(auth.sensitive, frozenset(auth.cross_wiki_allow))


def admits(policy: PeerPolicy, coordinator_id: Optional[str]) -> bool:
    """May the coordinator with this wiki id read a wiki with this policy?"""
    if not policy.sensitive:
        return True
    return (not policy.unreadable) and coordinator_id is not None and coordinator_id in policy.allow


def is_loopback_url(url: str) -> bool:
    """Does *url* point at this machine? Such a call must not go through a proxy."""
    return (urlsplit(url).hostname or "").lower() in _LOOPBACK


def is_same_machine(entry: dict) -> bool:
    """A registry entry on this machine: no ``host``, or a loopback one."""
    return str(entry.get("host", "127.0.0.1")).lower() in _LOOPBACK


# ----------------------------------------------------------------------- link and unlink

class PeerLinkError(Exception):
    """A link problem whose message is safe to print."""


@dataclass(frozen=True)
class LinkResult:
    peer_id: str
    key_id: str
    key_name: str
    replaced: bool


@dataclass(frozen=True)
class LinkedPeer:
    peer_id: Optional[str]          # None: the peer has no wiki id yet, so nothing can be linked
    key_id: Optional[str]
    stored: bool


def _read_ids(coordinator_root: Path, peer_root: Path) -> Optional[tuple[str, str]]:
    """Both wiki ids, or ``None`` if either wiki has none (or an unreadable one). Reading
    never makes an id: listing and unlinking must not write into wikis."""
    coordinator_id = paths.read_wiki_id(coordinator_root)
    peer_id = paths.read_wiki_id(peer_root)
    return (coordinator_id, peer_id) if coordinator_id and peer_id else None


def _peer_keys(peer_store: AuthStore, coordinator_id: str):
    return [k for k in peer_store.list_keys() if coordinator_of(k.name) == coordinator_id]


def link(coordinator_root: Path, peer_root: Path, *,
         store: Optional[SecretStore] = None) -> LinkResult:
    """Let the coordinator read the peer: a ``read`` key on the peer, kept in the coordinator's
    secret home. Linking again replaces the key. The new key is stored before the old ones are
    revoked, so a failure part-way leaves the old link working."""
    # Refuse before writing anything into the peer: only the coordinator (the wiki the
    # operator is acting on) may get an id here; the peer gets one once the link is allowed.
    if Path(coordinator_root).resolve() == Path(peer_root).resolve():
        raise PeerLinkError("A wiki cannot be linked to itself.")
    coordinator_id = paths.ensure_wiki_id(coordinator_root)
    if not admits(read_policy(peer_root), coordinator_id):
        raise PeerLinkError(
            f"{Path(peer_root).name} is a sensitive wiki and does not allow this coordinator. "
            f'Add this line to its [auth] section, restart it, and run link again:\n'
            f'  cross_wiki_allow = ["{coordinator_id}"]')
    peer_id = paths.ensure_wiki_id(peer_root)
    if coordinator_id == peer_id:
        raise PeerLinkError("A wiki cannot be linked to a copy of itself (the same wiki id).")
    store = store or open_store(wiki_root=coordinator_root)
    peer_store = AuthStore.open(peer_root, create=True)
    ref = SecretRef("peers", coordinator_id, peer_id)
    with store.lock(ref):
        old = _peer_keys(peer_store, coordinator_id)
        made = peer_store.create_key(peer_key_name(coordinator_id), ("read",), actor=cli_actor(),
                                   allow_reserved=True)
        try:
            store.put(ref, made.key.encode("ascii"))
        except BaseException:
            peer_store.revoke_key(made.record.key_id)         # no orphan key for a secret nobody holds
            raise
        for record in old:
            peer_store.revoke_key(record.key_id)
    return LinkResult(peer_id, made.record.key_id, made.record.name, bool(old))


def unlink(coordinator_root: Path, peer_root: Path, *,
           store: Optional[SecretStore] = None) -> bool:
    """Revoke the peer's keys for this coordinator and delete the stored secret.
    ``True`` when anything was removed."""
    ids = _read_ids(coordinator_root, peer_root)
    if ids is None:
        return False                                          # no id, so nothing was linked
    coordinator_id, peer_id = ids
    store = store or open_store(wiki_root=coordinator_root)
    ref = SecretRef("peers", coordinator_id, peer_id)
    removed = False
    with store.lock(ref):
        peer_store = AuthStore.open(peer_root, create=False)
        if peer_store is not None:
            for record in _peer_keys(peer_store, coordinator_id):
                peer_store.revoke_key(record.key_id)
                removed = True
        if store.get(ref) is not None:
            store.delete(ref)
            removed = True
    return removed


def linked(coordinator_root: Path, peer_root: Path, *,
           store: Optional[SecretStore] = None) -> LinkedPeer:
    """Whether the coordinator holds a key for the peer, and that key's id on the peer."""
    ids = _read_ids(coordinator_root, peer_root)
    if ids is None:
        return LinkedPeer(paths.read_wiki_id(peer_root), None, False)
    coordinator_id, peer_id = ids
    store = store or open_store(wiki_root=coordinator_root)
    has_secret = store.get(SecretRef("peers", coordinator_id, peer_id)) is not None
    peer_store = AuthStore.open(peer_root, create=False)
    active = _peer_keys(peer_store, coordinator_id) if peer_store is not None else []
    return LinkedPeer(peer_id, active[0].key_id if active else None, has_secret)


def load_keys(coordinator_root: Path, peer_ids: Iterable[str], *,
              store: Optional[SecretStore] = None) -> dict[str, Secret]:
    """The stored key for each peer id that has one. Blocking: call it off the event loop.
    With no *store*, a key the deployment supplies in the environment wins over the file."""
    coordinator_id = paths.read_wiki_id(coordinator_root)   # reading never makes an id
    if coordinator_id is None:
        return {}
    stores = [store] if store is not None else [open_store(backend="env"),
                                                 open_store(wiki_root=coordinator_root)]
    found: dict[str, Secret] = {}
    for peer_id in peer_ids:
        ref = SecretRef("peers", coordinator_id, peer_id)
        for candidate in stores:
            secret = candidate.get(ref)
            if secret is not None:
                found[peer_id] = secret
                break
    return found


# ------------------------------------------------------------- what a coordinator may call

def eligible_peers(registry: dict, own_name: str, own_root: Path) -> dict[str, dict]:
    """The registry entries a coordinator may fan out to: itself, and every wiki whose own
    policy admits this coordinator. A sensitive wiki that does not name us is dropped here,
    before routing, so its purpose summary never reaches the routing model. An entry with no
    ``path`` (or a folder that is gone) has the default policy."""
    own_id = paths.read_wiki_id(own_root)                 # never creates an id
    kept: dict[str, dict] = {}
    for name, entry in registry.items():
        if name == own_name:
            kept[name] = entry
            continue
        path = entry.get("path") if isinstance(entry, dict) else None
        policy = read_policy(Path(path)) if path else PeerPolicy(False, frozenset())
        if admits(policy, own_id):
            kept[name] = entry
        else:
            logger.info("cross-wiki: %s is excluded (sensitive)", name)
    return kept


def peer_headers(own_root: Path, registry: dict, own_name: str, *,
                 allow_plain_http: bool) -> dict[str, dict[str, str]]:
    """``{wiki name: headers}``: a bearer header for each peer this coordinator holds a key
    for, ``{}`` for the others. A key is sent only to a loopback address, unless the operator
    allowed plain HTTP. Blocking: call it off the event loop."""
    ids: dict[str, str] = {}
    for name, entry in registry.items():
        path = entry.get("path") if isinstance(entry, dict) else None
        if name == own_name or not path:
            continue
        peer_id = paths.read_wiki_id(Path(path))
        if peer_id and (allow_plain_http or is_same_machine(entry)):
            ids[name] = peer_id
    try:
        keys_by_id = load_keys(own_root, set(ids.values())) if ids else {}
    except (SecretStoreError, paths.SecretPathError) as exc:
        # A broken secret home must not fail the whole query: peers that need a key will
        # answer "not linked", and the reason is in the log.
        logger.warning("cross-wiki: peer keys cannot be read (%s)",
                       getattr(exc, "public_message", "secret storage unavailable"))
        keys_by_id = {}
    out: dict[str, dict[str, str]] = {name: {} for name in registry}
    for name, peer_id in ids.items():
        secret = keys_by_id.get(peer_id)
        if secret is not None:
            out[name] = {"Authorization": "Bearer " + clean_key(secret.reveal())}
    return out
