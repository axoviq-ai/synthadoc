# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026-2027 Paul Chen / axoviq.com
"""Held source text stays in its own folder, whatever the slug says."""
import pytest

from synthadoc.core import pending_sources


@pytest.mark.parametrize("slug", ["..", ".", "", "../..", "a/../..", "/etc"])
def test_a_slug_cannot_reach_outside_the_pending_folder(tmp_path, slug):
    kept = tmp_path / ".synthadoc" / "extracted" / "kept.txt"
    pending_sources.hold(tmp_path, "page", "doc", "NEW", [])
    kept.write_text("OLD", encoding="utf-8")

    for act in (pending_sources.drop, pending_sources.apply):
        with pytest.raises(PermissionError):
            act(tmp_path, slug)

    assert kept.read_text(encoding="utf-8") == "OLD"
    assert (tmp_path / ".synthadoc" / "extracted" / "pending" / "page" / "doc.txt").exists()
