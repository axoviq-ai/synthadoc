# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""Live tests run against the user's installed wikis and their running servers."""
import pytest

from tests.conftest import USERS_HOME_ENV


@pytest.fixture(autouse=True, scope="package")
def users_synthadoc_home():
    """Undo the suite's temporary SYNTHADOC_HOME, so the CLI finds the wiki registry and keys.

    Package scope runs this before the module-scoped fixtures that start CLI commands.
    """
    with pytest.MonkeyPatch.context() as mp:
        if USERS_HOME_ENV is None:
            mp.delenv("SYNTHADOC_HOME", raising=False)
        else:
            mp.setenv("SYNTHADOC_HOME", USERS_HOME_ENV)
        yield
