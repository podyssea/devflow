from pathlib import Path
from typing import Protocol

from devflow.domain.configuration import Configuration
from devflow.domain.remote import RemoteTarget, UnresolvedOperation
from devflow.domain.runs import Run, RunStatus


class ConfigurationError(Exception):
    pass


class HistoryError(Exception):
    pass


class MutationGuard(Protocol):
    """Cross-process mutation safety, shared by `RemoteService` and
    `SyncService` (a local sync workflow can affect the same remote
    infrastructure a Compose mutation does), in two parts:

    - `acquire()`/`release()`: a live mutual-exclusion lock held for one
      remote mutation's full in-process lifecycle. `acquire()` raises
      `RemoteError` immediately if another process already holds it;
      `release()` always succeeds. Not used by sync - a sync can run for
      minutes and must not block every other client's remote reads and
      mutations system-wide for that whole duration; its own protection
      is the durable record below instead.
    - `find_conflict()` / `find_conflict_for()` / `register()` / `clear()`:
      a durable record that survives process exit, so a crash or
      disconnect during an operation with a genuinely unknown outcome
      continues to block every other DevFlow profile - not merely the
      ones running at that same moment, which is all the live lock above
      can ever cover. `find_conflict()` checks a live `RemoteTarget`
      (used by `RemoteService`, which always has one);
      `find_conflict_for()` checks a candidate `UnresolvedOperation`
      directly (used by `SyncService`, which has no `RemoteTarget` of its
      own - only a project/environment identity, optionally enriched with
      its environment's own Compose identity when configured).
      `register()` raises `RemoteError` (fail-closed) if the record
      cannot be durably written; a mutation or sync must not be
      dispatched in that case.

    See `persistence.cross_profile_guard.FileMutationGuard` for the
    concrete implementation wired in at the composition root.
    """

    def acquire(self) -> object: ...
    def release(self, handle: object) -> None: ...
    def find_conflict(self, target: RemoteTarget) -> UnresolvedOperation | None: ...
    def find_conflict_for(
        self, candidate: UnresolvedOperation
    ) -> UnresolvedOperation | None: ...
    def register(self, operation: UnresolvedOperation) -> None: ...
    def register_if_no_conflict(
        self, candidate: UnresolvedOperation
    ) -> UnresolvedOperation | None: ...
    def clear(self, operation_id: str) -> None: ...


class NullMutationGuard:
    """No cross-process serialization - the default for every existing
    caller that does not explicitly wire a real guard, so in-process-only
    behavior (and every existing test) is unchanged unless a guard is
    passed in explicitly."""

    def acquire(self) -> object:
        return None

    def release(self, handle: object) -> None:
        pass

    def find_conflict(self, target: RemoteTarget) -> UnresolvedOperation | None:
        return None

    def find_conflict_for(
        self, candidate: UnresolvedOperation
    ) -> UnresolvedOperation | None:
        return None

    def register(self, operation: UnresolvedOperation) -> None:
        pass

    def register_if_no_conflict(
        self, candidate: UnresolvedOperation
    ) -> UnresolvedOperation | None:
        return None

    def clear(self, operation_id: str) -> None:
        pass


class ConfigurationSource(Protocol):
    path: Path

    async def load(self) -> Configuration: ...


class RunHistory(Protocol):
    async def initialize(self) -> None: ...

    async def create(self, run: Run) -> None: ...

    async def update(self, run: Run, *, previous: RunStatus) -> None: ...

    async def recent(self) -> list[Run]: ...

    async def latest_outcomes(self) -> dict[tuple[str, str], RunStatus]: ...
