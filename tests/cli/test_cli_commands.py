# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
import pytest
from typer.testing import CliRunner
from unittest.mock import AsyncMock, patch, MagicMock
from synthadoc.cli.main import app

runner = CliRunner()


def test_ingest_batch_dir(tmp_path):
    """--batch scans directory for supported files and enqueues each."""
    (tmp_path / "a.md").write_text("# A", encoding="utf-8")
    (tmp_path / "b.pdf").write_bytes(b"%PDF-1.4 dummy")
    (tmp_path / "skip.xyz").write_text("ignored")
    # ingest.py is a thin HTTP client — patch the post() helper it imports
    with patch("synthadoc.cli.ingest.post", return_value={"job_id": "job-1"}) as mock_post:
        result = runner.invoke(app, ["ingest", "--batch", str(tmp_path), "-w", "."])
    assert result.exit_code == 0
    assert mock_post.call_count == 2    # a.md + b.pdf, not skip.xyz


def test_ingest_manifest_file(tmp_path):
    """--file reads a manifest and enqueues each listed path."""
    doc = tmp_path / "doc.md"
    doc.write_text("# Doc", encoding="utf-8")
    manifest = tmp_path / "sources.txt"
    manifest.write_text(str(doc) + "\n", encoding="utf-8")
    with patch("synthadoc.cli.ingest.post", return_value={"job_id": "job-1"}) as mock_post:
        result = runner.invoke(app, ["ingest", "--file", str(manifest), "-w", "."])
    assert result.exit_code == 0
    assert mock_post.call_count == 1


def test_ingest_manifest_urls_not_mangled(tmp_path):
    """URLs in a manifest file must be passed through unchanged — not resolved as paths."""
    manifest = tmp_path / "sources.txt"
    manifest.write_text("https://en.wikipedia.org/wiki/Alan_Turing\n", encoding="utf-8")
    with patch("synthadoc.cli.ingest.post", return_value={"job_id": "job-1"}) as mock_post:
        result = runner.invoke(app, ["ingest", "--file", str(manifest), "-w", "."])
    assert result.exit_code == 0
    payload = mock_post.call_args[0][2]
    assert payload["source"] == "https://en.wikipedia.org/wiki/Alan_Turing"


def test_ingest_single_source_with_max_source_chars(tmp_path):
    """--max-source-chars is forwarded in the POST body (line 106)."""
    doc = tmp_path / "doc.md"
    doc.write_text("# Doc", encoding="utf-8")
    with patch("synthadoc.cli.ingest.post", return_value={"job_id": "job-42"}) as mock_post:
        result = runner.invoke(app, [
            "ingest", str(doc), "--max-source-chars", "50000", "-w", "."
        ])
    assert result.exit_code == 0, result.output
    body = mock_post.call_args[0][2]
    assert body["max_source_chars"] == 50000


def test_ingest_manifest_skips_blanks_and_comments(tmp_path):
    """Blank lines and # comment lines in a manifest are silently skipped."""
    doc = tmp_path / "doc.md"
    doc.write_text("# Doc", encoding="utf-8")
    manifest = tmp_path / "sources.txt"
    manifest.write_text(
        f"# this is a comment\n\n{doc}\n\n# another comment\n",
        encoding="utf-8",
    )
    with patch("synthadoc.cli.ingest.post", return_value={"job_id": "job-1"}) as mock_post:
        result = runner.invoke(app, ["ingest", "--file", str(manifest), "-w", "."])
    assert result.exit_code == 0
    assert mock_post.call_count == 1   # only doc.md, not blanks or comments


def test_ingest_force_bypasses_dedup(tmp_path):
    """--force sets force=True in the HTTP payload sent to the server."""
    source = tmp_path / "doc.md"
    source.write_text("# Doc", encoding="utf-8")
    with patch("synthadoc.cli.ingest.post", return_value={"job_id": "job-1"}) as mock_post:
        result = runner.invoke(app, ["ingest", str(source), "--force", "-w", "."])
    assert result.exit_code == 0
    # post(wiki, path, payload) — payload is the third positional arg
    payload = mock_post.call_args[0][2]
    assert payload.get("force") is True


def test_jobs_list_filtered_by_dead_status(tmp_path):
    """jobs list --status dead returns only dead jobs."""
    # jobs_list is an HTTP client — patch the get() helper imported at module level
    with patch("synthadoc.cli.jobs.get", return_value=[
        {"id": "a1", "status": "dead", "operation": "ingest", "created_at": None}
    ]):
        result = runner.invoke(app, ["jobs", "list", "--status", "dead", "-w", "."])
    assert result.exit_code == 0
    assert "a1" in result.output


def test_jobs_retry_dead_reenqueues(tmp_path):
    """jobs retry <id> resets the job to pending via Orchestrator.queue.retry()."""
    # jobs_retry uses an inline import from synthadoc.core.orchestrator
    with patch("synthadoc.core.orchestrator.Orchestrator") as MockOrch:
        mock_orch = AsyncMock()
        mock_orch.queue.retry = AsyncMock()
        MockOrch.return_value = mock_orch
        result = runner.invoke(app, ["jobs", "retry", "a1", "--wiki", str(tmp_path)])
    assert result.exit_code == 0
    mock_orch.queue.retry.assert_called_once_with("a1")


def test_jobs_purge_older_than(tmp_path):
    """jobs purge --older-than 30 removes stale jobs."""
    with patch("synthadoc.core.orchestrator.Orchestrator") as MockOrch:
        mock_orch = AsyncMock()
        mock_orch.queue.purge = AsyncMock(return_value=5)
        MockOrch.return_value = mock_orch
        result = runner.invoke(app, ["jobs", "purge", "--older-than", "30",
                                     "--wiki", str(tmp_path)])
    assert result.exit_code == 0
    mock_orch.queue.purge.assert_called_once_with(older_than_days=30)


import asyncio as _asyncio


def test_cache_clear_removes_entries(tmp_path):
    """cache clear deletes all LLM response cache entries and reports count."""
    import asyncio
    from synthadoc.core.cache import CacheManager

    # Populate the cache with 3 entries
    sd = tmp_path / ".synthadoc"
    sd.mkdir()

    async def _seed():
        cm = CacheManager(sd / "cache.db")
        await cm.init()
        try:
            await cm.set("k1", {"v": 1})
            await cm.set("k2", {"v": 2})
            await cm.set("k3", {"v": 3})
        finally:
            await cm.close()

    asyncio.run(_seed())

    result = runner.invoke(app, ["cache", "clear", "--wiki", str(tmp_path)])
    assert result.exit_code == 0
    assert "3" in result.output
    assert "removed" in result.output.lower()


def test_cache_clear_no_db_reports_nothing(tmp_path):
    """cache clear on a wiki with no cache.db exits cleanly with an informational message."""
    result = runner.invoke(app, ["cache", "clear", "--wiki", str(tmp_path)])
    assert result.exit_code == 0
    assert "nothing" in result.output.lower() or "no cache" in result.output.lower()


def test_cache_clear_unknown_action_exits_nonzero(tmp_path):
    result = runner.invoke(app, ["cache", "bogus"])
    assert result.exit_code != 0


# ---------------------------------------------------------------------------
# fmt_ts — shared UTC→local timestamp formatter in synthadoc.utils
# ---------------------------------------------------------------------------

def test_fmt_ts_none_returns_dash():
    from synthadoc.utils import fmt_ts
    assert fmt_ts(None) == "—"


def test_fmt_ts_empty_string_returns_dash():
    from synthadoc.utils import fmt_ts
    assert fmt_ts("") == "—"


def test_fmt_ts_valid_utc_timestamp():
    from synthadoc.utils import fmt_ts
    result = fmt_ts("2026-04-19 10:30:00")
    assert "2026" in result
    assert ":" in result


def test_fmt_ts_invalid_string_returns_original():
    from synthadoc.utils import fmt_ts
    assert fmt_ts("not-a-date") == "not-a-date"


# ---------------------------------------------------------------------------
# jobs status command (HTTP client path)
# ---------------------------------------------------------------------------

def test_jobs_status_shows_all_fields():
    with patch("synthadoc.cli.jobs.get", return_value={
        "id": "job-123",
        "status": "completed",
        "operation": "ingest",
        "created_at": "2026-04-19 10:00:00",
        "error": None,
        "result": {"pages_created": ["alan-turing"], "tokens_used": 500},
    }):
        result = runner.invoke(app, ["jobs", "status", "job-123", "-w", "."])
    assert result.exit_code == 0
    assert "job-123" in result.output
    assert "alan-turing" in result.output
    assert "500" in result.output


def test_jobs_status_shows_error_field():
    with patch("synthadoc.cli.jobs.get", return_value={
        "id": "job-999",
        "status": "dead",
        "operation": "ingest",
        "created_at": None,
        "error": "Something went wrong",
        "result": {},
    }):
        result = runner.invoke(app, ["jobs", "status", "job-999", "-w", "."])
    assert result.exit_code == 0
    assert "Something went wrong" in result.output


def test_install_writes_static_index_and_shows_scaffold_tip(tmp_path):
    """install writes static index.md and shows the scaffold next-step tip."""
    import synthadoc.cli.install as install_mod
    import synthadoc.cli.plugin as plugin_mod

    with patch("synthadoc.cli.install._assign_wiki_port", return_value=7070), \
         patch.object(install_mod, "_REGISTRY", tmp_path / "wikis.json"), \
         patch.object(plugin_mod, "_install_dataview", return_value="skipped"):
        result = runner.invoke(app, [
            "install", "test-wiki2",
            "--target", str(tmp_path),
            "--domain", "Physics",
        ])

    assert result.exit_code == 0, result.output
    assert (tmp_path / "test-wiki2" / "wiki" / "index.md").exists()
    assert "scaffold" in result.output.lower()


def test_install_reports_plugin_ready(tmp_path):
    """install prints 'Obsidian plugin ready' when Dataview installs successfully."""
    import synthadoc.cli.install as install_mod
    import synthadoc.cli.plugin as plugin_mod

    with patch("synthadoc.cli.install._assign_wiki_port", return_value=7070), \
         patch.object(install_mod, "_REGISTRY", tmp_path / "wikis.json"), \
         patch.object(plugin_mod, "_install_dataview", return_value="installed"):
        result = runner.invoke(app, [
            "install", "test-wiki3",
            "--target", str(tmp_path),
            "--domain", "Chemistry",
        ])

    assert result.exit_code == 0, result.output
    assert "obsidian plugin ready" in result.output.lower()


def test_install_shows_dataview_warning_on_network_failure(tmp_path):
    """install exits 0 with a warning (not an error) when Dataview download fails."""
    import synthadoc.cli.install as install_mod
    import synthadoc.cli.plugin as plugin_mod

    with patch("synthadoc.cli.install._assign_wiki_port", return_value=7070), \
         patch.object(install_mod, "_REGISTRY", tmp_path / "wikis.json"), \
         patch.object(plugin_mod, "_install_dataview", return_value="failed"):
        result = runner.invoke(app, [
            "install", "test-wiki4",
            "--target", str(tmp_path),
            "--domain", "Biology",
        ])

    assert result.exit_code == 0, result.output          # warning, not fatal
    assert "dataview" in result.output.lower()
    assert "synthadoc plugin install" in result.output.lower()


def test_status_shows_none_message_when_lifecycle_counts_empty():
    """status must print '(none...)' when lifecycle/status returns empty counts."""
    status_resp = {"wiki": "test", "pages": 0, "jobs_pending": 0, "jobs_total": 0}
    with patch("synthadoc.cli.status.get", side_effect=[status_resp, {}]), \
         patch("synthadoc.cli._wiki.resolve_wiki", return_value="test"):
        result = runner.invoke(app, ["status", "-w", "test"])
    assert "(none" in result.output


def test_transition_cmd_prints_cascade_summary():
    """lifecycle archive prints cascade summary when cascade_links_removed_from is present."""
    from synthadoc.cli.lifecycle import _transition_cmd

    mock_response = {
        "slug": "test-page",
        "from_state": "active",
        "to_state": "archived",
        "timestamp": "2026-07-04T10:00:00Z",
        "cascade_links_removed_from": ["page-b", "page-c"],
    }

    with patch("synthadoc.cli.lifecycle.post", return_value=mock_response):
        result = runner.invoke(app, ["lifecycle", "archive", "test-page",
                                      "--wiki", ".", "--reason", "testing"])

    assert result.exit_code == 0
    assert "Cascade" in result.output
    assert "page-b" in result.output
    assert "page-c" in result.output


def test_status_shows_held_pages_apart_from_contradicted():
    status_resp = {"wiki": "test", "pages": 3, "jobs_pending": 0, "jobs_total": 0}
    counts = {"active": 1, "contradicted": 1, "held": 1}
    with patch("synthadoc.cli.status.get", side_effect=[status_resp, counts]), \
         patch("synthadoc.cli._wiki.resolve_wiki", return_value="test"):
        result = runner.invoke(app, ["status", "-w", "test"])
    lines = {l.split()[0]: l for l in result.output.splitlines() if l.strip()}
    assert lines["contradicted"].split()[1] == "1"
    assert lines["held"].split()[1] == "1"


def test_ingest_prints_server_warnings_after_enqueued():
    reply = {"job_id": "j1", "warnings": ["W-secret"]}
    with patch("synthadoc.cli.ingest.post", return_value=reply):
        result = runner.invoke(app, ["ingest", "https://example.com/p?api_key=x", "-w", "."])
    assert result.exit_code == 0
    assert result.output.index("Enqueued") < result.output.index("Warning: W-secret")


def test_ingest_prints_no_warning_without_the_key():
    with patch("synthadoc.cli.ingest.post", return_value={"job_id": "j1"}):
        result = runner.invoke(app, ["ingest", "https://example.com/p", "-w", "."])
    assert "Warning" not in result.output
