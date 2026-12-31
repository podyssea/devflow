import fcntl
import json
import os
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import IO

from devflow.domain.remote import RemoteTarget, UnresolvedOperation
from devflow.integrations.remote_contracts import RemoteError
from devflow.persistence.profiles import default_registry_directory

GUARD_FILENAME = ".remote-mutation.lock"
PENDING_FILENAME = ".pending-operations.json"
PENDING_LOCK_FILENAME = ".pending-operations.lock"
PENDING_SCHEMA_VERSION = 1
PENDING_LOCK_TIMEOUT_SECONDS = 2.0
PENDING_LOCK_RETRY_INTERVAL_SECONDS = 0.05

# Only the fields `UnresolvedOperation.conflicts_with()`/`matches_route()`
# actually use, plus `action` and `daemon_id` for operator-facing
# diagnostics - no credentials, commands, or raw output, and nothing an
# existing per-profile audit row wouldn't already expose to its own
# profile. `finished_at` is intentionally not persisted here: a
# still-in-flight registration has none yet, and once an operation
# resolves to a definite outcome its record is removed rather than kept
# with a timestamp - see `clear_pending_operation`.
_FIELDS = (
    "id",
    "project_id",
    "environment_id",
    "endpoint",
    "compose_project",
    "service",
    "action",
    "route",
    "daemon_id",
)


def guard_path(directory: Path | None = None) -> Path:
    base = directory if directory is not None else default_registry_directory()
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    return base / GUARD_FILENAME


def open_remote_mutation_guard(directory: Path | None = None) -> IO[str]:
    """A single, blunt, system-wide advisory lock shared by every DevFlow
    profile/process on this machine - held for the duration of one remote
    mutation dispatch (`RemoteService.start()` through the end of
    `_run()`). Deliberately conservative: it does not distinguish which
    remote target a mutation targets, so two profiles mutating entirely
    unrelated infrastructure at the same moment are also serialized. This
    is an accepted trade-off for a mechanism simple enough to reason about
    and verify - see ARCHITECTURE.md's cross-profile execution safety
    section for what it does and does not cover.

    Uses the same OS-level advisory-lock primitive as the per-profile
    instance lock (`persistence.location.lock_data_directory`): held
    against an open file descriptor, so a crashed or killed holder
    releases it immediately and automatically on process exit for any
    reason - there is no stale-lock state to detect or clean up.

    Returns the open file handle (to be released by closing it once the
    mutation's full lifecycle - including its post-mutation status
    refresh - has finished) rather than releasing it itself, because the
    guarded work spans an async task that outlives the synchronous call
    that acquires it; see `RemoteService.start()`/`_run()`.
    """
    handle = guard_path(directory).open("a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        raise RemoteError(
            "A remote operation is active in another DevFlow profile on this Mac."
        ) from None
    return handle


def release_remote_mutation_guard(handle: IO[str] | None) -> None:
    if handle is not None:
        handle.close()  # releases the OS advisory lock implicitly


def _pending_path(directory: Path | None = None) -> Path:
    base = directory if directory is not None else default_registry_directory()
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    return base / PENDING_FILENAME


@contextmanager
def _locked_pending_file(directory: Path | None = None) -> Iterator[Path]:
    """Short-lived, bounded-wait exclusive lock across one read-modify-
    write transaction against the shared pending-operations file -
    deliberately separate from (and much shorter than) the mutation-wide
    guard above, so reading or registering a record never contends with
    an unrelated, possibly long-running mutation elsewhere. Mirrors
    `persistence/profiles.py`'s own registry read-modify-write lock, the
    same already-reviewed pattern for "multiple DevFlow processes safely
    sharing one small JSON file"."""
    path = _pending_path(directory)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock_path = path.parent / PENDING_LOCK_FILENAME
    deadline = time.monotonic() + PENDING_LOCK_TIMEOUT_SECONDS
    with lock_path.open("a") as handle:
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise RemoteError(
                        "Another DevFlow process is updating the shared "
                        "cross-profile operation record. Try again in a moment."
                    ) from None
                time.sleep(PENDING_LOCK_RETRY_INTERVAL_SECONDS)
        try:
            yield path
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _serialize(operation: UnresolvedOperation) -> dict:
    return {field: getattr(operation, field) for field in _FIELDS}


def _deserialize(raw: object) -> UnresolvedOperation:
    if not isinstance(raw, dict):
        raise ValueError("malformed pending-operation record")
    values = {field: raw[field] for field in _FIELDS}
    if not isinstance(values["id"], str) or not values["id"]:
        raise ValueError("malformed pending-operation record")
    return UnresolvedOperation(
        values["id"],
        values["project_id"],
        values["environment_id"],
        values["endpoint"],
        values["compose_project"],
        values["service"],
        values["action"],
        None,  # finished_at - never persisted here, see _FIELDS above
        values["route"],
        values["daemon_id"],
    )


def _read_locked(path: Path) -> dict[str, UnresolvedOperation]:
    """Fail closed: any corrupt, unreadable, or wrong-schema file raises
    rather than silently returning "nothing pending" - the same posture
    `persistence/location.py` already takes for an unreadable profile
    registry (an unreadable file cannot tell us whether a conflicting
    operation was recorded inside it, and guessing "none" would risk
    exactly the collision this mechanism exists to prevent). An absent
    file is the one legitimate "nothing pending yet" case - every
    profile's first run, before any operation is ever registered."""
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        raise RemoteError(
            "The shared cross-profile operation record could not be read. "
            "No remote mutation can be safely started until this is resolved."
        ) from None
    if not isinstance(raw, dict) or raw.get("schema_version") != PENDING_SCHEMA_VERSION:
        raise RemoteError(
            "The shared cross-profile operation record is from an "
            "unsupported version or is malformed. No remote mutation can be "
            "safely started until this is resolved."
        )
    operations = raw.get("operations")
    if not isinstance(operations, dict):
        raise RemoteError(
            "The shared cross-profile operation record is malformed. No "
            "remote mutation can be safely started until this is resolved."
        )
    try:
        return {key: _deserialize(value) for key, value in operations.items()}
    except (KeyError, TypeError, ValueError):
        raise RemoteError(
            "The shared cross-profile operation record is malformed. No "
            "remote mutation can be safely started until this is resolved."
        ) from None


def _write_locked(path: Path, operations: dict[str, UnresolvedOperation]) -> None:
    payload = {
        "schema_version": PENDING_SCHEMA_VERSION,
        "operations": {key: _serialize(value) for key, value in operations.items()},
    }
    tmp_name: str | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            dir=str(path.parent), prefix=".pending-", suffix=".tmp"
        )
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    except OSError:
        if tmp_name is not None:
            with suppress(OSError):
                os.unlink(tmp_name)
        raise RemoteError(
            "Could not durably record the pending remote operation. The "
            "mutation was not started."
        ) from None


class FileMutationGuard:
    """Concrete `application.remote.MutationGuard`: a live, mutual-
    exclusion advisory lock for one mutation's in-process lifetime, plus a
    durable, shared pending-operation record that survives process exit -
    so a crash or disconnect during an operation with a genuinely unknown
    outcome still blocks every other DevFlow profile, not merely the ones
    running at that same moment. Wired in at the composition root
    (`bootstrap.py`); every existing caller that does not pass a guard to
    `RemoteService` keeps today's in-process-only behavior unchanged
    (`NullMutationGuard`)."""

    def __init__(self, directory: Path | None = None) -> None:
        self._directory = directory

    def acquire(self) -> IO[str]:
        return open_remote_mutation_guard(self._directory)

    def release(self, handle: object) -> None:
        release_remote_mutation_guard(handle)  # type: ignore[arg-type]

    def find_conflict(self, target: RemoteTarget) -> UnresolvedOperation | None:
        with _locked_pending_file(self._directory) as path:
            for operation in _read_locked(path).values():
                if operation.conflicts_with(target):
                    return operation
        return None

    def find_conflict_for(
        self, candidate: UnresolvedOperation
    ) -> UnresolvedOperation | None:
        with _locked_pending_file(self._directory) as path:
            for operation in _read_locked(path).values():
                if operation.id != candidate.id and candidate.conflicts_with_operation(
                    operation
                ):
                    return operation
        return None

    def register(self, operation: UnresolvedOperation) -> None:
        with _locked_pending_file(self._directory) as path:
            operations = _read_locked(path)
            operations[operation.id] = operation
            _write_locked(path, operations)

    def register_if_no_conflict(
        self, candidate: UnresolvedOperation
    ) -> UnresolvedOperation | None:
        """Atomic check-and-register: a separate find_conflict() followed
        by a separate register() call has a race window between them in
        which a second process could pass its own conflict check before
        either has registered anything, letting both through. This holds
        the single read-modify-write lock across both the check and the
        write, so exactly one of two simultaneous callers can ever
        succeed. Returns the conflicting operation if the candidate was
        NOT registered, or None once it has been."""
        with _locked_pending_file(self._directory) as path:
            operations = _read_locked(path)
            for operation in operations.values():
                if operation.id != candidate.id and candidate.conflicts_with_operation(
                    operation
                ):
                    return operation
            operations[candidate.id] = candidate
            _write_locked(path, operations)
        return None

    def clear(self, operation_id: str) -> None:
        with _locked_pending_file(self._directory) as path:
            operations = _read_locked(path)
            if operation_id in operations:
                del operations[operation_id]
                _write_locked(path, operations)
