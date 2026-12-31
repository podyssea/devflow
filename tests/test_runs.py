import asyncio
from datetime import UTC, datetime
from pathlib import Path

import pytest

from devflow.application.sync import SyncError, SyncService
from devflow.domain.configuration import LocalCommand
from devflow.domain.runs import Run, RunStatus
from devflow.integrations.contracts import (
    CommandResult,
    CommandStatus,
    OutputSink,
    OutputStream,
)
from devflow.persistence.configuration import YamlConfiguration
from devflow.persistence.history import SQLiteRunHistory
from devflow.persistence.location import DataDirectoryBusy, lock_data_directory
from devflow.workflows.local_sync import LocalSyncWorkflow

EXAMPLE = Path(__file__).parents[1] / "examples" / "config.example.yaml"


def test_run_state_transitions() -> None:
    now = datetime.now(UTC)
    queued = Run("run", "project", "env", "workflow", now)
    with pytest.raises(ValueError, match="queued run to succeeded"):
        queued.transition(RunStatus.SUCCEEDED, now)

    running = queued.transition(RunStatus.RUNNING, now)
    assert running.started_at == now and running.completed_at is None
    finished = running.transition(RunStatus.FAILED, now, exit_code=7)
    assert finished.completed_at == now
    assert finished.started_at == now
    assert finished.exit_code == 7
    with pytest.raises(ValueError, match="failed run to running"):
        finished.transition(RunStatus.RUNNING, now)


def test_sqlite_persists_terminal_runs_and_recovers_active_rows(tmp_path: Path) -> None:
    async def verify() -> None:
        path = tmp_path / "history.sqlite3"
        history = SQLiteRunHistory(path)
        await history.initialize()
        now = datetime.now(UTC)
        interrupted = Run("interrupted", "sample", "preview", "deploy", now)
        queued = Run("queued", "sample", "another", "deploy", now)
        completed = Run("completed", "sample", "staging", "deploy", now)
        for run in (interrupted, queued, completed):
            await history.create(run)
        await history.update(
            interrupted.transition(RunStatus.RUNNING, now), previous=RunStatus.QUEUED
        )
        running = completed.transition(RunStatus.RUNNING, now)
        await history.update(running, previous=RunStatus.QUEUED)
        terminal = running.transition(RunStatus.SUCCEEDED, now, exit_code=0)
        await history.update(terminal, previous=RunStatus.RUNNING)

        reopened = SQLiteRunHistory(path)
        await reopened.initialize()
        rows = {run.id: run for run in await reopened.recent()}
        assert rows["completed"] == terminal
        for key in ("queued", "interrupted"):
            assert rows[key].status is RunStatus.INTERRUPTED
            assert rows[key].completed_at is not None
            assert rows[key].diagnostic and "before recording" in rows[key].diagnostic
        assert rows["queued"].started_at is None
        assert rows["interrupted"].started_at == now

    asyncio.run(verify())


class ControlledExecutor:
    def __init__(self) -> None:
        self.running = asyncio.Event()
        self.finished = asyncio.Event()

    async def execute(
        self,
        command: LocalCommand,
        *,
        directory: Path,
        cancel: asyncio.Event,
        output: OutputSink,
    ) -> CommandResult:
        output(OutputStream.STDOUT, "live-only marker\n")
        self.running.set()
        await cancel.wait()
        self.finished.set()
        return CommandResult(CommandStatus.CANCELLED)


def test_service_prevents_duplicate_runs_and_does_not_store_output(
    tmp_path: Path,
) -> None:
    async def verify() -> None:
        config_path = tmp_path / "config.yaml"
        config_path.write_text(EXAMPLE.read_text())
        history = SQLiteRunHistory(tmp_path / "history.sqlite3")
        adapter = ControlledExecutor()
        service = SyncService(
            YamlConfiguration(config_path), history, LocalSyncWorkflow(adapter)
        )
        await service.initialize_history()
        await service.load_configuration()
        target = service.target("studio", "sandbox")
        active = service.start_sync(target)
        with pytest.raises(SyncError, match="already active"):
            service.start_sync(target)

        await asyncio.wait_for(adapter.running.wait(), timeout=2)
        assert (await history.recent())[0].status is RunStatus.RUNNING
        await service.shutdown()
        assert adapter.finished.is_set()
        assert (await active.wait()).status is RunStatus.CANCELLED
        assert active.output.text() == "live-only marker\n"
        assert b"live-only marker" not in history.path.read_bytes()

    asyncio.run(verify())


def test_service_requires_confirmation_and_records_queued_cancellation(
    tmp_path: Path,
) -> None:
    async def verify() -> None:
        config_path = tmp_path / "config.yaml"
        contents = EXAMPLE.read_text().replace(
            "name: Simulate sync", "name: Simulate sync\n    destructive: true", 1
        )
        config_path.write_text(contents)
        history = SQLiteRunHistory(tmp_path / "history.sqlite3")
        executor = ControlledExecutor()
        service = SyncService(
            YamlConfiguration(config_path), history, LocalSyncWorkflow(executor)
        )
        await service.initialize_history()
        await service.load_configuration()
        target = service.target("studio", "sandbox")
        with pytest.raises(SyncError, match="Confirm"):
            service.start_sync(target)

        handle = service.start_sync(target, confirmed=True)
        handle.cancel()
        run = await handle.wait()
        assert run.status is RunStatus.CANCELLED
        assert run.started_at is None
        assert not executor.running.is_set()
        assert await service.recent_runs() == [run]

    asyncio.run(verify())


def test_inactive_workflow_is_rejected_without_creating_a_run_or_subprocess(
    tmp_path: Path,
) -> None:
    async def verify() -> None:
        config_path = tmp_path / "config.yaml"
        contents = EXAMPLE.read_text().replace(
            "name: Simulate sync\n    active: true",
            "name: Simulate sync\n    active: false",
            1,
        )
        config_path.write_text(contents)
        history = SQLiteRunHistory(tmp_path / "history.sqlite3")
        executor = ControlledExecutor()
        service = SyncService(
            YamlConfiguration(config_path), history, LocalSyncWorkflow(executor)
        )
        await service.initialize_history()
        await service.load_configuration()
        target = service.target("studio", "sandbox")
        assert target.workflow.active is False

        with pytest.raises(SyncError, match="not activated"):
            service.start_sync(target)

        # Calling the service directly (bypassing any UI layer) is rejected
        # the same way, and nothing was ever dispatched.
        assert not executor.running.is_set()
        assert await service.recent_runs() == []

    asyncio.run(verify())


def test_activation_check_takes_priority_over_destructive_confirmation(
    tmp_path: Path,
) -> None:
    async def verify() -> None:
        config_path = tmp_path / "config.yaml"
        contents = EXAMPLE.read_text().replace(
            "name: Simulate sync\n    active: true",
            "name: Simulate sync\n    active: false\n    destructive: true",
            1,
        )
        config_path.write_text(contents)
        history = SQLiteRunHistory(tmp_path / "history.sqlite3")
        service = SyncService(
            YamlConfiguration(config_path),
            history,
            LocalSyncWorkflow(ControlledExecutor()),
        )
        await service.initialize_history()
        await service.load_configuration()
        target = service.target("studio", "sandbox")

        # Activation is independent of, and checked before, destructive
        # confirmation: an inactive workflow is rejected even when confirmed.
        with pytest.raises(SyncError, match="not activated"):
            service.start_sync(target, confirmed=True)

    asyncio.run(verify())


def test_history_remains_readable_after_a_workflow_is_deactivated(
    tmp_path: Path,
) -> None:
    async def verify() -> None:
        config_path = tmp_path / "config.yaml"
        config_path.write_text(EXAMPLE.read_text())
        history = SQLiteRunHistory(tmp_path / "history.sqlite3")
        executor = ControlledExecutor()
        service = SyncService(
            YamlConfiguration(config_path), history, LocalSyncWorkflow(executor)
        )
        await service.initialize_history()
        await service.load_configuration()
        handle = service.start_sync(service.target("studio", "sandbox"))
        await asyncio.wait_for(executor.running.wait(), timeout=2)
        handle.cancel()
        await handle.wait()

        config_path.write_text(
            EXAMPLE.read_text().replace(
                "name: Simulate sync\n    active: true",
                "name: Simulate sync\n    active: false",
                1,
            )
        )
        await service.load_configuration()
        with pytest.raises(SyncError, match="not activated"):
            service.start_sync(service.target("studio", "sandbox"))

        # Prior history, recorded while the workflow was active, stays intact
        # and readable after deactivation.
        assert len(await service.recent_runs()) == 1

    asyncio.run(verify())


# ---- sync extended into the shared cross-profile guard (Stage F follow-up) ---


class RunningThenCancelledExecutor:
    """Unlike ControlledExecutor, this reaches CommandStatus.CANCELLED only
    after the subprocess has genuinely been reported as running - models a
    destructive workflow that is cancelled *during* its remote-affecting
    step, not before it ever launched."""

    def __init__(self) -> None:
        self.running = asyncio.Event()

    async def execute(self, command, *, directory, cancel, output) -> CommandResult:
        output(OutputStream.STDOUT, "syncing…\n")
        self.running.set()
        await cancel.wait()
        return CommandResult(CommandStatus.CANCELLED)


class TimingOutExecutor:
    """A fake `LocalCommandExecutor` that reports TIMED_OUT directly - the
    real timeout enforcement (process-group signal after
    `command.timeout_seconds`) lives in `AsyncLocalCommand` itself, not in
    the protocol contract, so this double only needs to produce the
    status `LocalSyncWorkflow.execute()` reacts to."""

    async def execute(self, command, *, directory, cancel, output) -> CommandResult:
        output(OutputStream.STDOUT, "syncing…\n")
        return CommandResult(
            CommandStatus.TIMED_OUT,
            diagnostic=f"Command timed out after {command.timeout_seconds:g} seconds.",
        )


def _destructive_config(tmp_path: Path) -> Path:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        EXAMPLE.read_text().replace(
            "name: Simulate sync\n    active: true",
            "name: Simulate sync\n    active: true\n    destructive: true",
            1,
        )
    )
    return config_path


def test_destructive_sync_cancelled_while_running_becomes_uncertain(
    tmp_path: Path,
) -> None:
    """DevFlow terminating an already-running destructive sync does not
    guarantee its remote effect (e.g. an in-flight rsync) also stopped -
    this must be recorded as UNCERTAIN, not a clean CANCELLED, and must
    keep blocking a repeat sync for the same target until acknowledged."""
    from devflow.persistence.cross_profile_guard import FileMutationGuard

    async def verify() -> None:
        history = SQLiteRunHistory(tmp_path / "history.sqlite3")
        executor = RunningThenCancelledExecutor()
        guard = FileMutationGuard(tmp_path / "shared-guard")
        service = SyncService(
            YamlConfiguration(_destructive_config(tmp_path)),
            history,
            LocalSyncWorkflow(executor),
            guard,
        )
        await service.initialize_history()
        await service.load_configuration()
        target = service.target("studio", "sandbox")

        handle = service.start_sync(target, confirmed=True)
        await asyncio.wait_for(executor.running.wait(), timeout=2)
        handle.cancel()
        run = await handle.wait()
        assert run.status is RunStatus.UNCERTAIN

        # Blocks a repeat sync for the same target until acknowledged -
        # persistent protection, not merely in-memory for this process.
        with pytest.raises(SyncError, match="uncertain outcome"):
            service.start_sync(target, confirmed=True)

        pending = service.prepare_sync_acknowledgement("studio", "sandbox")
        assert pending is not None and pending.id == run.id
        await service.acknowledge_uncertain_sync(pending)

        # Acknowledging clears the guard, but the history record itself
        # permanently still shows uncertain - acknowledging never
        # rewrites what actually happened.
        assert (await service.recent_runs())[0].status is RunStatus.UNCERTAIN
        handle2 = service.start_sync(target, confirmed=True)
        handle2.cancel()
        await handle2.wait()

    asyncio.run(verify())


def test_uncertain_sync_protection_is_restored_after_a_restart(
    tmp_path: Path,
) -> None:
    """`_uncertain` is in-memory only, so a fresh `SyncService` (modelling
    DevFlow relaunching) starts with it empty. Durable protection must
    not depend on that dict surviving - the Dashboard's warning and
    Acknowledge action must reappear from history + the guard's still-
    registered record, not merely the block itself."""
    from devflow.persistence.cross_profile_guard import FileMutationGuard

    async def verify() -> None:
        history_path = tmp_path / "history.sqlite3"
        guard_dir = tmp_path / "shared-guard"
        config_path = _destructive_config(tmp_path)

        executor = RunningThenCancelledExecutor()
        first = SyncService(
            YamlConfiguration(config_path),
            SQLiteRunHistory(history_path),
            LocalSyncWorkflow(executor),
            FileMutationGuard(guard_dir),
        )
        await first.initialize_history()
        await first.load_configuration()
        target = first.target("studio", "sandbox")
        handle = first.start_sync(target, confirmed=True)
        await asyncio.wait_for(executor.running.wait(), timeout=2)
        handle.cancel()
        run = await handle.wait()
        assert run.status is RunStatus.UNCERTAIN

        # A brand new instance, sharing only the durable history and
        # guard directory - nothing in `first` is reused.
        second = SyncService(
            YamlConfiguration(config_path),
            SQLiteRunHistory(history_path),
            LocalSyncWorkflow(RunningThenCancelledExecutor()),
            FileMutationGuard(guard_dir),
        )
        await second.initialize_history()
        await second.load_configuration()

        restored = second.prepare_sync_acknowledgement("studio", "sandbox")
        assert restored is not None and restored.id == run.id
        with pytest.raises(SyncError, match="uncertain outcome"):
            second.start_sync(second.target("studio", "sandbox"), confirmed=True)

        await second.acknowledge_uncertain_sync(restored)
        assert second.prepare_sync_acknowledgement("studio", "sandbox") is None

        # A third instance, after acknowledgement - must NOT be
        # resurrected just because history still shows UNCERTAIN
        # forever by design.
        third = SyncService(
            YamlConfiguration(config_path),
            SQLiteRunHistory(history_path),
            LocalSyncWorkflow(RunningThenCancelledExecutor()),
            FileMutationGuard(guard_dir),
        )
        await third.initialize_history()
        await third.load_configuration()
        assert third.prepare_sync_acknowledgement("studio", "sandbox") is None
        handle3 = third.start_sync(third.target("studio", "sandbox"), confirmed=True)
        handle3.cancel()
        await handle3.wait()

    asyncio.run(verify())


def test_destructive_sync_timeout_becomes_uncertain(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        EXAMPLE.read_text().replace(
            "name: Simulate timeout\n    active: true",
            "name: Simulate timeout\n    active: true\n    destructive: true",
            1,
        )
    )

    async def verify() -> None:
        history = SQLiteRunHistory(tmp_path / "history.sqlite3")
        service = SyncService(
            YamlConfiguration(config_path),
            history,
            LocalSyncWorkflow(TimingOutExecutor()),
        )
        await service.initialize_history()
        await service.load_configuration()
        target = service.target("studio", "timeout")
        handle = service.start_sync(target, confirmed=True)
        run = await handle.wait()
        assert run.status is RunStatus.UNCERTAIN

    asyncio.run(verify())


def test_destructive_sync_nonzero_exit_becomes_uncertain_not_failed(
    tmp_path: Path,
) -> None:
    """A nonzero exit from a destructive, multi-step script (dry-run,
    validation, build, then the real remote-affecting command) cannot be
    assumed to mean "nothing happened" - the failing step could be the
    last one, after partial remote changes were already applied. This
    must be recorded as UNCERTAIN, requiring acknowledgement, not a
    clean, unblocking FAILED."""

    class NonZeroExitExecutor:
        async def execute(self, command, *, directory, cancel, output):
            output(OutputStream.STDOUT, "partially synced, then failed\n")
            return CommandResult(CommandStatus.EXITED, exit_code=7)

    async def verify() -> None:
        config_path = _destructive_config(tmp_path)
        history = SQLiteRunHistory(tmp_path / "history.sqlite3")
        service = SyncService(
            YamlConfiguration(config_path),
            history,
            LocalSyncWorkflow(NonZeroExitExecutor()),
        )
        await service.initialize_history()
        await service.load_configuration()
        target = service.target("studio", "sandbox")

        handle = service.start_sync(target, confirmed=True)
        run = await handle.wait()
        assert run.status is RunStatus.UNCERTAIN
        assert run.exit_code == 7
        assert "may have already been applied" in run.diagnostic

        with pytest.raises(SyncError, match="uncertain outcome"):
            service.start_sync(target, confirmed=True)

    asyncio.run(verify())


def test_non_destructive_nonzero_exit_stays_a_clean_failure(tmp_path: Path) -> None:
    """The control case: a non-destructive workflow's nonzero exit keeps
    today's existing, unblocking FAILED behaviour unchanged."""

    class NonZeroExitExecutor:
        async def execute(self, command, *, directory, cancel, output):
            return CommandResult(CommandStatus.EXITED, exit_code=3)

    async def verify() -> None:
        config_path = tmp_path / "config.yaml"
        config_path.write_text(EXAMPLE.read_text())
        history = SQLiteRunHistory(tmp_path / "history.sqlite3")
        service = SyncService(
            YamlConfiguration(config_path),
            history,
            LocalSyncWorkflow(NonZeroExitExecutor()),
        )
        await service.initialize_history()
        await service.load_configuration()
        target = service.target("studio", "sandbox")

        handle = service.start_sync(target)
        run = await handle.wait()
        assert run.status is RunStatus.FAILED
        # Not blocked afterward - a clean FAILED needs no acknowledgement.
        handle2 = service.start_sync(target)
        await handle2.wait()

    asyncio.run(verify())


def test_non_destructive_sync_cancellation_stays_cancelled_not_uncertain(
    tmp_path: Path,
) -> None:
    """The control case: a non-destructive workflow's cancellation keeps
    today's existing CANCELLED behaviour unchanged - UNCERTAIN only ever
    applies to a destructive workflow."""

    async def verify() -> None:
        config_path = tmp_path / "config.yaml"
        config_path.write_text(EXAMPLE.read_text())
        history = SQLiteRunHistory(tmp_path / "history.sqlite3")
        executor = RunningThenCancelledExecutor()
        service = SyncService(
            YamlConfiguration(config_path), history, LocalSyncWorkflow(executor)
        )
        await service.initialize_history()
        await service.load_configuration()
        target = service.target("studio", "sandbox")
        assert target.workflow.destructive is False

        handle = service.start_sync(target)
        await asyncio.wait_for(executor.running.wait(), timeout=2)
        handle.cancel()
        run = await handle.wait()
        assert run.status is RunStatus.CANCELLED

        # Not blocked afterward - CANCELLED needs no acknowledgement.
        handle2 = service.start_sync(target)
        handle2.cancel()
        await handle2.wait()

    asyncio.run(verify())


def test_sync_fails_closed_if_guard_registration_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Persist pending-operation protection before dispatch; fail closed
    if it cannot be durably recorded - no subprocess is ever launched."""

    async def verify() -> None:
        config_path = tmp_path / "config.yaml"
        config_path.write_text(EXAMPLE.read_text())
        history = SQLiteRunHistory(tmp_path / "history.sqlite3")
        executor = ControlledExecutor()

        class FailingGuard:
            def find_conflict_for(self, candidate):
                return None

            def register_if_no_conflict(self, candidate):
                from devflow.integrations.remote_contracts import RemoteError

                raise RemoteError("disk full (synthetic)")

            def clear(self, operation_id):
                pass

        service = SyncService(
            YamlConfiguration(config_path),
            history,
            LocalSyncWorkflow(executor),
            FailingGuard(),
        )
        await service.initialize_history()
        await service.load_configuration()
        target = service.target("studio", "sandbox")

        with pytest.raises(SyncError, match="disk full"):
            service.start_sync(target)
        assert not executor.running.is_set()
        assert await service.recent_runs() == []

    asyncio.run(verify())


def test_sync_does_not_block_merely_because_it_has_run_before(tmp_path: Path) -> None:
    """A clean, resolved prior sync (not uncertain) never blocks the next
    one - the guard only ever protects a genuinely pending/uncertain
    operation, never "a client is running" in the ordinary sense."""

    async def verify() -> None:
        from devflow.persistence.cross_profile_guard import FileMutationGuard

        config_path = tmp_path / "config.yaml"
        config_path.write_text(EXAMPLE.read_text())
        history = SQLiteRunHistory(tmp_path / "history.sqlite3")
        guard = FileMutationGuard(tmp_path / "shared-guard")
        service = SyncService(
            YamlConfiguration(config_path),
            history,
            LocalSyncWorkflow(ControlledExecutor()),
            guard,
        )
        await service.initialize_history()
        await service.load_configuration()
        target = service.target("studio", "sandbox")

        handle = service.start_sync(target)
        handle.cancel()
        await handle.wait()

        # A second, independent sync for the same target proceeds freely.
        handle2 = service.start_sync(target)
        handle2.cancel()
        await handle2.wait()

    asyncio.run(verify())


def test_sync_conflicts_with_a_pending_remote_mutation_for_the_same_client(
    tmp_path: Path,
) -> None:
    """Prevent concurrent sync and conflicting Docker lifecycle operations
    - a remote mutation currently in flight (or with a genuinely unknown
    outcome) for the SAME client must block a sync for that same client,
    sharing the identical durable guard. Does not require sync's own
    environment to have ssh/compose configured - project/environment
    identity alone is enough to recognise this is the same client."""
    from devflow.domain.remote import UnresolvedOperation
    from devflow.persistence.cross_profile_guard import FileMutationGuard

    async def verify() -> None:
        guard_dir = tmp_path / "shared-guard"
        config_path = tmp_path / "config.yaml"
        config_path.write_text(EXAMPLE.read_text())
        history = SQLiteRunHistory(tmp_path / "history.sqlite3")
        sync_guard = FileMutationGuard(guard_dir)
        sync_service = SyncService(
            YamlConfiguration(config_path),
            history,
            LocalSyncWorkflow(ControlledExecutor()),
            sync_guard,
        )
        await sync_service.initialize_history()
        await sync_service.load_configuration()
        sync_target = sync_service.target("studio", "sandbox")

        # A remote mutation for the identical (project_id, environment_id)
        # - "studio"/"sandbox" - is registered as pending directly against
        # the shared guard (standing in for a real RemoteService dispatch,
        # which is exercised in full in test_remote_operations.py).
        pending_remote = UnresolvedOperation(
            "remote-op-1",
            "studio",
            "sandbox",
            "fixture@remote.example:22",
            "studio",
            None,
            "restart",
            None,
            None,
            None,
        )
        remote_guard = FileMutationGuard(guard_dir)
        remote_guard.register(pending_remote)

        with pytest.raises(SyncError, match="conflicts with this sync"):
            sync_service.start_sync(sync_target)

    asyncio.run(verify())


def test_cross_profile_sync_conflict_via_the_shared_durable_guard(
    tmp_path: Path,
) -> None:
    """A sync left uncertain in one profile continues to block a
    conflicting sync in a second, independent SyncService sharing only
    the guard directory - the same cross-profile durability Stage F
    already established for remote mutations, now covering sync too."""
    from devflow.persistence.cross_profile_guard import FileMutationGuard

    async def verify() -> None:
        guard_dir = tmp_path / "shared-guard"
        config_path = tmp_path / "config.yaml"
        config_path.write_text(
            EXAMPLE.read_text().replace(
                "name: Simulate sync\n    active: true",
                "name: Simulate sync\n    active: true\n    destructive: true",
                1,
            )
        )
        history_a = SQLiteRunHistory(tmp_path / "history-a.sqlite3")
        executor_a = RunningThenCancelledExecutor()
        service_a = SyncService(
            YamlConfiguration(config_path),
            history_a,
            LocalSyncWorkflow(executor_a),
            FileMutationGuard(guard_dir),
        )
        await service_a.initialize_history()
        await service_a.load_configuration()
        target_a = service_a.target("studio", "sandbox")
        handle = service_a.start_sync(target_a, confirmed=True)
        await asyncio.wait_for(executor_a.running.wait(), timeout=2)
        handle.cancel()
        run = await handle.wait()
        assert run.status is RunStatus.UNCERTAIN

        # A second, independent profile - its own config/history, same
        # shared guard directory only - sees the conflict.
        history_b = SQLiteRunHistory(tmp_path / "history-b.sqlite3")
        service_b = SyncService(
            YamlConfiguration(config_path),
            history_b,
            LocalSyncWorkflow(ControlledExecutor()),
            FileMutationGuard(guard_dir),
        )
        await service_b.initialize_history()
        await service_b.load_configuration()
        target_b = service_b.target("studio", "sandbox")
        # service_b has no local record of service_a's uncertain run (a
        # different profile, a different in-memory process) - it is the
        # shared durable guard, not local state, that catches this.
        with pytest.raises(SyncError, match="conflicts with this sync"):
            service_b.start_sync(target_b, confirmed=True)

    asyncio.run(verify())


def test_single_application_can_open_a_data_directory(tmp_path: Path) -> None:
    with lock_data_directory(tmp_path), pytest.raises(DataDirectoryBusy):
        with lock_data_directory(tmp_path):
            pytest.fail("A second application acquired the same data directory.")
    with lock_data_directory(tmp_path):
        assert (tmp_path / "devflow.lock").exists()
