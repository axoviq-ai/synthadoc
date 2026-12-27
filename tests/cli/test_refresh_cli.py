# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026-2027 Paul Chen / axoviq.com
"""The CLI sends a refresh, and discarding a candidate drops its held source text."""
from typer.testing import CliRunner

from synthadoc.cli.main import app
from synthadoc.core import pending_sources


def test_ingest_refresh_is_sent_to_the_server(monkeypatch):
    sent = []
    monkeypatch.setattr("synthadoc.cli.ingest.post",
                        lambda wiki, path, body, **kw: sent.append(body) or {"job_id": "j1"})
    result = CliRunner().invoke(app, ["ingest", "https://example.com/doc", "--refresh", "-w", "w"])
    assert result.exit_code == 0, result.output
    assert sent == [{"source": "https://example.com/doc", "force": False, "refresh": True}]


def test_discard_drops_the_held_text(tmp_wiki):
    candidates = tmp_wiki / "wiki" / "candidates"
    candidates.mkdir(parents=True, exist_ok=True)
    (candidates / "doc-page.md").write_text("# doc", encoding="utf-8")
    pending_sources.hold(tmp_wiki, "doc-page", "doc", "NEW", [])

    result = CliRunner().invoke(app, ["candidates", "discard", "doc-page", "-w", str(tmp_wiki)])

    assert result.exit_code == 0, result.output
    assert not (tmp_wiki / ".synthadoc" / "extracted" / "pending" / "doc-page").exists()
