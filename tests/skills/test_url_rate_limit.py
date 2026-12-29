# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026-2027 Paul Chen / axoviq.com
"""A site's 429 means "slow down": the job waits and is tried again, the domain stays usable."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import respx

from synthadoc.config import load_config
from synthadoc.core.orchestrator import Orchestrator
from synthadoc.core.queue import JobStatus
from synthadoc.skills.base import SiteRateLimited
from synthadoc.skills.url.scripts.main import UrlSkill

URL = "https://busy.example/page"


async def _refusal(headers) -> SiteRateLimited:
    with respx.mock:
        respx.get(URL).mock(return_value=httpx.Response(429, headers=headers))
        with pytest.raises(SiteRateLimited) as caught:
            await UrlSkill().extract(URL)
    return caught.value


@pytest.mark.asyncio
@pytest.mark.usefixtures("fake_public_dns")
@pytest.mark.parametrize("headers, wait", [({"Retry-After": "120"}, 120), ({}, None),
                                           ({"Retry-After": "soon"}, None)])
async def test_the_skill_reports_how_long_the_site_asked_for(headers, wait):
    refusal = await _refusal(headers)
    assert (refusal.domain, refusal.retry_after) == ("busy.example", wait)


@pytest.mark.asyncio
@pytest.mark.usefixtures("fake_public_dns")
async def test_retry_after_may_be_a_date():
    later = datetime.now(timezone.utc) + timedelta(seconds=300)
    refusal = await _refusal({"Retry-After": format_datetime(later, usegmt=True)})
    assert 290 <= refusal.retry_after <= 300


async def _attempt(orch, job_id, error):
    with patch("synthadoc.core.orchestrator.make_provider"), \
         patch("synthadoc.agents.ingest_agent.IngestAgent.run", new=AsyncMock(side_effect=error)):
        await orch._run_ingest(job_id, URL, auto_confirm=True, submitter="test:queue")
    return next(j for j in await orch._queue.list_jobs() if j.id == job_id)


def _seconds_until(job) -> float:
    when = datetime.strptime(job.retry_after, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    return (when - datetime.now(timezone.utc)).total_seconds()


@pytest.mark.asyncio
@pytest.mark.parametrize("asked, waited", [(120, 120), (None, 60), (999_999, 3600)])
async def test_the_job_waits_and_the_domain_is_not_blocked(tmp_wiki, asked, waited):
    async with Orchestrator(wiki_root=tmp_wiki, config=load_config()) as orch:
        job_id = await orch._queue.enqueue("ingest", {"source": URL}, submitter="test:queue")
        job = await _attempt(orch, job_id, SiteRateLimited("busy.example", URL, asked))
    assert (job.status, job.retries) == (JobStatus.PENDING, 1)
    assert waited - 5 <= _seconds_until(job) <= waited
    assert "429" in job.error
    assert not (tmp_wiki / ".synthadoc" / "blocked_domains.json").exists()


@pytest.mark.asyncio
async def test_a_site_that_keeps_refusing_is_given_up_on(tmp_wiki):
    async with Orchestrator(wiki_root=tmp_wiki, config=load_config()) as orch:
        job_id = await orch._queue.enqueue("ingest", {"source": URL}, submitter="test:queue")
        for _ in range(3):
            job = await _attempt(orch, job_id, SiteRateLimited("busy.example", URL, None))
    assert job.status == JobStatus.DEAD
    assert not (tmp_wiki / ".synthadoc" / "blocked_domains.json").exists()
