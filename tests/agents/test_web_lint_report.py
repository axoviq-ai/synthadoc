# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 William Johnason / axoviq.com
"""Lint started from chat workflows: it keeps adversarial warnings, and the report
lists pages the adversarial check holds apart from contradictions."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from synthadoc.agents.lint_agent import LintAgent, _load_adv_hash_cache
from synthadoc.agents.workflows import _tools
from synthadoc.agents.workflows.lint_report import LintReportWorkflow
from synthadoc.storage.log import AuditDB, LogWriter
from synthadoc.storage.wiki import WikiPage, WikiStorage

WARNINGS = [{"claim": "A", "concern": "unsupported"}, {"claim": "B", "concern": "overstated"}]


def _page(status="active", note=None, warnings=()):
    return WikiPage(title="P", tags=[], content="Content.", status=status, confidence="high",
                    sources=[], lint_warnings=list(warnings), contradiction_note=note)


def _agent(tmp_wiki, store, **kwargs):
    return LintAgent(provider=AsyncMock(), store=store,
                     log_writer=LogWriter(tmp_wiki / "wiki" / "log.md"), **kwargs)


@pytest.mark.asyncio
async def test_skipping_the_adversarial_pass_can_keep_warnings(tmp_wiki):
    store = WikiStorage(tmp_wiki / "wiki")
    store.write_page("p", _page(warnings=WARNINGS))
    await _agent(tmp_wiki, store).run(adversarial=False, keep_warnings=True)
    assert store.read_page("p").lint_warnings == WARNINGS


@pytest.mark.asyncio
async def test_cleared_warnings_are_looked_for_again(tmp_wiki):
    """--no-adversarial clears warnings. The next full run must review the page again,
    or an unchanged page would never get them back."""
    store = WikiStorage(tmp_wiki / "wiki")
    store.write_page("p", _page())
    agent = _agent(tmp_wiki, store, adversarial_provider=AsyncMock())
    with patch.object(agent, "_adversarial_single",
                      new=AsyncMock(return_value=(WARNINGS[:1], 1))) as review:
        await agent.run(adversarial=True, lifecycle=False)
        await agent.run(adversarial=False, lifecycle=False)
        assert "p" not in _load_adv_hash_cache(tmp_wiki)
        await agent.run(adversarial=True, lifecycle=False)
    assert review.await_count == 2
    assert store.read_page("p").lint_warnings == WARNINGS[:1]


@pytest.mark.asyncio
@pytest.mark.parametrize("kwargs,adversarial", [({}, False), ({"adversarial": True}, True)])
async def test_workflow_lint_never_clears_warnings(kwargs, adversarial):
    queue = SimpleNamespace(enqueue=AsyncMock(return_value="j1"))
    ctx = SimpleNamespace(queue=queue, submitter="local:local", send_sse_event=AsyncMock())
    with patch.object(_tools, "tool_poll_job", new=AsyncMock(return_value={"status": "success"})):
        await _tools.tool_run_lint(ctx, **kwargs)
    payload = queue.enqueue.await_args.args[1]
    assert payload["adversarial"] is adversarial
    assert payload["keep_warnings"] is True


@pytest.mark.asyncio
async def test_lint_report_workflow_runs_the_adversarial_review():
    ctx = SimpleNamespace(send_sse_event=AsyncMock())
    with patch("synthadoc.agents.workflows.lint_report.tool_run_lint",
               new=AsyncMock(return_value={"status": "success"})) as run:
        await LintReportWorkflow().get_tool_fns(ctx)["run_lint"]()
    assert run.await_args.kwargs["adversarial"] is True


async def _report(tmp_wiki):
    store = WikiStorage(tmp_wiki / "wiki")
    store.write_page("held", _page("contradicted", "adversarial gate: 2 warning(s)", WARNINGS))
    store.write_page("real", _page("contradicted", "Source X says otherwise"))
    (tmp_wiki / ".synthadoc").mkdir(exist_ok=True)
    audit = AuditDB(tmp_wiki / ".synthadoc" / "audit.db")
    await audit.init()
    for slug in ("held", "real"):
        await audit.set_page_state(slug, "contradicted", "lint")
    ctx = SimpleNamespace(store=store, audit_db=audit, wiki_root=tmp_wiki,
                          send_sse_event=AsyncMock())
    return await _tools.tool_get_lint_report(ctx)


@pytest.mark.asyncio
async def test_held_pages_are_not_listed_as_contradictions(tmp_wiki):
    report = await _report(tmp_wiki)
    assert [p["slug"] for p in report["contradicted_pages"]] == ["real"]
    assert [(p["slug"], p["warning_count"]) for p in report["held_pages"]] == [("held", 2)]


@pytest.mark.asyncio
async def test_report_text_has_a_held_section(tmp_wiki):
    report = await _report(tmp_wiki)
    with patch("synthadoc.agents.workflows.lint_report.tool_run_lint",
               new=AsyncMock(return_value={"status": "success"})), \
         patch("synthadoc.agents.workflows.lint_report.tool_get_lint_report",
               new=AsyncMock(return_value=report)):
        events = [e async for e in LintReportWorkflow().run_for_cli_provider(
            SimpleNamespace(send_sse_event=AsyncMock()), "run lint", None)]
    text = next(e["data"]["text"] for e in events if e["event"] == "token")
    contradicted, rest = text.split("**Held by the Adversarial Check**")
    assert "- held" not in contradicted and "- real" in contradicted
    assert "- [[held]]  (2 warnings)" in rest
    assert "contradiction resolver" in rest
    assert "- Held by the adversarial check: 1" in text
