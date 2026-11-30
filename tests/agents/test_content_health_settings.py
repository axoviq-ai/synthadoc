# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""``[content_health]`` in config.toml reaches the loader and every content scan."""
import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

import synthadoc.agents
from synthadoc.config import load_config

AGENTS_DIR = Path(synthadoc.agents.__file__).parent
# Ten words: thin under the default of 40, not under 5.
PAGE = "# Title\n\n## Short\n\none two three four five six seven eight nine ten\n"


def _config(tmp_path, section=""):
    path = tmp_path / "config.toml"
    path.write_text('[agents]\ndefault = { provider = "gemini", model = "m" }\n' + section,
                    encoding="utf-8")
    return load_config(project_config=path)


def test_config_values_are_loaded(tmp_path):
    cfg = _config(tmp_path, "[content_health]\nthin_section_min_words = 7\ntoken_budget = 123\n")
    assert cfg.content_health.thin_section_min_words == 7
    assert cfg.content_health.token_budget == 123


def test_defaults_apply_without_the_section(tmp_path):
    cfg = _config(tmp_path)
    assert cfg.content_health.thin_section_min_words == 40
    assert cfg.content_health.token_budget == 50_000


@pytest.mark.parametrize("minimum,thin", [(40, True), (5, False)])
def test_workflow_rescan_uses_the_given_minimum(minimum, thin):
    from synthadoc.agents.workflows._tools import _rescan_content_health

    page = SimpleNamespace(content=PAGE, content_health_issues=[])
    _rescan_content_health(page, "p", minimum)
    assert any("min" in i["description"] for i in page.content_health_issues) is thin


def _calls(name):
    for path in AGENTS_DIR.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                called = getattr(node.func, "id", getattr(node.func, "attr", ""))
                if called.lstrip("_") == name:
                    yield f"{path.name}:{node.lineno}", node


def test_every_content_scan_passes_the_minimum():
    """A call that omits it silently falls back to 40, whatever the config says."""
    scans = [(where, c) for where, c in _calls("scan_page") if not where.startswith("retract")]
    rescans = list(_calls("rescan_content_health"))
    assert scans and rescans
    assert [w for w, c in scans if len(c.args) + len(c.keywords) < 3] == []
    assert [w for w, c in rescans if len(c.args) + len(c.keywords) < 3] == []


def test_the_workflow_context_gets_the_configured_minimum():
    contexts = [c for where, c in _calls("WorkflowContext") if where.startswith("action_agent")]
    assert contexts
    for call in contexts:
        assert "thin_section_min_words" in {k.arg for k in call.keywords}
