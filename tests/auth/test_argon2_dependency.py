# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""argon2 is installed everywhere; on an Intel Mac the bindings are held to the last release
that has a wheel there (26.x ships only a source archive, which needs a compiler)."""
from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

packaging = pytest.importorskip("packaging.requirements")

PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"
INTEL_MAC = {"sys_platform": "darwin", "platform_machine": "x86_64"}
OTHERS = [
    {"sys_platform": "darwin", "platform_machine": "arm64"},
    {"sys_platform": "linux", "platform_machine": "x86_64"},
    {"sys_platform": "win32", "platform_machine": "AMD64"},
]


def _requirement(name: str):
    deps = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]["dependencies"]
    found = [packaging.Requirement(d) for d in deps if packaging.Requirement(d).name == name]
    assert len(found) == 1, name
    return found[0]


def test_argon2_cffi_is_required_on_every_platform():
    requirement = _requirement("argon2-cffi")
    assert requirement.marker is None
    assert requirement.specifier.contains("23.1.0") and not requirement.specifier.contains("22.0")


def test_the_bindings_are_capped_below_26_on_intel_mac_only():
    requirement = _requirement("argon2-cffi-bindings")
    assert requirement.marker.evaluate(INTEL_MAC)
    assert all(not requirement.marker.evaluate(env) for env in OTHERS)
    assert requirement.specifier.contains("25.1.0") and not requirement.specifier.contains("26.2.0")
