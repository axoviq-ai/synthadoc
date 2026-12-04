# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Paul Chen / axoviq.com
"""Who may see a job: its own submitter, and anyone holding ``operate`` (step 8).

Every path that lists or reads a job — ``GET /jobs``, ``GET /jobs/{job_id}``, ``GET
/status``, the chat ``job_list``/``job_status`` actions, the job context
``query_agent.py`` hands the LLM, and the MCP ``synthadoc_jobs``/``synthadoc_status``
tools — filters through the same rule, so a non-operator sees only their own jobs
through any of them, not only the two HTTP routes.

Kept here rather than in ``core/queue.py``, the same way :func:`authorize_session
<synthadoc.auth.sessions.authorize_session>` is not part of the session store: the
queue module stays auth-agnostic.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Optional

from fastapi import HTTPException

if TYPE_CHECKING:
    from synthadoc.core.queue import Job


def may_see_job(job_submitter: Optional[str], *, submitter: str, scopes: frozenset[str]) -> bool:
    """Whether a caller with *submitter*/*scopes* may see a job whose own submitter is
    *job_submitter*.

    ``operate`` sees every job — ``ROLE_SCOPES`` (``auth/keys.py``) makes that exactly
    {operator, admin}, the same scope that already gates ``retry``/``cancel-pending``/
    ``delete``, so "may act on any job" and "may see any job" share one meaning.
    Otherwise only the job's own submitter may see it: a ``None`` *job_submitter* (a row
    from before this column existed, or an in-process child job with no outside caller)
    is nobody's own, so it is operator/admin-only — never "visible to everyone".
    """
    if "operate" in scopes:
        return True
    return job_submitter is not None and job_submitter == submitter


def visible_jobs(jobs: list["Job"], *, submitter: str, scopes: frozenset[str]) -> list["Job"]:
    """*jobs* filtered to what this caller may see — for a listing, not a single lookup."""
    return [j for j in jobs if may_see_job(j.submitter, submitter=submitter, scopes=scopes)]


def job_or_404(job: Optional["Job"], job_id: str, *, submitter: str, scopes: frozenset[str]) -> "Job":
    """*job* if the caller may see it, else the same 404 an unknown id gets — so an id
    cannot be probed to learn whether it exists and belongs to someone else."""
    if job is None or not may_see_job(job.submitter, submitter=submitter, scopes=scopes):
        raise HTTPException(status_code=404, detail=f"Job {job_id!r} not found")
    return job
