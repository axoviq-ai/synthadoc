# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026-2027 Paul Chen / axoviq.com
"""A refused force points to refresh, which a contributor may use."""
from synthadoc.auth.scope_map import FORCE_NEEDS_OPERATE


def test_the_force_refusal_mentions_refresh():
    assert "--refresh" in FORCE_NEEDS_OPERATE
