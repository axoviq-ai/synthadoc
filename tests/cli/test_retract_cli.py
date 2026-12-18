# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from typer.testing import CliRunner

from synthadoc.cli.retract import retract_app

runner = CliRunner()


def _make_wiki(tmp_path: Path, pages: dict[str, str]) -> Path:
    """Create a minimal wiki directory with given {slug: content} pages.

    Returns ``wiki_root`` (the base directory).  Page .md files are placed in
    ``wiki_root/wiki/`` to match the real on-disk layout; ``_resolve_pages_dir``
    will resolve to that subdirectory at runtime.
    """
    wiki_root = tmp_path / "wiki"
    wiki_root.mkdir()
    (wiki_root / ".synthadoc").mkdir()
    pages_dir = wiki_root / "wiki"
    pages_dir.mkdir()
    for slug, content in pages.items():
        (pages_dir / f"{slug}.md").write_text(content, encoding="utf-8")
    return wiki_root


def test_scan_dry_run_no_matches(tmp_path):
    """scan with no sensitive data → summary shows 0 matches."""
    wiki_root = _make_wiki(tmp_path, {"my-page": "# My Page\n\nNo secrets here.\n"})
    with patch("synthadoc.cli.retract._resolve_wiki_root", return_value=wiki_root), \
         patch("synthadoc.cli.retract._load_wiki_config") as mock_cfg:
        from synthadoc.config import SecurityConfig
        mock_cfg.return_value = MagicMock(security=SecurityConfig(sensitive_scan_enabled=True))
        result = runner.invoke(retract_app, ["scan", "-w", "wiki"])
    assert result.exit_code == 0
    assert "no sensitive data detected" in result.output.lower()


def test_scan_dry_run_with_matches(tmp_path):
    """scan finds an API key → reports slug and line number, no value."""
    wiki_root = _make_wiki(tmp_path, {
        "secret-page": "# Secret\n\napi_key = sk-abcdefghijklmnopqrst\n"
    })
    with patch("synthadoc.cli.retract._resolve_wiki_root", return_value=wiki_root), \
         patch("synthadoc.cli.retract._load_wiki_config") as mock_cfg:
        from synthadoc.config import SecurityConfig
        mock_cfg.return_value = MagicMock(security=SecurityConfig(sensitive_scan_enabled=True))
        result = runner.invoke(retract_app, ["scan", "-w", "wiki"])
    assert result.exit_code == 0
    assert "secret-page" in result.output
    # Value must NOT appear in output
    assert "sk-abcdefghijklmnopqrst" not in result.output
    assert "api_key" in result.output


def test_scan_apply_redacts_file(tmp_path):
    """scan --apply --yes writes [REDACTED] back to the file."""
    import httpx
    from synthadoc.cli._credentials import Target
    wiki_root = _make_wiki(tmp_path, {
        "pg": "# Page\n\nemail: user@example.com\n"
    })
    fake_target = Target(url="http://127.0.0.1:9999")
    fake_cfg = MagicMock(server=MagicMock(client_timeout_seconds=30))
    with patch("synthadoc.cli.retract._resolve_wiki_root", return_value=wiki_root), \
         patch("synthadoc.cli.retract._load_wiki_config") as mock_cfg, \
         patch("synthadoc.cli.retract._get_audit_db") as mock_db, \
         patch("synthadoc.cli._http._call_target", return_value=(fake_target, fake_cfg)), \
         patch("httpx.post", side_effect=httpx.ConnectError("connection refused")):
        from synthadoc.config import SecurityConfig
        mock_cfg.return_value = MagicMock(security=SecurityConfig(sensitive_scan_enabled=True))
        mock_db.return_value = MagicMock(
            init=AsyncMock(),
            record_retract_event=AsyncMock(),
        )
        result = runner.invoke(retract_app, ["scan", "-w", "wiki", "--apply", "--yes"])
    assert result.exit_code == 0
    content = (wiki_root / "wiki" / "pg.md").read_text(encoding="utf-8")
    assert "user@example.com" not in content
    assert "[REDACTED]" in content


def test_scan_apply_no_matches_skips_write(tmp_path):
    """scan --apply on clean pages does not call record_retract_event."""
    wiki_root = _make_wiki(tmp_path, {"clean": "# Clean page\n\nNo secrets.\n"})
    with patch("synthadoc.cli.retract._resolve_wiki_root", return_value=wiki_root), \
         patch("synthadoc.cli.retract._load_wiki_config") as mock_cfg, \
         patch("synthadoc.cli.retract._get_audit_db") as mock_db:
        from synthadoc.config import SecurityConfig
        mock_cfg.return_value = MagicMock(security=SecurityConfig(sensitive_scan_enabled=True))
        mock_db_inst = MagicMock(init=AsyncMock(), record_retract_event=AsyncMock())
        mock_db.return_value = mock_db_inst
        result = runner.invoke(retract_app, ["scan", "-w", "wiki", "--apply", "--yes"])
    assert result.exit_code == 0
    mock_db_inst.record_retract_event.assert_not_called()


def test_scan_slug_filter(tmp_path):
    """--slug restricts scan to one page."""
    wiki_root = _make_wiki(tmp_path, {
        "pg-a": "api_key = sk-abcdefghijklmnopqrst",
        "pg-b": "password = hunter2superlongpass",
    })
    with patch("synthadoc.cli.retract._resolve_wiki_root", return_value=wiki_root), \
         patch("synthadoc.cli.retract._load_wiki_config") as mock_cfg:
        from synthadoc.config import SecurityConfig
        mock_cfg.return_value = MagicMock(security=SecurityConfig(sensitive_scan_enabled=True))
        result = runner.invoke(retract_app, ["scan", "-w", "wiki", "--slug", "pg-a"])
    assert result.exit_code == 0
    assert "pg-a" in result.output
    assert "pg-b" not in result.output


def test_status_json(tmp_path):
    """status --json returns parseable JSON with 'cycle' and 'events' keys."""
    wiki_root = _make_wiki(tmp_path, {})
    with patch("synthadoc.cli.retract._resolve_wiki_root", return_value=wiki_root), \
         patch("synthadoc.cli.retract._load_wiki_config") as mock_cfg, \
         patch("synthadoc.cli.retract._get_audit_db") as mock_db:
        from synthadoc.config import SecurityConfig
        mock_cfg.return_value = MagicMock(security=SecurityConfig(sensitive_scan_enabled=True))
        mock_db_inst = MagicMock()
        mock_db_inst.init = AsyncMock()
        mock_db_inst.get_last_retract_cycle = AsyncMock(return_value=None)
        mock_db_inst.list_retract_events = AsyncMock(return_value=[])
        mock_db.return_value = mock_db_inst
        result = runner.invoke(retract_app, ["status", "-w", "wiki", "--json"])
    assert result.exit_code == 0
    # Click 8.2+ mixes stderr into result.output; use result.stdout for pure JSON
    data = json.loads(result.stdout)
    assert isinstance(data, dict)
    assert "cycle" in data
    assert "events" in data


# ---------------------------------------------------------------------------
# Additional tests for branch coverage
# ---------------------------------------------------------------------------

def test_resolve_wiki_root_helper(tmp_path):
    """_resolve_wiki_root calls install.resolve_wiki_path and returns the result."""
    from synthadoc.cli.retract import _resolve_wiki_root
    with patch("synthadoc.cli.install.resolve_wiki_path", return_value=tmp_path) as mock_rwp:
        result = _resolve_wiki_root("my-wiki")
    mock_rwp.assert_called_once_with("my-wiki")
    assert result == tmp_path


def test_load_wiki_config_helper_no_config_file(tmp_path):
    """_load_wiki_config returns a Config even when config.toml is absent."""
    from synthadoc.cli.retract import _load_wiki_config
    wiki_root = tmp_path / "wiki"
    wiki_root.mkdir()
    (wiki_root / ".synthadoc").mkdir()
    cfg = _load_wiki_config(wiki_root)
    assert cfg is not None
    assert hasattr(cfg, "security")


def test_get_audit_db_helper(tmp_path):
    """_get_audit_db returns an AuditDB pointed at the right path."""
    from synthadoc.cli.retract import _get_audit_db
    from synthadoc.storage.log import AuditDB
    wiki_root = tmp_path / "wiki"
    wiki_root.mkdir()
    (wiki_root / ".synthadoc").mkdir()
    db = _get_audit_db(wiki_root)
    assert isinstance(db, AuditDB)


def test_scan_slug_nonexistent_warns(tmp_path):
    """--slug with a page that does not exist prints a warning."""
    wiki_root = _make_wiki(tmp_path, {})
    with patch("synthadoc.cli.retract._resolve_wiki_root", return_value=wiki_root), \
         patch("synthadoc.cli.retract._load_wiki_config") as mock_cfg:
        from synthadoc.config import SecurityConfig
        mock_cfg.return_value = MagicMock(security=SecurityConfig(sensitive_scan_enabled=True))
        result = runner.invoke(retract_app, ["scan", "-w", "wiki", "--slug", "nonexistent"])
    assert result.exit_code == 0
    assert "not found" in result.output.lower() or "warning" in result.output.lower()


def test_scan_apply_confirm_yes(tmp_path):
    """scan --apply without --yes redacts when user answers 'y'."""
    import httpx
    from synthadoc.cli._credentials import Target
    wiki_root = _make_wiki(tmp_path, {
        "pg": "# Page\n\nemail: user@example.com\n"
    })
    fake_target = Target(url="http://127.0.0.1:9999")
    fake_cfg = MagicMock(server=MagicMock(client_timeout_seconds=30))
    with patch("synthadoc.cli.retract._resolve_wiki_root", return_value=wiki_root), \
         patch("synthadoc.cli.retract._load_wiki_config") as mock_cfg, \
         patch("synthadoc.cli.retract._get_audit_db") as mock_db, \
         patch("synthadoc.cli._http._call_target", return_value=(fake_target, fake_cfg)), \
         patch("httpx.post", side_effect=httpx.ConnectError("connection refused")):
        from synthadoc.config import SecurityConfig
        mock_cfg.return_value = MagicMock(security=SecurityConfig(sensitive_scan_enabled=True))
        mock_db.return_value = MagicMock(
            init=AsyncMock(),
            record_retract_event=AsyncMock(),
        )
        result = runner.invoke(retract_app, ["scan", "-w", "wiki", "--apply"], input="y\n")
    assert result.exit_code == 0
    content = (wiki_root / "wiki" / "pg.md").read_text(encoding="utf-8")
    assert "user@example.com" not in content
    assert "[REDACTED]" in content


def test_scan_apply_abort_on_no(tmp_path):
    """scan --apply without --yes aborts when user answers 'n'."""
    wiki_root = _make_wiki(tmp_path, {
        "pg": "# Page\n\nemail: user@example.com\n"
    })
    with patch("synthadoc.cli.retract._resolve_wiki_root", return_value=wiki_root), \
         patch("synthadoc.cli.retract._load_wiki_config") as mock_cfg, \
         patch("synthadoc.cli.retract._get_audit_db") as mock_db:
        from synthadoc.config import SecurityConfig
        mock_cfg.return_value = MagicMock(security=SecurityConfig(sensitive_scan_enabled=True))
        mock_db.return_value = MagicMock(init=AsyncMock(), record_retract_event=AsyncMock())
        result = runner.invoke(retract_app, ["scan", "-w", "wiki", "--apply"], input="n\n")
    assert result.exit_code == 0
    assert "Aborted" in result.output


def test_scan_apply_zero_lines_changed(tmp_path):
    """When mask_page reports 0 changed lines no file is written and no audit event logged."""
    import httpx
    from synthadoc.cli._credentials import Target
    wiki_root = _make_wiki(tmp_path, {
        "pg": "# Page\n\nemail: user@example.com\n"
    })
    fake_target = Target(url="http://127.0.0.1:9999")
    fake_cfg = MagicMock(server=MagicMock(client_timeout_seconds=30))
    with patch("synthadoc.cli.retract._resolve_wiki_root", return_value=wiki_root), \
         patch("synthadoc.cli.retract._load_wiki_config") as mock_cfg, \
         patch("synthadoc.cli.retract._get_audit_db") as mock_db, \
         patch("synthadoc.cli._http._call_target", return_value=(fake_target, fake_cfg)), \
         patch("httpx.post", side_effect=httpx.ConnectError("connection refused")), \
         patch("synthadoc.core.retract.SensitiveScanner.mask_page", return_value=("unchanged", 0)):
        from synthadoc.config import SecurityConfig
        mock_cfg.return_value = MagicMock(security=SecurityConfig(sensitive_scan_enabled=True))
        mock_db_inst = MagicMock(init=AsyncMock(), record_retract_event=AsyncMock())
        mock_db.return_value = mock_db_inst
        result = runner.invoke(retract_app, ["scan", "-w", "wiki", "--apply", "--yes"])
    assert result.exit_code == 0
    mock_db_inst.record_retract_event.assert_not_called()


def test_retract_apply_uses_server_when_reachable(tmp_path):
    """scan --apply posts to a running server's /retract/apply and does not mask locally."""
    import httpx
    from synthadoc.cli._credentials import Target
    wiki_root = _make_wiki(tmp_path, {
        "pg": "# Page\n\nemail: user@example.com\n"
    })
    fake_target = Target(url="http://127.0.0.1:9999")
    fake_cfg = MagicMock(server=MagicMock(client_timeout_seconds=30))
    fake_response = MagicMock()
    fake_response.raise_for_status = MagicMock()
    fake_response.json.return_value = {
        "pages_masked": 1, "lines_changed": 1,
        "snapshots_masked": 0, "citations_masked": 0, "sidecars_masked": 0,
    }
    with patch("synthadoc.cli.retract._resolve_wiki_root", return_value=wiki_root), \
         patch("synthadoc.cli.retract._load_wiki_config") as mock_cfg, \
         patch("synthadoc.cli.retract._get_audit_db") as mock_db, \
         patch("synthadoc.cli._http._call_target", return_value=(fake_target, fake_cfg)), \
         patch("httpx.post", return_value=fake_response) as mock_post:
        from synthadoc.config import SecurityConfig
        mock_cfg.return_value = MagicMock(security=SecurityConfig(sensitive_scan_enabled=True))
        mock_db_inst = MagicMock(init=AsyncMock(), record_retract_event=AsyncMock())
        mock_db.return_value = mock_db_inst
        result = runner.invoke(retract_app, ["scan", "-w", "wiki", "--apply", "--yes"])
    assert result.exit_code == 0
    mock_post.assert_called_once()
    assert "Server-side" in result.output
    assert "1 line(s) redacted across 1 page(s)" in result.output
    # Masking happened server-side (mocked away) — the local file and audit log
    # must be untouched, proving apply_retract did NOT run in-process.
    content = (wiki_root / "wiki" / "pg.md").read_text(encoding="utf-8")
    assert "user@example.com" in content
    mock_db_inst.record_retract_event.assert_not_called()


def test_retract_apply_falls_back_to_local_when_no_server(tmp_path):
    """scan --apply falls back to local apply_retract() when no server is reachable."""
    import httpx
    from synthadoc.cli._credentials import Target
    wiki_root = _make_wiki(tmp_path, {
        "pg": "# Page\n\nemail: user@example.com\n"
    })
    fake_target = Target(url="http://127.0.0.1:9999")
    fake_cfg = MagicMock(server=MagicMock(client_timeout_seconds=30))
    with patch("synthadoc.cli.retract._resolve_wiki_root", return_value=wiki_root), \
         patch("synthadoc.cli.retract._load_wiki_config") as mock_cfg, \
         patch("synthadoc.cli.retract._get_audit_db") as mock_db, \
         patch("synthadoc.cli._http._call_target", return_value=(fake_target, fake_cfg)), \
         patch("httpx.post", side_effect=httpx.ConnectError("connection refused")) as mock_post:
        from synthadoc.config import SecurityConfig
        mock_cfg.return_value = MagicMock(security=SecurityConfig(sensitive_scan_enabled=True))
        mock_db_inst = MagicMock(init=AsyncMock(), record_retract_event=AsyncMock())
        mock_db.return_value = mock_db_inst
        result = runner.invoke(retract_app, ["scan", "-w", "wiki", "--apply", "--yes"])
    assert result.exit_code == 0
    mock_post.assert_called_once()
    assert "No server running for this wiki — applying locally." in result.output
    content = (wiki_root / "wiki" / "pg.md").read_text(encoding="utf-8")
    assert "user@example.com" not in content
    assert "[REDACTED]" in content


def test_scan_finds_and_apply_masks_frontmatter_only_secret(tmp_path):
    """End-to-end for a secret that lives only in the page's frontmatter: the
    dry-run scan reports it, and --apply (local fallback) actually masks it
    rather than reporting '0 line(s) redacted'."""
    import httpx
    from synthadoc.cli._credentials import Target
    secret = "sk-live-aBc123XyZ999000111"
    original = (
        "---\n"
        "title: Leaky\n"
        f"resource: https://example.com/doc?api_key={secret}\n"
        "my_custom_property: keep me\n"
        "---\n\n"
        "# Leaky\n\nClean body.\n"
    )
    wiki_root = _make_wiki(tmp_path, {"leaky": original})
    fake_target = Target(url="http://127.0.0.1:9999")
    fake_cfg = MagicMock(server=MagicMock(client_timeout_seconds=30))
    with patch("synthadoc.cli.retract._resolve_wiki_root", return_value=wiki_root), \
         patch("synthadoc.cli.retract._load_wiki_config") as mock_cfg, \
         patch("synthadoc.cli._http._call_target", return_value=(fake_target, fake_cfg)), \
         patch("httpx.post", side_effect=httpx.ConnectError("connection refused")):
        from synthadoc.config import SecurityConfig
        mock_cfg.return_value = MagicMock(security=SecurityConfig(sensitive_scan_enabled=True))
        dry = runner.invoke(retract_app, ["scan", "-w", "wiki"])
        applied = runner.invoke(retract_app, ["scan", "-w", "wiki", "--apply", "--yes"])

    assert dry.exit_code == 0, dry.output
    assert "leaky" in dry.output
    assert "api_key" in dry.output
    assert secret not in dry.output

    assert applied.exit_code == 0, applied.output
    assert "1 line(s) redacted across 1 page(s)" in applied.output
    content = (wiki_root / "wiki" / "leaky.md").read_text(encoding="utf-8")
    assert content == original.replace(secret, "[REDACTED]")


def test_retract_apply_server_read_timeout_exits_cleanly(tmp_path):
    """A reachable server that times out on /retract/apply must exit cleanly, not crash."""
    import httpx
    from synthadoc.cli._credentials import Target
    wiki_root = _make_wiki(tmp_path, {
        "pg": "# Page\n\nemail: user@example.com\n"
    })
    fake_target = Target(url="http://127.0.0.1:9999")
    fake_cfg = MagicMock(server=MagicMock(client_timeout_seconds=30))
    with patch("synthadoc.cli.retract._resolve_wiki_root", return_value=wiki_root), \
         patch("synthadoc.cli.retract._load_wiki_config") as mock_cfg, \
         patch("synthadoc.cli.retract._get_audit_db") as mock_db, \
         patch("synthadoc.cli._http._call_target", return_value=(fake_target, fake_cfg)), \
         patch("httpx.post", side_effect=httpx.ReadTimeout("timed out")):
        from synthadoc.config import SecurityConfig
        mock_cfg.return_value = MagicMock(security=SecurityConfig(sensitive_scan_enabled=True))
        mock_db.return_value = MagicMock(init=AsyncMock(), record_retract_event=AsyncMock())
        result = runner.invoke(retract_app, ["scan", "-w", "wiki", "--apply", "--yes"])
    assert result.exit_code != 0
    assert "Traceback" not in result.output
    assert "timed out" in result.output.lower()
    # The file must be untouched — no local fallback should run on a timeout.
    content = (wiki_root / "wiki" / "pg.md").read_text(encoding="utf-8")
    assert "user@example.com" in content


def test_retract_apply_server_http_status_error_exits_cleanly(tmp_path):
    """A reachable server that returns an error status on /retract/apply must exit cleanly."""
    import httpx
    from synthadoc.cli._credentials import Target
    wiki_root = _make_wiki(tmp_path, {
        "pg": "# Page\n\nemail: user@example.com\n"
    })
    fake_target = Target(url="http://127.0.0.1:9999")
    fake_cfg = MagicMock(server=MagicMock(client_timeout_seconds=30))

    req = httpx.Request("POST", "http://127.0.0.1:9999/retract/apply")
    fake_resp = MagicMock(spec=httpx.Response)
    fake_resp.status_code = 400
    fake_resp.json.return_value = {"detail": "invalid slug"}
    fake_resp.text = "invalid slug"
    status_error = httpx.HTTPStatusError("400", request=req, response=fake_resp)
    fake_resp.raise_for_status = MagicMock(side_effect=status_error)

    with patch("synthadoc.cli.retract._resolve_wiki_root", return_value=wiki_root), \
         patch("synthadoc.cli.retract._load_wiki_config") as mock_cfg, \
         patch("synthadoc.cli.retract._get_audit_db") as mock_db, \
         patch("synthadoc.cli._http._call_target", return_value=(fake_target, fake_cfg)), \
         patch("httpx.post", return_value=fake_resp):
        from synthadoc.config import SecurityConfig
        mock_cfg.return_value = MagicMock(security=SecurityConfig(sensitive_scan_enabled=True))
        mock_db.return_value = MagicMock(init=AsyncMock(), record_retract_event=AsyncMock())
        result = runner.invoke(retract_app, ["scan", "-w", "wiki", "--apply", "--yes"])
    assert result.exit_code != 0
    assert "Traceback" not in result.output
    assert "400" in result.output
    # The file must be untouched — no local fallback should run on an HTTP error.
    content = (wiki_root / "wiki" / "pg.md").read_text(encoding="utf-8")
    assert "user@example.com" in content


def test_status_table_with_events(tmp_path):
    """status without --json renders schedule header and per-page Rich table."""
    wiki_root = _make_wiki(tmp_path, {})
    fake_events = [
        {
            "event": "retract_scan",
            "timestamp": "2026-08-27T12:00:00+00:00",
            "metadata": json.dumps({
                "slug": "my-page",
                "matches_count": 2,
                "pattern_names": ["email", "api_key"],
                "applied": True,
            }),
        }
    ]
    fake_cycle = {
        "event": "retract_cycle",
        "timestamp": "2026-08-27T12:00:00+00:00",
        "metadata": json.dumps({
            "pages_scanned": 10,
            "pages_with_matches": 1,
            "next_run_at": "2026-09-03T12:00:00+00:00",
        }),
    }
    with patch("synthadoc.cli.retract._resolve_wiki_root", return_value=wiki_root), \
         patch("synthadoc.cli.retract._load_wiki_config") as mock_cfg, \
         patch("synthadoc.cli.retract._get_audit_db") as mock_db:
        from synthadoc.config import SecurityConfig
        mock_cfg.return_value = MagicMock(security=SecurityConfig(sensitive_scan_enabled=True))
        mock_db_inst = MagicMock()
        mock_db_inst.init = AsyncMock()
        mock_db_inst.get_last_retract_cycle = AsyncMock(return_value=fake_cycle)
        mock_db_inst.list_retract_events = AsyncMock(return_value=fake_events)
        mock_db.return_value = mock_db_inst
        result = runner.invoke(retract_app, ["status", "-w", "wiki"])
    assert result.exit_code == 0
    assert "my-page" in result.output
    assert "10" in result.output  # pages_scanned shown in header


def test_status_no_events_message(tmp_path):
    """status without --json and no events prints the schedule header and 'none found' message."""
    wiki_root = _make_wiki(tmp_path, {})
    with patch("synthadoc.cli.retract._resolve_wiki_root", return_value=wiki_root), \
         patch("synthadoc.cli.retract._load_wiki_config") as mock_cfg, \
         patch("synthadoc.cli.retract._get_audit_db") as mock_db:
        from synthadoc.config import SecurityConfig
        mock_cfg.return_value = MagicMock(security=SecurityConfig(sensitive_scan_enabled=True))
        mock_db_inst = MagicMock()
        mock_db_inst.init = AsyncMock()
        mock_db_inst.get_last_retract_cycle = AsyncMock(return_value=None)
        mock_db_inst.list_retract_events = AsyncMock(return_value=[])
        mock_db.return_value = mock_db_inst
        result = runner.invoke(retract_app, ["status", "-w", "wiki"])
    assert result.exit_code == 0
    assert "Not yet run" in result.output
    assert "No per-page redaction records found" in result.output


# ---------------------------------------------------------------------------
# --changed-only flag
# ---------------------------------------------------------------------------

def test_scan_changed_only_no_previous_cycle(tmp_path):
    """--changed-only with no prior cycle record scans all pages and notes it."""
    wiki_root = _make_wiki(tmp_path, {"pg": "api_key = sk-abcdefghijklmnopqrst"})
    with patch("synthadoc.cli.retract._resolve_wiki_root", return_value=wiki_root), \
         patch("synthadoc.cli.retract._load_wiki_config") as mock_cfg, \
         patch("synthadoc.cli.retract._last_cycle_cutoff", return_value=None):
        from synthadoc.config import SecurityConfig
        mock_cfg.return_value = MagicMock(security=SecurityConfig(sensitive_scan_enabled=True))
        result = runner.invoke(retract_app, ["scan", "-w", "wiki", "--changed-only"])
    assert result.exit_code == 0
    # Should note "no previous scan" and still find the match
    assert "no previous scan" in result.output.lower()
    assert "pg" in result.output


def test_scan_changed_only_skips_old_files(tmp_path):
    """--changed-only skips pages that have not been modified since the last scan."""
    from datetime import timezone
    wiki_root = _make_wiki(tmp_path, {
        "old-page": "api_key = sk-abcdefghijklmnopqrst",
        "new-page": "normal content",
    })
    # Simulate: cutoff is in the future — all pages are "old"
    future_cutoff = datetime(2099, 1, 1, tzinfo=timezone.utc)
    with patch("synthadoc.cli.retract._resolve_wiki_root", return_value=wiki_root), \
         patch("synthadoc.cli.retract._load_wiki_config") as mock_cfg, \
         patch("synthadoc.cli.retract._last_cycle_cutoff", return_value=future_cutoff):
        from synthadoc.config import SecurityConfig
        mock_cfg.return_value = MagicMock(security=SecurityConfig(sensitive_scan_enabled=True))
        result = runner.invoke(retract_app, ["scan", "-w", "wiki", "--changed-only"])
    assert result.exit_code == 0
    # All pages are older than the future cutoff — nothing to scan
    assert "No pages modified since the last scan" in result.output


def test_scan_changed_only_scans_recent_files(tmp_path):
    """--changed-only scans pages that are newer than the cutoff."""
    from datetime import timezone
    wiki_root = _make_wiki(tmp_path, {
        "recent-page": "api_key = sk-abcdefghijklmnopqrst",
    })
    # Cutoff is in the distant past — all current files are "newer"
    old_cutoff = datetime(2000, 1, 1, tzinfo=timezone.utc)
    with patch("synthadoc.cli.retract._resolve_wiki_root", return_value=wiki_root), \
         patch("synthadoc.cli.retract._load_wiki_config") as mock_cfg, \
         patch("synthadoc.cli.retract._last_cycle_cutoff", return_value=old_cutoff):
        from synthadoc.config import SecurityConfig
        mock_cfg.return_value = MagicMock(security=SecurityConfig(sensitive_scan_enabled=True))
        result = runner.invoke(retract_app, ["scan", "-w", "wiki", "--changed-only"])
    assert result.exit_code == 0
    # Page is newer than 2000 cutoff — should appear in results
    assert "recent-page" in result.output


# ---------------------------------------------------------------------------
# retract backfill
# ---------------------------------------------------------------------------

_BACKFILL_SECRET = "sk-live-aBc123XyZ999000111"


def test_retract_backfill_masks_slugs_from_list_retracted_slugs(tmp_path):
    """backfill --yes re-masks historical artifacts for every slug that
    list_retracted_slugs() reports, even though the current page body
    (already redacted under the old code) has no live match."""
    import asyncio
    from synthadoc.storage.log import AuditDB

    wiki_root = _make_wiki(tmp_path, {
        "leaky": "# Leaky\n\napi_key: [REDACTED]\n",
    })
    db = AuditDB(wiki_root / ".synthadoc" / "audit.db")

    async def _seed():
        await db.init()
        await db.record_lifecycle_event(
            "leaky", "draft", "active", "reviewed", "user",
            content_snapshot=f"api_key: {_BACKFILL_SECRET}", force=True,
        )
        await db.record_retract_event(
            slug="leaky", matches_count=1, pattern_names=["api_key"], applied=True,
        )

    asyncio.run(_seed())

    with patch("synthadoc.cli.retract._resolve_wiki_root", return_value=wiki_root), \
         patch("synthadoc.cli.retract._load_wiki_config") as mock_cfg:
        from synthadoc.config import SecurityConfig
        mock_cfg.return_value = MagicMock(security=SecurityConfig(sensitive_scan_enabled=True))
        result = runner.invoke(retract_app, ["backfill", "-w", "wiki", "--yes"])

    assert result.exit_code == 0, result.output
    assert "1 snapshot(s)" in result.output

    async def _check():
        return await db.get_snapshot_by_index("leaky", 1)

    snap = asyncio.run(_check())
    assert _BACKFILL_SECRET not in snap["content_snapshot"]
    # Current page body (already masked by the original --apply) is untouched.
    content = (wiki_root / "wiki" / "leaky.md").read_text(encoding="utf-8")
    assert "[REDACTED]" in content


def test_retract_backfill_no_slugs_reports_nothing_to_do(tmp_path):
    """backfill with no previously-retracted slugs prints a no-op message and exits 0."""
    wiki_root = _make_wiki(tmp_path, {})
    with patch("synthadoc.cli.retract._resolve_wiki_root", return_value=wiki_root), \
         patch("synthadoc.cli.retract._load_wiki_config") as mock_cfg:
        from synthadoc.config import SecurityConfig
        mock_cfg.return_value = MagicMock(security=SecurityConfig(sensitive_scan_enabled=True))
        result = runner.invoke(retract_app, ["backfill", "-w", "wiki", "--yes"])
    assert result.exit_code == 0
    assert "nothing to backfill" in result.output.lower()


def test_retract_backfill_abort_on_no(tmp_path):
    """backfill without --yes aborts when the user declines the confirmation prompt."""
    import asyncio
    from synthadoc.storage.log import AuditDB

    wiki_root = _make_wiki(tmp_path, {
        "leaky": "# Leaky\n\napi_key: [REDACTED]\n",
    })
    db = AuditDB(wiki_root / ".synthadoc" / "audit.db")

    async def _seed():
        await db.init()
        await db.record_retract_event(
            slug="leaky", matches_count=1, pattern_names=["api_key"], applied=True,
        )

    asyncio.run(_seed())

    with patch("synthadoc.cli.retract._resolve_wiki_root", return_value=wiki_root), \
         patch("synthadoc.cli.retract._load_wiki_config") as mock_cfg:
        from synthadoc.config import SecurityConfig
        mock_cfg.return_value = MagicMock(security=SecurityConfig(sensitive_scan_enabled=True))
        result = runner.invoke(retract_app, ["backfill", "-w", "wiki"], input="n\n")
    assert result.exit_code == 0
    assert "Aborted" in result.output


def test_retract_backfill_continues_after_one_slug_fails(tmp_path):
    """One slug's masking raising must not abort the whole backfill batch —
    the other slug's counts still show up in the final summary, and the
    output flags that something failed (mirrors apply_retract()'s own
    per-slug failure isolation)."""
    import asyncio
    from synthadoc.storage.log import AuditDB

    wiki_root = _make_wiki(tmp_path, {
        "bad": "# Bad\n\napi_key: [REDACTED]\n",
        "good": "# Good\n\napi_key: [REDACTED]\n",
    })
    db = AuditDB(wiki_root / ".synthadoc" / "audit.db")

    async def _seed():
        await db.init()
        for slug in ("bad", "good"):
            await db.record_retract_event(
                slug=slug, matches_count=1, pattern_names=["api_key"], applied=True,
            )

    asyncio.run(_seed())

    async def _fake_mask(store, audit_db, wiki_root_arg, scanner, slug):
        if slug == "bad":
            raise RuntimeError("boom")
        return (1, 2, 3)

    with patch("synthadoc.cli.retract._resolve_wiki_root", return_value=wiki_root), \
         patch("synthadoc.cli.retract._load_wiki_config") as mock_cfg, \
         patch(
             "synthadoc.core.retract._mask_historical_artifacts",
             new=AsyncMock(side_effect=_fake_mask),
         ):
        from synthadoc.config import SecurityConfig
        mock_cfg.return_value = MagicMock(security=SecurityConfig(sensitive_scan_enabled=True))
        result = runner.invoke(retract_app, ["backfill", "-w", "wiki", "--yes"])

    assert result.exit_code == 0, result.output
    # "good" slug's counts still reflected in the final summary.
    assert "1 snapshot(s)" in result.output
    assert "2 citation(s)" in result.output
    assert "3 sidecar(s)" in result.output
    # Output flags that one slug failed.
    assert "fail" in result.output.lower()


def test_scan_reports_and_apply_masks_staged_candidates(tmp_path):
    """scan covers wiki/candidates/ (dry-run lists it, --apply masks it locally)."""
    import httpx
    from synthadoc.cli._credentials import Target
    wiki_root = _make_wiki(tmp_path, {"pg": "# Clean\n"})
    cand = wiki_root / "wiki" / "candidates"
    cand.mkdir()
    (cand / "staged.md").write_text("# S\n\nemail: user@example.com\n", encoding="utf-8")
    fake_target = Target(url="http://127.0.0.1:9999")
    fake_cfg = MagicMock(server=MagicMock(client_timeout_seconds=30))
    from synthadoc.config import SecurityConfig
    with patch("synthadoc.cli.retract._resolve_wiki_root", return_value=wiki_root), \
         patch("synthadoc.cli.retract._load_wiki_config") as mock_cfg, \
         patch("synthadoc.cli.retract._get_audit_db") as mock_db, \
         patch("synthadoc.cli._http._call_target", return_value=(fake_target, fake_cfg)), \
         patch("httpx.post", side_effect=httpx.ConnectError("refused")):
        mock_cfg.return_value = MagicMock(security=SecurityConfig(sensitive_scan_enabled=True))
        mock_db.return_value = MagicMock(init=AsyncMock(), record_retract_event=AsyncMock())
        dry = runner.invoke(retract_app, ["scan", "-w", "wiki"])
        assert "candidates/staged" in dry.output
        assert "user@example.com" in (cand / "staged.md").read_text(encoding="utf-8")
        done = runner.invoke(retract_app, ["scan", "-w", "wiki", "--apply", "--yes"])
    assert done.exit_code == 0, done.output
    assert "user@example.com" not in (cand / "staged.md").read_text(encoding="utf-8")
