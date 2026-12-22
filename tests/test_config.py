# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
import pytest
from pathlib import Path
from synthadoc.config import Config, AgentConfig, load_config, ChatConfig


def test_load_minimal_config(tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text('[agents]\ndefault = { provider = "anthropic", model = "claude-opus-4-6" }\n')
    cfg = load_config(project_config=cfg_file)
    assert cfg.agents.default.provider == "anthropic"
    assert cfg.agents.default.model == "claude-opus-4-6"


def test_agent_override_inherits_default(tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[agents]\ndefault = { provider = "anthropic", model = "claude-opus-4-6" }\n'
        'lint = { model = "claude-haiku-4-5" }\n'
    )
    cfg = load_config(project_config=cfg_file)
    lint = cfg.agents.resolve("lint")
    assert lint.provider == "anthropic"
    assert lint.model == "claude-haiku-4-5"


def test_agent_thinking_disabled_parsed(tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[agents]\ndefault = { provider = "minimax", model = "MiniMax-M3", thinking = "disabled" }\n'
    )
    cfg = load_config(project_config=cfg_file)
    assert cfg.agents.default.thinking == "disabled"


def test_agent_thinking_defaults_to_empty(tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text('[agents]\ndefault = { provider = "minimax", model = "MiniMax-M3" }\n')
    cfg = load_config(project_config=cfg_file)
    assert cfg.agents.default.thinking == ""


def test_agent_thinking_invalid_value_raises(tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[agents]\ndefault = { provider = "minimax", model = "MiniMax-M3", thinking = "always" }\n'
    )
    with pytest.raises(Exception, match="Invalid thinking value"):
        load_config(project_config=cfg_file)


def test_agent_thinking_propagates_through_resolve(tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[agents]\ndefault = { provider = "minimax", model = "MiniMax-M3", thinking = "disabled" }\n'
        'query = { model = "MiniMax-M3" }\n'
    )
    cfg = load_config(project_config=cfg_file)
    resolved = cfg.agents.resolve("query")
    assert resolved.thinking == "disabled"


def test_agent_max_num_ctx_parsed(tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[agents]\ndefault = { provider = "ollama", model = "qwen3.5:4b", max_num_ctx = 16384 }\n'
    )
    cfg = load_config(project_config=cfg_file)
    assert cfg.agents.default.max_num_ctx == 16384


def test_agent_max_num_ctx_defaults_to_zero(tmp_path):
    """0 means 'use the provider's own default' (OllamaProvider: 65536)."""
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text('[agents]\ndefault = { provider = "ollama", model = "qwen3.5:4b" }\n')
    cfg = load_config(project_config=cfg_file)
    assert cfg.agents.default.max_num_ctx == 0


def test_agent_max_num_ctx_negative_raises(tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[agents]\ndefault = { provider = "ollama", model = "qwen3.5:4b", max_num_ctx = -1 }\n'
    )
    with pytest.raises(Exception, match="Invalid max_num_ctx value"):
        load_config(project_config=cfg_file)


def test_agent_max_num_ctx_propagates_through_resolve(tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[agents]\ndefault = { provider = "ollama", model = "qwen3.5:4b", max_num_ctx = 8192 }\n'
        'query = { model = "qwen3.5:4b" }\n'
    )
    cfg = load_config(project_config=cfg_file)
    resolved = cfg.agents.resolve("query")
    assert resolved.max_num_ctx == 8192


def test_build_default_agents_config_returns_none():
    """_build_default_agents_config is a sentinel that returns None (line 278)."""
    from synthadoc.config import _build_default_agents_config
    result = _build_default_agents_config()
    assert result is None


def test_raw_to_config_raises_when_source_has_agents_but_no_default():
    """source_has_agents=True with no agents.default → ValueError (line 308)."""
    from synthadoc.config import _raw_to_config
    with pytest.raises(ValueError, match="agents.default"):
        _raw_to_config({"agents": {}}, source_has_agents=True)


def test_raw_to_config_raises_when_no_default_in_raw():
    """source_has_agents=False with no agents.default → ValueError (line 318)."""
    from synthadoc.config import _raw_to_config
    with pytest.raises(ValueError, match="agents.default"):
        _raw_to_config({}, source_has_agents=False)


def test_cost_defaults():
    cfg = load_config()
    assert cfg.cost.soft_warn_usd == 0.50
    assert cfg.cost.hard_gate_usd == 2.00
    assert cfg.cost.auto_resolve_confidence_threshold == 0.85


def test_ingest_defaults():
    cfg = load_config()
    assert cfg.ingest.max_pages_per_ingest == 15


def test_queue_defaults():
    cfg = load_config()
    assert cfg.queue.max_parallel_ingest == 4
    assert cfg.queue.max_retries == 3
    assert cfg.queue.backoff_base_seconds == 5


def test_unlimited_wikis(tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[wikis]\nresearch = "~/wikis/research"\nwork = "~/wikis/work"\n'
        'life = "~/wikis/life"\nhobby = "~/wikis/hobby"\nhealth = "~/wikis/health"\n'
    )
    cfg = load_config(project_config=cfg_file)
    assert len(cfg.wikis) == 5
    assert "life" in cfg.wikis
    assert "hobby" in cfg.wikis


def test_project_config_overrides_global(tmp_path):
    global_cfg = tmp_path / "global.toml"
    project_cfg = tmp_path / "project.toml"
    global_cfg.write_text('[agents]\ndefault = { provider = "anthropic", model = "claude-opus-4-6" }\n')
    project_cfg.write_text('[agents]\ndefault = { provider = "openai", model = "gpt-4o" }\n')
    cfg = load_config(global_config=global_cfg, project_config=project_cfg)
    assert cfg.agents.default.provider == "openai"
    assert cfg.agents.default.model == "gpt-4o"


def test_config_path_prefers_project_over_global(tmp_path):
    """config_path must record which file was actually loaded, preferring
    project_config (the wiki's own <wiki>/.synthadoc/config.toml at every
    real call site) over global_config — used by error messages that point
    the user at the real file to edit."""
    global_cfg = tmp_path / "global.toml"
    project_cfg = tmp_path / "project.toml"
    global_cfg.write_text('[agents]\ndefault = { provider = "anthropic", model = "claude-opus-4-6" }\n')
    project_cfg.write_text('[agents]\ndefault = { provider = "openai", model = "gpt-4o" }\n')
    cfg = load_config(global_config=global_cfg, project_config=project_cfg)
    assert cfg.config_path == project_cfg


def test_config_path_falls_back_to_global_when_no_project_config(tmp_path):
    global_cfg = tmp_path / "global.toml"
    global_cfg.write_text('[agents]\ndefault = { provider = "anthropic", model = "claude-opus-4-6" }\n')
    cfg = load_config(global_config=global_cfg)
    assert cfg.config_path == global_cfg


def test_config_path_none_when_no_file_loaded():
    cfg = load_config()
    assert cfg.config_path is None


def test_config_path_none_when_project_config_path_does_not_exist(tmp_path):
    missing = tmp_path / "does-not-exist.toml"
    cfg = load_config(project_config=missing)
    assert cfg.config_path is None


def test_all_providers_commented_out_raises_config_error(tmp_path):
    """[agents] present but every 'default =' line commented out must raise,
    not silently fall back to gemini — the user almost certainly forgot to
    uncomment a choice, and starting on an unintended provider with no
    warning is exactly the failure mode to avoid."""
    from synthadoc.errors import ConfigError, CFG_NO_PROVIDER
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        "[agents]\n"
        "# default = { provider = \"gemini\", model = \"gemini-2.5-flash-lite\" }\n"
        "# default = { provider = \"anthropic\", model = \"claude-opus-4-6\" }\n"
    )
    with pytest.raises(ConfigError) as exc_info:
        load_config(project_config=cfg_file)
    assert exc_info.value.code == CFG_NO_PROVIDER
    assert "every 'default =' line" in str(exc_info.value)
    assert "Uncomment exactly one" in exc_info.value.hint


def test_all_providers_commented_out_message_names_short_path(tmp_path):
    """The error must name the real file (shortened to the wiki-dir-relative
    form, same privacy rule as MissingApiKeyError) so the user knows exactly
    which config.toml to edit."""
    from synthadoc.errors import ConfigError
    wiki_dir = tmp_path / "history-of-computing"
    cfg_file = wiki_dir / ".synthadoc" / "config.toml"
    cfg_file.parent.mkdir(parents=True)
    cfg_file.write_text("[agents]\n# default = { provider = \"gemini\", model = \"x\" }\n")
    with pytest.raises(ConfigError) as exc_info:
        load_config(project_config=cfg_file)
    assert "history-of-computing/.synthadoc/config.toml" in str(exc_info.value)
    assert str(tmp_path) not in str(exc_info.value)


def test_agents_section_entirely_absent_still_defaults_silently(tmp_path):
    """A config.toml with NO [agents] section at all (e.g. a project_config
    that only declares [wikis]) is a legitimately different case from
    'present but commented out' — it never claimed to configure agents, so
    the silent gemini default stays correct here."""
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text('[wikis]\nfoo = { path = "/tmp/foo" }\n')
    cfg = load_config(project_config=cfg_file)
    assert cfg.agents.default.provider == "gemini"


def test_missing_agents_default_raises(tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text('[cost]\nsoft_warn_usd = 0.10\n')
    with pytest.raises(ValueError, match="agents.default"):
        load_config(global_config=cfg_file)


def test_all_providers_commented_out_raises_config_error_via_global_config(tmp_path):
    """B-10 (v1.5.0-code-review.md): the generic ValueError below must not
    shadow CFG_NO_PROVIDER when the commented-out-default file is passed as
    global_config rather than project_config — same condition, better error."""
    from synthadoc.errors import ConfigError, CFG_NO_PROVIDER
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        "[agents]\n"
        "# default = { provider = \"gemini\", model = \"gemini-2.5-flash-lite\" }\n"
    )
    with pytest.raises(ConfigError) as exc_info:
        load_config(global_config=cfg_file)
    assert exc_info.value.code == CFG_NO_PROVIDER


def test_invalid_provider_name_raises(tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text('[agents]\ndefault = { provider = "notareal", model = "x" }\n')
    with pytest.raises(ValueError, match="Unknown provider"):
        load_config(global_config=cfg_file)


def test_query_config_defaults():
    """Config must expose query.gap_score_threshold with default 2.0."""
    cfg = load_config()
    assert hasattr(cfg, "query")
    assert cfg.query.gap_score_threshold == 2.0


def test_query_config_can_be_set_from_toml():
    import tempfile, os
    from pathlib import Path
    toml = b'[agents.default]\nprovider = "anthropic"\nmodel = "claude-haiku-4-5-20251001"\n[query]\ngap_score_threshold = 1.5\n'
    with tempfile.NamedTemporaryFile(suffix=".toml", delete=False) as f:
        f.write(toml)
        path = Path(f.name)
    try:
        cfg = load_config(project_config=path)
        assert cfg.query.gap_score_threshold == 1.5
    finally:
        os.unlink(path)


def test_search_config_defaults_to_vector_false(tmp_path):
    cfg = load_config()
    assert cfg.search.vector is False
    assert cfg.search.vector_top_candidates == 20

def test_search_config_vector_true_parsed(tmp_path):
    toml = tmp_path / "config.toml"
    toml.write_text(
        '[agents]\ndefault = {provider = "gemini", model = "gemini-2.0-flash"}\n'
        '[search]\nvector = true\nvector_top_candidates = 30\n',
        encoding="utf-8",
    )
    cfg = load_config(project_config=toml)
    assert cfg.search.vector is True
    assert cfg.search.vector_top_candidates == 30


def test_llm_timeout_seconds_default_is_zero(tmp_path):
    """llm_timeout_seconds defaults to 0 (no limit) when not set."""
    toml = tmp_path / "config.toml"
    toml.write_text('[agents]\ndefault = {provider = "gemini", model = "gemini-2.5-flash-lite"}\n')
    cfg = load_config(project_config=toml)
    assert cfg.agents.llm_timeout_seconds == 0


def test_llm_timeout_seconds_is_parsed(tmp_path):
    """llm_timeout_seconds is read from [agents] and exposed on AgentsConfig."""
    toml = tmp_path / "config.toml"
    toml.write_text(
        '[agents]\ndefault = {provider = "gemini", model = "gemini-2.5-flash-lite"}\n'
        'llm_timeout_seconds = 90\n'
    )
    cfg = load_config(project_config=toml)
    assert cfg.agents.llm_timeout_seconds == 90


def test_deepseek_is_a_valid_provider(tmp_path):
    """deepseek must be accepted as a valid provider name without raising."""
    toml = tmp_path / "config.toml"
    toml.write_text('[agents]\ndefault = {provider = "deepseek", model = "deepseek-v4-flash"}\n')
    cfg = load_config(project_config=toml)
    assert cfg.agents.default.provider == "deepseek"
    assert cfg.agents.default.model == "deepseek-v4-flash"


def test_qwen_is_a_valid_provider(tmp_path):
    """qwen must be accepted as a valid provider name without raising."""
    toml = tmp_path / "config.toml"
    toml.write_text('[agents]\ndefault = {provider = "qwen", model = "qwen-plus"}\n')
    cfg = load_config(project_config=toml)
    assert cfg.agents.default.provider == "qwen"
    assert cfg.agents.default.model == "qwen-plus"


def test_staging_policy_defaults_to_off(tmp_path):
    toml_file = tmp_path / "config.toml"
    toml_file.write_text('[server]\nport = 7070\n')
    cfg = load_config(project_config=toml_file)
    assert cfg.ingest.staging_policy == "off"
    assert cfg.ingest.staging_confidence_min == "high"


def test_staging_policy_reads_from_toml(tmp_path):
    toml_file = tmp_path / "config.toml"
    toml_file.write_text('[ingest]\nstaging_policy = "all"\nstaging_confidence_min = "medium"\n')
    cfg = load_config(project_config=toml_file)
    assert cfg.ingest.staging_policy == "all"
    assert cfg.ingest.staging_confidence_min == "medium"


def test_context_token_budget_defaults_to_10000(tmp_path):
    toml_file = tmp_path / "config.toml"
    toml_file.write_text('[server]\nport = 7070\n')
    cfg = load_config(project_config=toml_file)
    assert cfg.query.context_token_budget == 10000


def test_context_token_budget_reads_from_toml(tmp_path):
    toml_file = tmp_path / "config.toml"
    toml_file.write_text('[query]\ncontext_token_budget = 8000\n')
    cfg = load_config(project_config=toml_file)
    assert cfg.query.context_token_budget == 8000


def test_adversarial_agent_config_parses(tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[agents]\ndefault = { provider = "anthropic", model = "claude-opus-4-6" }\n'
        'adversarial = { provider = "gemini", model = "gemini-2.5-flash" }\n'
    )
    cfg = load_config(project_config=cfg_file)
    adv = cfg.agents.resolve("adversarial")
    assert adv.provider == "gemini"
    assert adv.model == "gemini-2.5-flash"


def test_adversarial_agent_config_fallback_to_default(tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text('[agents]\ndefault = { provider = "anthropic", model = "claude-opus-4-6" }\n')
    cfg = load_config(project_config=cfg_file)
    adv = cfg.agents.resolve("adversarial")
    assert adv.provider == "anthropic"
    assert adv.model == "claude-opus-4-6"


def test_workflow_agent_config_parses_and_resolves(tmp_path, monkeypatch):
    """Regression: [agents].workflow was silently ignored, so maintenance
    workflows always ran on the default provider."""
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[agents]\n'
        'default  = { provider = "minimax", model = "MiniMax-M3", thinking = "disabled" }\n'
        'workflow = { provider = "deepseek", model = "deepseek-flash", thinking = "disabled" }\n'
    )
    cfg = load_config(project_config=cfg_file)
    assert cfg.agents.workflow is not None
    wf = cfg.agents.resolve("workflow")
    assert (wf.provider, wf.model, wf.thinking) == ("deepseek", "deepseek-flash", "disabled")
    # Every other role keeps using the default provider.
    for role in ("ingest", "query", "lint", "adversarial", "skill"):
        r = cfg.agents.resolve(role)
        assert (r.provider, r.model) == ("minimax", "MiniMax-M3"), role


def test_workflow_provider_is_built_for_the_workflow_role(tmp_path, monkeypatch):
    from synthadoc.providers import make_provider
    monkeypatch.setenv("DEEPSEEK_API_KEY", "k")
    monkeypatch.setenv("MINIMAX_API_KEY", "k")
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[agents]\n'
        'default  = { provider = "minimax", model = "MiniMax-M3" }\n'
        'workflow = { provider = "deepseek", model = "deepseek-flash" }\n'
    )
    cfg = load_config(project_config=cfg_file)
    wf, default = make_provider("workflow", cfg), make_provider("default", cfg)
    assert (wf._config.provider, wf._config.model) == ("deepseek", "deepseek-flash")
    assert (default._config.provider, default._config.model) == ("minimax", "MiniMax-M3")


def test_workflow_agent_config_inherits_unset_keys(tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[agents]\ndefault = { provider = "anthropic", model = "claude-opus-4-6" }\n'
        'workflow = { model = "claude-haiku-5-5" }\n'
    )
    wf = load_config(project_config=cfg_file).agents.resolve("workflow")
    assert (wf.provider, wf.model) == ("anthropic", "claude-haiku-5-5")


def test_describe_provider_reads_the_provider_object():
    from types import SimpleNamespace
    from synthadoc.config import AgentConfig
    from synthadoc.providers import describe_provider
    p = SimpleNamespace(_config=AgentConfig(provider="deepseek", model="deepseek-flash"))
    assert describe_provider(p) == "deepseek/deepseek-flash"


def test_describe_provider_for_cli_provider_without_config():
    from types import SimpleNamespace
    from synthadoc.providers import describe_provider
    assert describe_provider(SimpleNamespace(_tool_binary="claude", _model="opus")) == "claude/opus"
    assert describe_provider(SimpleNamespace(_tool_binary="claude", _model=None)) == "claude/default"


def test_chat_config_defaults():
    cfg = ChatConfig()
    assert cfg.conversation_history_turns == 5
    assert cfg.session_retention_days == 30


def test_chat_config_from_toml(tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[agents.default]\nprovider="gemini"\nmodel="gemini-2.5-flash"\n'
        '[chat]\nconversation_history_turns = 10\nsession_retention_days = 7\n'
    )
    cfg = load_config(project_config=cfg_file)
    assert cfg.chat.conversation_history_turns == 10
    assert cfg.chat.session_retention_days == 7


def test_chat_config_zero_disables_history(tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[agents.default]\nprovider="gemini"\nmodel="gemini-2.5-flash"\n'
        '[chat]\nconversation_history_turns = 0\n'
    )
    cfg = load_config(project_config=cfg_file)
    assert cfg.chat.conversation_history_turns == 0


def test_chat_config_defaults_via_load_config(tmp_path):
    """Round-trip test: defaults are exposed via load_config when not set in TOML."""
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text('[agents.default]\nprovider="gemini"\nmodel="gemini-2.5-flash"\n')
    cfg = load_config(project_config=cfg_file)
    assert cfg.chat.conversation_history_turns == 5
    assert cfg.chat.session_retention_days == 30


def test_invalid_staging_policy_raises(tmp_path):
    toml_file = tmp_path / "config.toml"
    toml_file.write_text('[ingest]\nstaging_policy = "bogus"\n')
    with pytest.raises(ValueError, match="Unknown staging_policy"):
        load_config(project_config=toml_file)


def test_invalid_staging_confidence_min_raises(tmp_path):
    toml_file = tmp_path / "config.toml"
    toml_file.write_text('[ingest]\nstaging_confidence_min = "extreme"\n')
    with pytest.raises(ValueError, match="Unknown staging_confidence_min"):
        load_config(project_config=toml_file)


def test_ingest_config_max_source_chars_default():
    from synthadoc.config import IngestConfig
    cfg = IngestConfig()
    assert cfg.max_source_chars == 32000


def test_ingest_config_max_source_chars_custom():
    from synthadoc.config import load_config
    import tempfile, pathlib, textwrap
    with tempfile.NamedTemporaryFile(suffix=".toml", delete=False, mode="w") as f:
        f.write(textwrap.dedent("""
            [agents.default]
            provider = "openai"
            model = "gpt-4o"
            [ingest]
            max_source_chars = 64000
        """))
        name = f.name
    cfg = load_config(project_config=pathlib.Path(name))
    assert cfg.ingest.max_source_chars == 64000


def test_lint_adversarial_gate_threshold_parsed(tmp_path):
    """adversarial_gate_threshold is parsed as int when present in [lint]."""
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[agents]\ndefault = { provider = "anthropic", model = "claude-opus-4-6" }\n'
        '[lint]\nadversarial_max_per_page = 5\nadversarial_gate_threshold = 5\n'
    )
    cfg = load_config(project_config=cfg_file)
    assert cfg.lint.adversarial_gate_threshold == 5


def test_lint_adversarial_gate_threshold_defaults_to_none(tmp_path):
    """adversarial_gate_threshold is None (gate disabled) when key is absent from config."""
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[agents]\ndefault = { provider = "anthropic", model = "claude-opus-4-6" }\n'
    )
    cfg = load_config(project_config=cfg_file)
    assert cfg.lint.adversarial_gate_threshold is None


def test_lint_validation_raises_when_max_below_threshold(tmp_path):
    """[ERR-CFG-010] load_config raises ValueError when max_per_page < gate_threshold."""
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[agents]\ndefault = { provider = "anthropic", model = "claude-opus-4-6" }\n'
        '[lint]\nadversarial_max_per_page = 2\nadversarial_gate_threshold = 3\n'
    )
    with pytest.raises(ValueError, match="ERR-CFG-010"):
        load_config(project_config=cfg_file)


def test_lint_validation_passes_when_max_equals_threshold(tmp_path):
    """load_config succeeds when max_per_page == gate_threshold (boundary case)."""
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[agents]\ndefault = { provider = "anthropic", model = "claude-opus-4-6" }\n'
        '[lint]\nadversarial_max_per_page = 3\nadversarial_gate_threshold = 3\n'
    )
    cfg = load_config(project_config=cfg_file)
    assert cfg.lint.adversarial_max_per_page == 3
    assert cfg.lint.adversarial_gate_threshold == 3


def test_lint_validation_passes_when_threshold_disabled(tmp_path):
    """load_config succeeds when gate_threshold is absent (gate disabled), even with low max."""
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[agents]\ndefault = { provider = "anthropic", model = "claude-opus-4-6" }\n'
        '[lint]\nadversarial_max_per_page = 1\n'
    )
    cfg = load_config(project_config=cfg_file)
    assert cfg.lint.adversarial_gate_threshold is None


def test_lint_validation_passes_when_threshold_zero(tmp_path):
    """load_config succeeds when gate_threshold = 0 (semantically disabled); max can be anything."""
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[agents]\ndefault = { provider = "anthropic", model = "claude-opus-4-6" }\n'
        '[lint]\nadversarial_max_per_page = 1\nadversarial_gate_threshold = 0\n'
    )
    cfg = load_config(project_config=cfg_file)
    assert cfg.lint.adversarial_gate_threshold == 0


def test_security_config_absent_key():
    """Absent [security] section → sensitive_scan_enabled is None (notice mode)."""
    from synthadoc.config import load_config, Config
    cfg = load_config()  # no config files → defaults
    assert cfg.security.sensitive_scan_enabled is None


def test_security_config_explicit_false(tmp_path):
    """sensitive_scan_enabled = false → False, no notice."""
    from synthadoc.config import load_config
    p = tmp_path / "config.toml"
    p.write_text(
        '[agents.default]\nprovider = "gemini"\nmodel = "gemini-2.5-flash-lite"\n'
        '[security]\nsensitive_scan_enabled = false\n',
        encoding="utf-8",
    )
    cfg = load_config(project_config=p)
    assert cfg.security.sensitive_scan_enabled is False


def test_security_config_enabled(tmp_path):
    """sensitive_scan_enabled = true, interval, custom_patterns round-trip."""
    from synthadoc.config import load_config
    p = tmp_path / "config.toml"
    p.write_text(
        '[agents.default]\nprovider = "gemini"\nmodel = "gemini-2.5-flash-lite"\n'
        '[security]\nsensitive_scan_enabled = true\nscan_interval_days = 14\n'
        '[[security.custom_patterns]]\nname = "internal_token"\n'
        'pattern = "INTERNAL-[A-Z0-9]{16}"\nflags = ""\n',
        encoding="utf-8",
    )
    cfg = load_config(project_config=p)
    assert cfg.security.sensitive_scan_enabled is True
    assert cfg.security.scan_interval_days == 14
    assert cfg.security.custom_patterns[0]["name"] == "internal_token"


def test_init_wiki_config_has_security_enabled(tmp_path):
    """Fresh init_wiki produces a config.toml with sensitive_scan_enabled = true."""
    import tomllib
    from synthadoc.cli._init import init_wiki
    root = tmp_path / "wiki"
    root.mkdir()
    init_wiki(root, domain="Test", port=7070)
    cfg_path = root / ".synthadoc" / "config.toml"
    assert cfg_path.exists()
    data = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    assert data.get("security", {}).get("sensitive_scan_enabled") is True


def test_load_config_raises_config_error_on_duplicate_key(tmp_path):
    """[ERR-CFG-003] Duplicate 'default' key raises ConfigError, not a raw traceback."""
    from synthadoc.errors import ConfigError, CFG_DUPLICATE_KEY
    cfg_file = tmp_path / "config.toml"
    # Two active 'default =' lines under [agents] — TOML rejects duplicate keys
    cfg_file.write_text(
        '[agents]\ndefault = { provider = "gemini", model = "gemini-2.5-flash-lite" }\n'
        'default = { provider = "opencode" }\n',
        encoding="utf-8",
    )
    with pytest.raises(ConfigError) as exc_info:
        load_config(project_config=cfg_file)
    assert exc_info.value.code == CFG_DUPLICATE_KEY
    assert "Only one 'default' line" in exc_info.value.hint


def test_duplicate_key_outside_agents_names_the_key_section_and_line(tmp_path):
    """Pasting the guide's tls lines into [server] duplicates keys a new wiki already has; the
    message must name that key, not blame [agents]."""
    from synthadoc.errors import ConfigError, CFG_DUPLICATE_KEY
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[server]\ntls_cert = "/certs/cert.pem"\ntls_key = "/certs/key.pem"\n'
        'port = 7070\ntls_cert = ""\ntls_key = ""\n',
        encoding="utf-8",
    )
    with pytest.raises(ConfigError) as exc_info:
        load_config(project_config=cfg_file)
    assert exc_info.value.code == CFG_DUPLICATE_KEY
    hint = exc_info.value.hint
    assert "'tls_cert'" in hint and "[server]" in hint and "line 5" in hint
    assert "[agents]" not in hint and "'default'" not in hint


def test_load_config_raises_config_error_on_invalid_toml(tmp_path):
    """[ERR-CFG-004] Malformed TOML raises ConfigError."""
    from synthadoc.errors import ConfigError, CFG_INVALID_TOML
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text("not valid toml = {{{", encoding="utf-8")
    with pytest.raises(ConfigError) as exc_info:
        load_config(project_config=cfg_file)
    assert exc_info.value.code == CFG_INVALID_TOML


def test_agent_effort_defaults_to_empty(tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text('[agents]\ndefault = { provider = "anthropic", model = "claude-sonnet-5-5" }\n')
    cfg = load_config(project_config=cfg_file)
    assert cfg.agents.default.effort == ""


@pytest.mark.parametrize("effort", ["low", "medium", "high", "xhigh", "max"])
def test_agent_effort_valid_values_parsed(tmp_path, effort):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        f'[agents]\ndefault = {{ provider = "anthropic", model = "claude-sonnet-5-5", effort = "{effort}" }}\n'
    )
    cfg = load_config(project_config=cfg_file)
    assert cfg.agents.default.effort == effort


def test_agent_effort_invalid_value_raises(tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[agents]\ndefault = { provider = "anthropic", model = "claude-sonnet-5-5", effort = "fast" }\n'
    )
    with pytest.raises(ValueError, match="Invalid effort value"):
        load_config(project_config=cfg_file)


def test_agent_effort_propagates_through_resolve(tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[agents]\ndefault = { provider = "anthropic", model = "claude-sonnet-5-5", effort = "low" }\n'
        'query = { model = "claude-haiku-5-5" }\n'
    )
    cfg = load_config(project_config=cfg_file)
    resolved = cfg.agents.resolve("query")
    assert resolved.effort == "low"


# ---------------------------------------------------------------------------
# allow_external_paths — server-side security setting (issue #565)
# ---------------------------------------------------------------------------

def test_server_allow_external_paths_default_false(tmp_path):
    """allow_external_paths must default to False when absent from config."""
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text('[agents]\ndefault = { provider = "anthropic", model = "claude-opus-4-6" }\n')
    cfg = load_config(project_config=cfg_file)
    assert cfg.server.allow_external_paths is False


def test_server_allow_external_paths_toml_true(tmp_path):
    """allow_external_paths = true in [server] section must be parsed as True."""
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[agents]\ndefault = { provider = "anthropic", model = "claude-opus-4-6" }\n'
        '[server]\nallow_external_paths = true\n'
    )
    cfg = load_config(project_config=cfg_file)
    assert cfg.server.allow_external_paths is True


def test_server_allow_external_paths_env_var_enables_over_toml(tmp_path, monkeypatch):
    """SYNTHADOC_ALLOW_EXTERNAL_PATHS=1 must override allow_external_paths = false in config.toml."""
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[agents]\ndefault = { provider = "anthropic", model = "claude-opus-4-6" }\n'
        '[server]\nallow_external_paths = false\n'
    )
    monkeypatch.setenv("SYNTHADOC_ALLOW_EXTERNAL_PATHS", "1")
    cfg = load_config(project_config=cfg_file)
    assert cfg.server.allow_external_paths is True


def test_server_allow_external_paths_env_var_disables_over_toml(tmp_path, monkeypatch):
    """SYNTHADOC_ALLOW_EXTERNAL_PATHS=0 must override allow_external_paths = true in config.toml.

    The env var is authoritative in BOTH directions so an operator can use it as a
    safety override even when the TOML has the flag enabled.
    """
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[agents]\ndefault = { provider = "anthropic", model = "claude-opus-4-6" }\n'
        '[server]\nallow_external_paths = true\n'
    )
    monkeypatch.setenv("SYNTHADOC_ALLOW_EXTERNAL_PATHS", "0")
    cfg = load_config(project_config=cfg_file)
    assert cfg.server.allow_external_paths is False


def test_server_allow_external_paths_toml_string_false_is_false(tmp_path):
    """A quoted TOML string "false" must be treated as False, not truthy.

    Protects against config.toml hand-edits that write allow_external_paths = "false"
    with quotes, which would otherwise be a truthy Python string.
    """
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[agents]\ndefault = { provider = "anthropic", model = "claude-opus-4-6" }\n'
        '[server]\nallow_external_paths = "false"\n'
    )
    cfg = load_config(project_config=cfg_file)
    assert cfg.server.allow_external_paths is False


# ---------------------------------------------------------------------------
# URL fetch guard settings (v1.5.4): allow_private_urls, trust_proxy_env,
# max_download_bytes.  Same precedence rules as allow_external_paths.
# ---------------------------------------------------------------------------

_AGENTS = '[agents]\ndefault = { provider = "anthropic", model = "claude-opus-4-6" }\n'

_URL_FLAGS = [
    ("allow_private_urls", "SYNTHADOC_ALLOW_PRIVATE_URLS"),
    ("trust_proxy_env", "SYNTHADOC_TRUST_PROXY_ENV"),
]


def _load(tmp_path, body: str = ""):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(_AGENTS + body)
    return load_config(project_config=cfg_file)


@pytest.mark.parametrize("key, env", _URL_FLAGS)
def test_url_guard_flags_default_false(tmp_path, monkeypatch, key, env):
    monkeypatch.delenv(env, raising=False)
    assert getattr(_load(tmp_path).server, key) is False


@pytest.mark.parametrize("key, env", _URL_FLAGS)
def test_url_guard_flags_toml_true(tmp_path, monkeypatch, key, env):
    monkeypatch.delenv(env, raising=False)
    assert getattr(_load(tmp_path, f"[server]\n{key} = true\n").server, key) is True


@pytest.mark.parametrize("key, env", _URL_FLAGS)
def test_url_guard_flags_env_enables_over_toml(tmp_path, monkeypatch, key, env):
    monkeypatch.setenv(env, "1")
    assert getattr(_load(tmp_path, f"[server]\n{key} = false\n").server, key) is True


@pytest.mark.parametrize("key, env", _URL_FLAGS)
def test_url_guard_flags_env_disables_over_toml(tmp_path, monkeypatch, key, env):
    """The env var is authoritative in both directions (operator safety override)."""
    monkeypatch.setenv(env, "0")
    assert getattr(_load(tmp_path, f"[server]\n{key} = true\n").server, key) is False


@pytest.mark.parametrize("key, env", _URL_FLAGS)
def test_url_guard_flags_quoted_false_is_false(tmp_path, monkeypatch, key, env):
    monkeypatch.delenv(env, raising=False)
    assert getattr(_load(tmp_path, f'[server]\n{key} = "false"\n').server, key) is False


def test_max_download_bytes_default_and_override(tmp_path):
    assert _load(tmp_path).ingest.max_download_bytes == 25 * 1024 * 1024
    assert _load(tmp_path, "[ingest]\nmax_download_bytes = 1048576\n").ingest.max_download_bytes == 1048576


@pytest.mark.parametrize("value", ['"wiki.example.com"', "[1]", '["https://wiki.example.com"]',
                                   '["wiki.example.com:443"]', '[""]'])
def test_allowed_hosts_must_be_a_list_of_plain_names(tmp_path, value):
    f = tmp_path / "config.toml"
    f.write_text('[agents]\ndefault = { provider = "gemini", model = "m" }\n'
                 f"[server]\nallowed_hosts = {value}\n")
    with pytest.raises(ValueError, match="allowed_hosts"):
        load_config(project_config=f)


def _server_cfg(tmp_path, body: str):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[agents]\ndefault = { provider = "anthropic", model = "claude-opus-4-6" }\n' + body)
    return load_config(project_config=cfg_file)


def test_admin_settings_default_to_loopback_and_port_plus_10000(tmp_path):
    server = _server_cfg(tmp_path, "").server
    assert server.admin_host == "127.0.0.1"
    assert server.admin_port == 0 and server.effective_admin_port == 7070 + 10000
    assert server.allow_plain_http is False


def test_admin_port_can_be_set_and_must_differ_from_the_port_and_be_valid(tmp_path):
    assert _server_cfg(tmp_path, "[server]\nport = 7071\nadmin_port = 18000\n").server.effective_admin_port == 18000
    for bad in ("7070", "70000", "80", '"x"'):
        with pytest.raises(Exception, match="admin_port"):
            _server_cfg(tmp_path, f"[server]\nadmin_port = {bad}\n")


def test_a_port_that_makes_the_default_admin_port_overflow_is_a_clear_error(tmp_path):
    with pytest.raises(Exception, match="admin_port"):
        _server_cfg(tmp_path, "[auth]\nenforce = true\n[server]\nport = 60000\n")
    # no admin listener without enforcement, so an old config with a high port still loads
    assert _server_cfg(tmp_path, "[server]\nport = 60000\n").server.port == 60000
    assert _server_cfg(tmp_path, "[auth]\nenforce = true\n[server]\nport = 60000\nadmin_port = 61000\n").server.effective_admin_port == 61000


def test_allow_plain_http_from_file_and_env(tmp_path, monkeypatch):
    monkeypatch.delenv("SYNTHADOC_ALLOW_PLAIN_HTTP", raising=False)
    assert _server_cfg(tmp_path, "[server]\nallow_plain_http = true\n").server.allow_plain_http is True
    monkeypatch.setenv("SYNTHADOC_ALLOW_PLAIN_HTTP", "1")
    assert _server_cfg(tmp_path, "").server.allow_plain_http is True
    monkeypatch.setenv("SYNTHADOC_ALLOW_PLAIN_HTTP", "0")
    assert _server_cfg(tmp_path, "[server]\nallow_plain_http = true\n").server.allow_plain_http is False
