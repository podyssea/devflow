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


def test_single_application_can_open_a_data_directory(tmp_path: Path) -> None:
    with lock_data_directory(tmp_path), pytest.raises(DataDirectoryBusy):
        with lock_data_directory(tmp_path):
            pytest.fail("A second application acquired the same data directory.")
    with lock_data_directory(tmp_path):
        assert (tmp_path / "devflow.lock").exists()
