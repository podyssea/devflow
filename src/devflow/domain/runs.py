from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from typing import Self


class RunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"
    # A destructive workflow was terminated by DevFlow itself (cancelled,
    # timed out, or stopped by an unexpected local error) after it may
    # already have affected remote state - terminating the local
    # subprocess does not guarantee the remote effect (e.g. an in-flight
    # rsync) also stopped. Distinct from CANCELLED/FAILED, which both
    # mean the workflow had a chance to report its own definite outcome.
    # Requires explicit acknowledgement, mirroring a remote operation's
    # unknown outcome.
    UNCERTAIN = "uncertain"

    @property
    def active(self) -> bool:
        return self in (RunStatus.QUEUED, RunStatus.RUNNING)


TRANSITIONS = {
    RunStatus.QUEUED: frozenset(
        (
            RunStatus.RUNNING,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
            RunStatus.INTERRUPTED,
        )
    ),
    RunStatus.RUNNING: frozenset(
        (
            RunStatus.SUCCEEDED,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
            RunStatus.INTERRUPTED,
            RunStatus.UNCERTAIN,
        )
    ),
}


@dataclass(frozen=True)
class Run:
    id: str
    project_id: str
    environment_id: str
    workflow_id: str
    queued_at: datetime
    status: RunStatus = RunStatus.QUEUED
    started_at: datetime | None = None
    completed_at: datetime | None = None
    exit_code: int | None = None
    diagnostic: str | None = None

    def transition(
        self,
        status: RunStatus,
        at: datetime,
        *,
        exit_code: int | None = None,
        diagnostic: str | None = None,
    ) -> Self:
        if status not in TRANSITIONS.get(self.status, ()):
            raise ValueError(f"Cannot move a {self.status} run to {status}.")
        return replace(
            self,
            status=status,
            started_at=at if status is RunStatus.RUNNING else self.started_at,
            completed_at=None if status.active else at,
            exit_code=exit_code,
            diagnostic=diagnostic,
        )
