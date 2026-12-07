# SPDX-License-Identifier: AGPL-3.0-or-later
"""Manual, credentialed check: does the real okf-consume skill read our exported bundle?

Not run by default pytest (matches live_cli_test.py / live_plugin_test.py — needs real
tooling installed and a live agent loop, not just a mocked HTTP call).

Setup (one-time):
    1. Export a bundle: synthadoc export --format okf --output ~/exports/ -w <wiki>
    2. Install the okf plugin in Claude Code from the marketplace at
       https://github.com/open-knowledge-format/open-knowledge-format
       (.claude-plugin/marketplace.json in that repo), which provides the okf-consume skill.
    3. In a Claude Code session with that plugin installed, point it at the exported
       bundle directory and ask it a real question about the wiki's content, e.g.:
           "Using the okf-consume skill, answer from the bundle at
            ~/exports/<wiki>-okf-<date>/: <a real question about the wiki's content>"
    4. Confirm the response follows the skill's procedure: it finds the bundle root via
       index.md, reports a trust tier (unverified/machine-confirmed/human-reviewed) and
       freshness for each concept it used, and cites sources — not just a plain answer.

This file intentionally holds no pytest test functions; it is a runbook, not an automated
check. Automated spec-conformance is covered by tests/integration/test_okf_v03_conformance.py,
which runs the skill's own validate.py and scan.py scripts against our exports mechanically.
"""
