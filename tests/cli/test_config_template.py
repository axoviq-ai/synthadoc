# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Peter White / axoviq.com
"""The ``config.toml`` written for a new wiki: complete, in step with the engine, readable."""
import dataclasses
import re
import tomllib

import pytest

from synthadoc.cli._init import _CONFIG_TOML
from synthadoc.cli._utils import _patch_toml
from synthadoc.config import AgentConfig, AgentsConfig, Config, load_config

TEXT = _CONFIG_TOML.format(domain="D", display_name="w", port=7077)

# New wikis deliberately start differently from an empty config.
DIFFERENT = {("server", "port"), ("wiki", "domain"), ("wiki", "display_name"),
             ("search", "vector"), ("lint", "adversarial_gate_threshold"),
             ("security", "sensitive_scan_enabled")}
# Not offered: unused by the engine, internal, structured, or not released.
LEFT_OUT = {
    ("server", "reload"), ("ingest", "chunk_size"), ("ingest", "chunk_overlap"),
    ("queue", "max_parallel_ingest"), ("cost", "auto_resolve_confidence_threshold"),
    ("content_health", "token_budget"), ("lint", "contradiction_resolver_timeout_seconds"),
    ("web_search", "provider"), ("security", "custom_patterns"),
}
SECTIONS = ["wiki", "server", "ingest", "query", "search", "lint", "content_health", "chat",
            "cost", "queue", "web_search", "audit", "logs", "security"]
AGENT_SETTINGS = ["llm_timeout_seconds", "scaffold_max_tokens", "query_max_tokens",
                  "workflow_max_tokens"]


@pytest.fixture
def loaded(tmp_path, monkeypatch):
    for name in ("ALLOW_EXTERNAL_PATHS", "ALLOW_PRIVATE_URLS", "TRUST_PROXY_ENV", "ALLOW_PLAIN_HTTP"):
        monkeypatch.delenv(f"SYNTHADOC_{name}", raising=False)
    path = tmp_path / "config.toml"
    path.write_text(TEXT, encoding="utf-8")
    return load_config(project_config=path)


def _defaults():
    return Config(agents=AgentsConfig(default=AgentConfig(provider="gemini", model="m")))


@pytest.mark.parametrize("section", SECTIONS)
def test_section_lists_every_setting_with_the_engine_default(loaded, section):
    raw = tomllib.loads(TEXT)[section]
    default = getattr(_defaults(), section)
    for field in dataclasses.fields(default):
        key = (section, field.name)
        if key in LEFT_OUT:
            assert field.name not in raw, key
            continue
        assert field.name in raw, f"{key} is missing from the template"
        if key not in DIFFERENT:
            assert getattr(getattr(loaded, section), field.name) == getattr(default, field.name), key
    assert set(raw) <= {f.name for f in dataclasses.fields(default)}, "unknown setting"


def test_agent_settings_are_written_with_the_engine_default(loaded):
    raw = tomllib.loads(TEXT)["agents"]
    assert set(raw) == {"default", *AGENT_SETTINGS}
    for name in AGENT_SETTINGS:
        assert getattr(loaded.agents, name) == getattr(_defaults().agents, name), name


def test_the_deliberate_differences(loaded):
    assert loaded.search.vector == "auto"
    assert loaded.lint.adversarial_gate_threshold == 2
    assert loaded.security.sensitive_scan_enabled is True


def test_comments_are_above_settings_and_short():
    for line in TEXT.splitlines():
        if line and not line.startswith("#"):
            assert " #" not in line, f"trailing comment: {line}"
        if line.startswith("#") and "https://" not in line:
            assert len(line) <= 90, line


def test_authentication_is_not_switched_on_by_the_template():
    """The settings under [server] are offered; [auth] itself is added by the operator, who
    follows the authentication handbook (turning it on is a deliberate step, in order)."""
    assert "auth" not in tomllib.loads(TEXT)
    assert not re.search(r"(?m)^(\[auth\]|enforce\b)", TEXT)


@pytest.mark.parametrize("line", [l for l in TEXT.splitlines()
                                  if re.match(r"# (default|lint) = \{", l)])
def test_every_commented_model_line_works_when_uncommented(tmp_path, line):
    setting = line[2:]
    text = re.sub(r"(?m)^default = .*$" if setting.startswith("default") else r"(?m)^(default = .*)$",
                  (lambda m: setting) if setting.startswith("default")
                  else (lambda m: m.group(1) + "\n" + setting), TEXT, count=1)
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    load_config(project_config=path)


def test_cli_edits_replace_the_line_instead_of_adding_one(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(TEXT, encoding="utf-8")
    _patch_toml(path, "ingest", {"staging_policy": "all", "staging_confidence_min": "low"})
    cfg = load_config(project_config=path)                  # a duplicate key would not parse
    assert (cfg.ingest.staging_policy, cfg.ingest.staging_confidence_min) == ("all", "low")
    assert len(re.findall(r"(?m)^port\s*=", TEXT)) == 1     # restore rewrites this line
