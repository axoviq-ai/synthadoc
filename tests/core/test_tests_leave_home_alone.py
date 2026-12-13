# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
import subprocess
import sys
from pathlib import Path

from synthadoc.security.paths import synthadoc_home


def test_the_suite_never_writes_to_the_real_synthadoc_home():
    assert synthadoc_home() != Path.home() / ".synthadoc"


def test_live_tests_get_the_users_home_back():
    """The CLI that a live test starts must find the installed wikis."""
    repo = Path(__file__).parents[2]
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/live/test_live_home.py", "-q", "-p", "no:cacheprovider"],
        cwd=repo, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
