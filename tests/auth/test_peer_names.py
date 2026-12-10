# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""Peer key names: ``peer-<coordinator wiki id>.<8 hex>``, the only identity a sensitive wiki checks."""
from __future__ import annotations

import re

import pytest

from synthadoc.auth import keys, peers

ID = "0b6f3d1e-5c0a-4b7e-9d2a-1f3c5e7a9b11"


def test_name_round_trips_and_is_a_valid_key_name():
    name = peers.peer_key_name(ID, "abcd1234")
    assert name == f"peer-{ID}.abcd1234" and len(name) == 50
    assert keys.validate_name(name) == name
    assert peers.coordinator_of(name) == ID


def test_default_suffix_is_random_hex():
    a, b = peers.peer_key_name(ID), peers.peer_key_name(ID)
    assert a != b
    assert all(re.fullmatch(rf"peer-{ID}\.[0-9a-f]{{8}}", n) for n in (a, b))


@pytest.mark.parametrize("name", [
    f"peer-{ID}", f"peer-{ID}.ABCD1234", f"peer-{ID}.abcd123", f"peer-{ID}.abcd12345",
    "peer-NOT-A-UUID.abcd1234", f"peer-{ID.upper()}.abcd1234", "alice", "",
])
def test_coordinator_of_rejects_lookalikes(name):
    assert peers.coordinator_of(name) is None


def test_is_reserved_is_case_insensitive():
    assert peers.is_reserved("peer-x") and peers.is_reserved("Peer-X")
    assert not peers.is_reserved("my-peer-key")
