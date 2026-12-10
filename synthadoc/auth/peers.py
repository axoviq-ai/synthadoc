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

import re
import secrets
from typing import Optional

RESERVED_PREFIX = "peer-"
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
