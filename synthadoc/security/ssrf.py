# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""The SSRF guard. The code is ``synthadoc/skills/net_guard.py``, shared with the url skill.

This name is that same module object, so settings and test patches apply to both.
"""
import sys

from synthadoc.skills import net_guard

sys.modules[__name__] = net_guard
