# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026-2027 Paul Chen / axoviq.com
"""What the server answers, with names."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class JobStatus(StrEnum):
    """The states of a job. All but PENDING and IN_PROGRESS are final."""

    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    DEAD = "dead"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"


_FINAL = frozenset({JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.DEAD,
                    JobStatus.SKIPPED, JobStatus.CANCELLED})


@dataclass(frozen=True)
class Access:
    """Who a key is.

    Attributes:
        name: The key's name.
        role: ``viewer``, ``contributor``, ``operator`` or ``admin``; may be None.
        scopes: The permissions it holds.
    """

    name: str
    role: str | None
    scopes: frozenset[str]


@dataclass(frozen=True)
class Job:
    """One job on the server.

    Attributes:
        id: The job's id.
        status: A JobStatus value. A newer server may add one.
        error: Why it failed or was skipped; empty otherwise.
        raw: Everything the server sent.
    """

    id: str
    status: str                 # a JobStatus value; a newer server may add one
    error: str = ""
    raw: dict = field(default_factory=dict)

    @classmethod
    def from_json(cls, data: dict) -> "Job":
        """Build a Job from the server's answer."""
        return cls(data["id"], data["status"], str(data.get("error") or ""), data)

    @property
    def done(self) -> bool:
        """True once the job has finished, however it finished.

        A state this version does not know counts as unfinished.
        """
        return self.status in _FINAL

    @property
    def succeeded(self) -> bool:
        """True if the job completed."""
        return self.status == JobStatus.COMPLETED

    @property
    def skipped(self) -> bool:
        """Not run on purpose, for example an unchanged source or a blocked domain."""
        return self.status == JobStatus.SKIPPED

    def _result(self, name: str):
        return (self.raw.get("result") or {}).get(name)

    @property
    def pages_created(self) -> list[str]:
        """Pages the job created, staged or live."""
        return list(self._result("pages_created") or ())

    @property
    def pages_updated(self) -> list[str]:
        """Pages the job changed, staged or live."""
        return list(self._result("pages_updated") or ())

    @property
    def pages_staged(self) -> list[str]:
        """Pages waiting for review."""
        return list(self._result("pages_staged") or ())

    @property
    def pages_written_live(self) -> list[str]:
        """Pages created or changed without review."""
        staged = set(self.pages_staged)
        return sorted(set(self.pages_created + self.pages_updated) - staged)

    @property
    def cost_usd(self) -> float:
        """What the job's model calls cost, in US dollars."""
        return float(self._result("cost_usd") or 0.0)


@dataclass(frozen=True)
class Answer:
    """The wiki's answer to a question.

    Attributes:
        answer: The text of the answer.
        citations: Slugs of the pages it rests on.
        knowledge_gap: True if the wiki does not cover the question well.
        suggested_searches: Searches that might fill the gap.
        routing_warning: Set when the server had to search beyond the expected pages.
        raw: Everything the server sent.
    """

    answer: str
    citations: list[str]        # slugs of the pages the answer rests on
    knowledge_gap: bool         # True: the wiki does not cover the question well
    suggested_searches: list[str]
    routing_warning: str = ""
    raw: dict = field(default_factory=dict)

    @classmethod
    def from_json(cls, data: dict) -> "Answer":
        """Build an Answer from the server's answer."""
        return cls(data.get("answer", ""), list(data.get("citations") or ()),
                   bool(data.get("knowledge_gap")), list(data.get("suggested_searches") or ()),
                   data.get("routing_warning") or "", data)


@dataclass(frozen=True)
class ReviewPage:
    """A staged page that is waiting for review.

    Attributes:
        slug: The page's name.
        title: Its title.
        confidence: The confidence recorded for it.
        created: When it was created.
        replaces_existing: True if promoting it would replace a live page.
    """

    slug: str
    title: str
    confidence: str
    created: str
    replaces_existing: bool
