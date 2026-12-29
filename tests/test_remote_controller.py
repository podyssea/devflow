import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication
from qasync import QEventLoop

from devflow.application.remote import RemoteService
from devflow.domain.configuration import Configuration, Environment, Project, Workflow
from devflow.domain.remote import (
    ComposeSettings,
    ConnectionState,
    ContainerAction,
    Instance,
    LogSettings,
    Snapshot,
    SSHSettings,
)
from devflow.presentation.remote_controller import RemoteController


@pytest.fixture
def qt_loop(monkeypatch: pytest.MonkeyPatch) -> Iterator[QEventLoop]:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    loop = QEventLoop(app)
    asyncio.set_event_loop(loop)
    try:
        with loop:
            yield loop
    finally:
        asyncio.set_event_loop(None)


class Connection:
    identity = "fixture-host"


class Transport:
    def __init__(self) -> None:
        self.connection = Connection()
        self.connected: set[str] = set()

    def state(self, settings: SSHSettings) -> ConnectionState:
        return (
            ConnectionState.CONNECTED
            if settings.hostname in self.connected
            else ConnectionState.DISCONNECTED
        )

    async def connect(self, settings: SSHSettings):
        self.connected.add(settings.hostname)
        return self.connection

    async def disconnect(self, settings: SSHSettings) -> None:
        self.connected.discard(settings.hostname)

    async def shutdown(self) -> None:
        self.connected.clear()


class Provider:
    def __init__(self) -> None:
        self.mutations: list[tuple[str, ContainerAction, str | None]] = []
        self.started = asyncio.Event()
        self.finish = asyncio.Event()
        self.log_started = asyncio.Event()

    async def status(self, target, connection) -> Snapshot:
        return Snapshot(
            ("api",),
            (Instance("api", "api-1", "running", container_id="c1"),),
            datetime.now(UTC),
            "fixture-daemon",
        )

    async def mutate(
        self, target, connection, action, service, *, expected_daemon=None
    ) -> None:
        self.mutations.append((target.project_id, action, service))
        self.started.set()
        await self.finish.wait()

    async def logs(self, target, connection, service, consume) -> None:
        self.log_started.set()
        await asyncio.Event().wait()


class Audit:
    async def recover(self) -> list:
        return []

    async def record(self, values: tuple, **identity) -> None:
        pass

    async def acknowledge(self, receipt) -> None:
        pass


def two_client_configuration() -> tuple[
    Configuration, Project, Environment, Project, Environment
]:
    shared_ssh = {
        "hostname": "shared.example",
        "username": "fixture",
        "known_hosts": "known_hosts",
    }
    nullpoint_env = Environment(
        id="development",
        name="Development",
        sync_workflow="sync",
        ssh=SSHSettings(**shared_ssh),
        compose=ComposeSettings(
            directory="/opt/development/Nullpoint_Demo/docker",
            files=("docker-compose.yml",),
            project_name="nullpoint",
        ),
        logs=LogSettings(),
    )
    tiomarkets_env = Environment(
        id="development",
        name="Development",
        sync_workflow="sync",
        ssh=SSHSettings(**shared_ssh),
        compose=ComposeSettings(
            directory="/opt/development/Tiomarkets/docker",
            files=("docker-compose.yml",),
            project_name="tiomarkets",
        ),
        logs=LogSettings(),
    )
    nullpoint = Project(
        id="nullpoint-demo", name="Nullpoint Demo", environments=(nullpoint_env,)
    )
    tiomarkets = Project(
        id="tiomarkets", name="Tiomarkets", environments=(tiomarkets_env,)
    )
    workflow = Workflow(
        id="sync",
        name="Sync",
        step={
            "type": "local_command",
            "command": {"executable": "/bin/true"},
        },
    )
    config = Configuration(
        schema_version=1, projects=(nullpoint, tiomarkets), workflows=(workflow,)
    )
    return config, nullpoint, nullpoint_env, tiomarkets, tiomarkets_env


def test_switching_clients_cannot_redirect_a_prepared_or_confirmed_operation(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def check() -> None:
        config, nullpoint, nullpoint_env, tiomarkets, tiomarkets_env = (
            two_client_configuration()
        )
        transport, provider, audit = Transport(), Provider(), Audit()
        service = RemoteService(transport, provider, provider, audit)
        await service.initialize()
        remote = RemoteController(service, tmp_path)

        remote.select(config, nullpoint, nullpoint_env)
        nullpoint_target = remote.target
        assert nullpoint_target is not None and nullpoint_target.project_id == (
            "nullpoint-demo"
        )
        remote.refresh()
        await asyncio.sleep(0.05)
        assert remote.service.snapshots.get(nullpoint_target) is not None

        mutation = remote.prepare(ContainerAction.RESTART, "api")
        assert mutation is not None and mutation.target == nullpoint_target

        # Switch to the other client before the prepared action is started.
        remote.select(config, tiomarkets, tiomarkets_env)
        tiomarkets_target = remote.target
        assert tiomarkets_target != nullpoint_target
        assert tiomarkets_target.project_id == "tiomarkets"

        # Starting the stale, first client's mutation must be rejected, not
        # redirected onto the now-selected second client.
        remote.start(mutation)
        await asyncio.sleep(0.05)
        assert not provider.mutations
        assert not service.active

        # Likewise, acknowledging a receipt bound to the previous client must
        # be rejected while the second client is selected, and the unresolved
        # outcome must remain blocking the first client afterwards.
        remote.select(config, nullpoint, nullpoint_env)
        remote.refresh()
        await asyncio.sleep(0.05)
        second_mutation = remote.prepare(ContainerAction.RESTART, "api")
        assert second_mutation is not None
        remote.start(second_mutation)
        await asyncio.wait_for(provider.started.wait(), 2)
        remote.cancel_operation()
        async with asyncio.timeout(2):
            while service.active:
                await asyncio.sleep(0.01)
        remote.refresh()
        await asyncio.sleep(0.05)
        receipt = remote.prepare_acknowledgement()
        assert receipt is not None and receipt.target == nullpoint_target

        remote.select(config, tiomarkets, tiomarkets_env)
        remote.acknowledge(receipt)
        await asyncio.sleep(0.05)

        remote.select(config, nullpoint, nullpoint_env)
        assert remote.service.unresolved(nullpoint_target) is not None

        await service.shutdown()

    qt_loop.run_until_complete(check())


def test_switching_clients_clears_logs_and_rejects_late_records(
    qt_loop: QEventLoop, tmp_path: Path
) -> None:
    async def check() -> None:
        config, nullpoint, nullpoint_env, tiomarkets, tiomarkets_env = (
            two_client_configuration()
        )
        transport, provider, audit = Transport(), Provider(), Audit()
        service = RemoteService(transport, provider, provider, audit)
        await service.initialize()
        remote = RemoteController(service, tmp_path)

        remote.select(config, nullpoint, nullpoint_env)
        remote.refresh()
        await asyncio.sleep(0.05)
        remote.start_logs()
        await asyncio.wait_for(provider.log_started.wait(), 2)
        first_subscription = remote.log
        assert first_subscription is not None and first_subscription.active

        # Switching the selected client must stop and discard the previous
        # client's log stream rather than let it keep publishing.
        remote.select(config, tiomarkets, tiomarkets_env)
        assert remote.log is None
        assert first_subscription.accepting is False
        from devflow.domain.remote import LogRecord

        first_subscription.append(LogRecord("api", "late line after switch"))
        assert not first_subscription.buffer.records

        await service.shutdown()

    qt_loop.run_until_complete(check())
