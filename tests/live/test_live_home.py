# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""Live tests drive installed wikis, so they need the user's Synthadoc home. No server needed."""
import os

from tests.conftest import USERS_HOME_ENV


def test_live_tests_use_the_users_synthadoc_home():
    assert os.environ.get("SYNTHADOC_HOME") == USERS_HOME_ENV
