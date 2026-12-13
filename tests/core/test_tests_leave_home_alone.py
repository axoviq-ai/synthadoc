# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
from pathlib import Path

from synthadoc.security.paths import synthadoc_home


def test_the_suite_never_writes_to_the_real_synthadoc_home():
    assert synthadoc_home() != Path.home() / ".synthadoc"
