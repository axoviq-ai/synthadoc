# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026-2027 Paul Chen / axoviq.com
"""What the server answers, with names."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class JobStatus(StrEnum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    DEAD = "dead"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class Access:
    name: str
    role: str | None
    scopes: frozenset[str]


@dataclass(frozen=True)
class Job:
    id: str
    status: str                 # a JobStatus value; a newer server may add one
    error: str = ""
    raw: dict = field(default_factory=dict)

    @classmethod
    def from_json(cls, data: dict) -> "Job":
        return cls(data["id"], data["status"], str(data.get("error") or ""), data)

    @property
    def done(self) -> bool:
        return self.status not in (JobStatus.PENDING, JobStatus.IN_PROGRESS)

    @property
    def succeeded(self) -> bool:
        return self.status == JobStatus.COMPLETED

    @property
    def skipped(self) -> bool:
        """Not run on purpose, for example an unchanged source or a blocked domain."""
        return self.status == JobStatus.SKIPPED

    def _result(self, name: str):
        return (self.raw.get("result") or {}).get(name)

    @property
    def pages_created(self) -> list[str]:
        return list(self._result("pages_created") or ())

    @property
    def pages_updated(self) -> list[str]:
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
        return float(self._result("cost_usd") or 0.0)


@dataclass(frozen=True)
class ReviewPage:
    slug: str
    title: str
    confidence: str
    created: str
    replaces_existing: bool
