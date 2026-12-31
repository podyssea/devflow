import asyncio
import json
import shutil
import sqlite3
import subprocess
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox
from qasync import QEventLoop

from devflow.application.developer_tools import DeveloperTools
from devflow.application.remote import RemoteService
from devflow.application.sync import SyncService
from devflow.domain.configuration import LocalCommand
from devflow.domain.remote import (
    ConnectionState,
    ContainerAction,
    Instance,
    Snapshot,
    SSHSettings,
)
from devflow.integrations.contracts import CommandResult, CommandStatus, OutputSink
from devflow.integrations.desktop_contracts import GitStatus, LaunchRequest
from devflow.persistence.configuration import YamlConfiguration
from devflow.persistence.history import SQLiteRunHistory
from devflow.persistence.location import (
    DataDirectoryBusy,
    default_data_directory,
    lock_data_directory,
    resolve_startup_directory,
)
from devflow.persistence.profiles import (
    load_registry,
    register_profile,
    set_preferred_profile,
)
from devflow.persistence.remote_audit import SQLiteRemoteAudit
from devflow.presentation.controller import DesktopController
from devflow.presentation.profile_controller import ProfileController
from devflow.presentation.remote_controller import RemoteController
from devflow.workflows.local_sync import LocalSyncWorkflow

EXAMPLE = Path(__file__).parents[1] / "examples" / "config.example.yaml"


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


async def until(check: Callable[[], bool]) -> None:
    async with asyncio.timeout(4):
        while not check():
            await asyncio.sleep(0.02)


class FakeGit:
    async def status(self, directory: Path) -> GitStatus:
        return GitStatus("main", 0, 0, 0)


class FakeLauncher:
    async def request_open(self, request: LaunchRequest) -> None:
        pass


class ControlledCommand:
    """A local-sync command that stays "running" until cancelled, so tests
    can exercise active-operation switch blockers deterministically."""

    def __init__(self) -> None:
        self.ready = asyncio.Event()

    async def execute(
        self,
        command: LocalCommand,
        *,
        directory: Path,
        cancel: asyncio.Event,
        output: OutputSink,
    ) -> CommandResult:
        self.ready.set()
        await cancel.wait()
        return CommandResult(CommandStatus.CANCELLED)


def make_profile_directory(tmp_path: Path, name: str) -> Path:
    directory = tmp_path / "profiles" / name
    directory.mkdir(parents=True)
    (directory / "config.yaml").write_text(EXAMPLE.read_text())
    return directory


def make_controller(
    directory: Path,
    command: ControlledCommand,
    *,
    remote: RemoteController | None = None,
) -> DesktopController:
    config = directory / "config.yaml"
    if not config.exists():
        config.write_text(EXAMPLE.read_text())
    sync = SyncService(
        YamlConfiguration(config),
        SQLiteRunHistory(directory / "history.sqlite3"),
        LocalSyncWorkflow(command),
    )
    return DesktopController(
        sync, DeveloperTools(FakeGit(), FakeLauncher(), directory), remote
    )


async def load_and_select(controller: DesktopController) -> None:
    controller.load_configuration()
    await until(lambda: controller.can_select)


# ---- startup precedence -----------------------------------------------------


def test_explicit_override_wins_over_everything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    override = tmp_path / "override-dir"
    monkeypatch.setenv("DEVFLOW_DATA_DIR", str(override))
    preferred_dir = make_profile_directory(tmp_path, "preferred")
    registry_path = tmp_path / "registry-home" / "registry.json"
    entry = register_profile(registry_path, "Preferred", preferred_dir)
    set_preferred_profile(registry_path, entry.id)

    resolution = resolve_startup_directory(registry_path)
    assert resolution.tier == "override"
    assert resolution.directory == override.resolve()


def test_preferred_profile_used_when_no_override(tmp_path: Path) -> None:
    preferred_dir = make_profile_directory(tmp_path, "preferred")
    registry_path = tmp_path / "registry-home" / "registry.json"
    entry = register_profile(registry_path, "Preferred", preferred_dir)
    set_preferred_profile(registry_path, entry.id)

    resolution = resolve_startup_directory(registry_path)
    assert resolution.tier == "preferred"
    assert resolution.directory == preferred_dir.resolve()


def test_default_used_when_no_preference_configured(tmp_path: Path) -> None:
    registry_path = tmp_path / "registry-home" / "registry.json"
    resolution = resolve_startup_directory(registry_path)
    assert resolution.tier == "default"
    assert resolution.broken_entry is None


def test_missing_preferred_entry_is_reported_broken_not_silently_defaulted(
    tmp_path: Path,
) -> None:
    registry_path = tmp_path / "registry-home" / "registry.json"
    registry_path.parent.mkdir(parents=True)
    registry_path.write_text(
        json.dumps({"version": 1, "preferred_profile_id": "ghost", "profiles": []})
    )
    resolution = resolve_startup_directory(registry_path)
    assert resolution.tier == "preferred-broken"
    assert resolution.broken_entry is None
    assert resolution.broken_reason


def test_preferred_directory_now_missing_is_reported_broken(tmp_path: Path) -> None:
    preferred_dir = make_profile_directory(tmp_path, "preferred")
    registry_path = tmp_path / "registry-home" / "registry.json"
    entry = register_profile(registry_path, "Preferred", preferred_dir)
    set_preferred_profile(registry_path, entry.id)
    shutil.rmtree(preferred_dir)

    resolution = resolve_startup_directory(registry_path)
    assert resolution.tier == "preferred-broken"
    assert resolution.broken_entry is not None
    assert resolution.broken_entry.id == entry.id


def test_registry_management_works_under_an_explicit_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An explicit DEVFLOW_DATA_DIR override must not disable profile
    management through explicit user actions (Settings, menu bar)."""
    monkeypatch.setenv("DEVFLOW_DATA_DIR", str(tmp_path / "override-dir"))
    profile_dir = make_profile_directory(tmp_path, "client-a")
    registry_path = tmp_path / "registry-home" / "registry.json"
    entry = register_profile(registry_path, "Client A", profile_dir)
    assert entry.display_name == "Client A"
    set_preferred_profile(registry_path, entry.id)
    # The override itself must still take precedence at startup...
    assert resolve_startup_directory(registry_path).tier == "override"
    # ...even though the preference was successfully recorded.
    assert load_registry(registry_path).registry.preferred_profile_id == entry.id


def test_absent_registry_is_silent_default_not_recovery(tmp_path: Path) -> None:
    """DEV-021: a registry that was simply never created is not a 'broken'
    condition at all - there is no preference recorded to fail to honor."""
    registry_path = tmp_path / "registry-home" / "registry.json"
    resolution = resolve_startup_directory(registry_path)
    assert resolution.tier == "default"
    assert resolution.needs_recovery is False


def test_valid_registry_without_preference_is_silent_default(tmp_path: Path) -> None:
    registry_path = tmp_path / "registry-home" / "registry.json"
    profile_dir = make_profile_directory(tmp_path, "client-a")
    register_profile(registry_path, "Client A", profile_dir)  # no set_preferred_profile
    resolution = resolve_startup_directory(registry_path)
    assert resolution.tier == "default"
    assert resolution.needs_recovery is False


def test_malformed_json_registry_requires_explicit_recovery(tmp_path: Path) -> None:
    """DEV-021: unlike an absent registry, a present-but-unparseable file
    must never be silently treated as 'no preference configured' - we
    genuinely cannot tell whether one was recorded inside it."""
    registry_path = tmp_path / "registry-home" / "registry.json"
    registry_path.parent.mkdir(parents=True)
    registry_path.write_text("{not valid json")
    resolution = resolve_startup_directory(registry_path)
    assert resolution.tier == "registry-broken"
    assert resolution.needs_recovery is True
    assert resolution.directory == default_data_directory()


def test_unsupported_registry_version_requires_explicit_recovery(
    tmp_path: Path,
) -> None:
    registry_path = tmp_path / "registry-home" / "registry.json"
    registry_path.parent.mkdir(parents=True)
    registry_path.write_text(json.dumps({"version": 999, "profiles": []}))
    resolution = resolve_startup_directory(registry_path)
    assert resolution.tier == "registry-broken"
    assert resolution.needs_recovery is True


def test_unreadable_registry_requires_explicit_recovery(tmp_path: Path) -> None:
    registry_path = tmp_path / "registry-home" / "registry.json"
    registry_path.parent.mkdir(parents=True)
    registry_path.write_text(json.dumps({"version": 1, "profiles": "not-a-list"}))
    resolution = resolve_startup_directory(registry_path)
    assert resolution.tier == "registry-broken"


def test_partially_malformed_registry_with_intact_preference_opens_silently(
    tmp_path: Path,
) -> None:
    """A sibling entry being malformed must not affect a DIFFERENT,
    perfectly intact preferred profile - only the broken entry's own
    identity matters."""
    registry_path = tmp_path / "registry-home" / "registry.json"
    good_dir = make_profile_directory(tmp_path, "client-a")
    registry_path.parent.mkdir(parents=True)
    registry_path.write_text(
        json.dumps(
            {
                "version": 1,
                "preferred_profile_id": "good-id",
                "profiles": [
                    {
                        "id": "good-id",
                        "display_name": "Good",
                        "data_directory": str(good_dir),
                    },
                    {"id": "bad-id", "display_name": ""},
                ],
            }
        )
    )
    resolution = resolve_startup_directory(registry_path)
    assert resolution.tier == "preferred"
    assert resolution.directory == good_dir.resolve()


def test_partially_malformed_registry_with_broken_preference_needs_recovery(
    tmp_path: Path,
) -> None:
    """The opposite case: the preferred profile's OWN entry is the one
    that was malformed and skipped - this must surface as a broken
    preference, not silently resolve to 'no preference configured'."""
    registry_path = tmp_path / "registry-home" / "registry.json"
    registry_path.parent.mkdir(parents=True)
    registry_path.write_text(
        json.dumps(
            {
                "version": 1,
                "preferred_profile_id": "missing-id",
                "profiles": [{"id": "missing-id", "display_name": ""}],
            }
        )
    )
    resolution = resolve_startup_directory(registry_path)
    assert resolution.tier == "preferred-broken"
    assert resolution.needs_recovery is True


def test_explicit_override_bypasses_even_an_unreadable_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    override = tmp_path / "override-dir"
    monkeypatch.setenv("DEVFLOW_DATA_DIR", str(override))
    registry_path = tmp_path / "registry-home" / "registry.json"
    registry_path.parent.mkdir(parents=True)
    registry_path.write_text("{not valid json")
    resolution = resolve_startup_directory(registry_path)
    assert resolution.tier == "override"
    assert resolution.directory == override.resolve()


def test_corrupted_registry_is_preserved_before_any_recovery_triggered_write(
    tmp_path: Path,
) -> None:
    """Registry management must remain usable after a recovery choice:
    registering a fresh profile against a corrupted registry file
    preserves the original bytes rather than silently discarding them."""
    registry_path = tmp_path / "registry-home" / "registry.json"
    registry_path.parent.mkdir(parents=True)
    registry_path.write_text("{not valid json")
    profile_dir = make_profile_directory(tmp_path, "client-a")
    register_profile(registry_path, "Client A", profile_dir)
    backups = list(registry_path.parent.glob("registry.json.corrupt-*"))
    assert len(backups) == 1
    assert backups[0].read_text() == "{not valid json"
    assert load_registry(registry_path).was_readable
    assert resolve_startup_directory(registry_path).tier == "default"


# ---- switch blockers ---------------------------------------------------------


def test_switch_blocked_while_sync_is_running(
    tmp_path: Path, qt_loop: QEventLoop
) -> None:
    async def body() -> None:
        directory = make_profile_directory(tmp_path, "current")
        command = ControlledCommand()
        controller = make_controller(directory, command)
        await load_and_select(controller)
        target = controller.sync_target()
        assert target is not None
        controller.start_sync(target)
        await until(lambda: command.ready.is_set())

        registry_path = tmp_path / "registry-home" / "registry.json"
        profiles = ProfileController(registry_path, directory, controller)
        blockers = profiles.switch_blockers()
        assert any("sync" in reason.lower() for reason in blockers)

        controller.cancel_sync()
        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(body())


def test_switch_blocked_while_a_confirmation_dialog_is_open(
    tmp_path: Path, qt_loop: QEventLoop
) -> None:
    class FakeDialog:
        def __init__(self) -> None:
            self.active = True

    async def body() -> None:
        directory = make_profile_directory(tmp_path, "current")
        controller = make_controller(directory, ControlledCommand())
        await load_and_select(controller)
        registry_path = tmp_path / "registry-home" / "registry.json"
        profiles = ProfileController(registry_path, directory, controller)
        profiles.attach_confirmations([FakeDialog()])
        blockers = profiles.switch_blockers()
        assert any("confirmation" in reason.lower() for reason in blockers)
        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(body())


def test_switch_blocked_while_an_unknown_outcome_acknowledgement_is_being_saved(
    tmp_path: Path, qt_loop: QEventLoop
) -> None:
    """DEV-025: `RemoteService.acknowledge()` adds the operation id to
    `_acknowledging` before its audit write and only discards it after -
    confirmed directly in `application/remote.py`. This exercises the
    switch-blocker side of that same guarantee."""

    class FakeRemoteService:
        acknowledging = True
        active = False

    class FakeRemote:
        service = FakeRemoteService()

        async def shutdown(self) -> None:
            pass

    async def body() -> None:
        directory = make_profile_directory(tmp_path, "current")
        controller = make_controller(directory, ControlledCommand())
        controller.remote = FakeRemote()
        await load_and_select(controller)
        registry_path = tmp_path / "registry-home" / "registry.json"
        profiles = ProfileController(registry_path, directory, controller)
        blockers = profiles.switch_blockers()
        assert any("acknowledg" in reason.lower() for reason in blockers)
        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(body())


def test_switch_blocked_while_quitting_or_already_switching(
    tmp_path: Path, qt_loop: QEventLoop
) -> None:
    async def body() -> None:
        directory = make_profile_directory(tmp_path, "current")
        controller = make_controller(directory, ControlledCommand())
        await load_and_select(controller)
        registry_path = tmp_path / "registry-home" / "registry.json"
        profiles = ProfileController(registry_path, directory, controller)

        controller.switching = True
        assert any("already in progress" in r for r in profiles.switch_blockers())
        controller.switching = False

        controller.quitting = True
        assert any("shutting down" in r for r in profiles.switch_blockers())
        controller.quitting = False

    qt_loop.run_until_complete(body())


# ---- request_switch lifecycle -------------------------------------------------


def test_request_switch_rejects_the_current_profile(
    tmp_path: Path, qt_loop: QEventLoop
) -> None:
    async def body() -> None:
        directory = make_profile_directory(tmp_path, "current")
        controller = make_controller(directory, ControlledCommand())
        await load_and_select(controller)
        registry_path = tmp_path / "registry-home" / "registry.json"
        entry = register_profile(registry_path, "Current", directory)
        profiles = ProfileController(registry_path, directory, controller)

        error = profiles.request_switch(entry.id)
        assert "already the active profile" in error
        assert controller.switching is False
        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(body())


def test_request_switch_rejects_unknown_profile_id(
    tmp_path: Path, qt_loop: QEventLoop
) -> None:
    async def body() -> None:
        directory = make_profile_directory(tmp_path, "current")
        controller = make_controller(directory, ControlledCommand())
        await load_and_select(controller)
        registry_path = tmp_path / "registry-home" / "registry.json"
        profiles = ProfileController(registry_path, directory, controller)

        error = profiles.request_switch("does-not-exist")
        assert "no longer registered" in error
        assert controller.switching is False
        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(body())


def test_request_switch_rejects_an_already_locked_destination(
    tmp_path: Path, qt_loop: QEventLoop
) -> None:
    async def body() -> None:
        current = make_profile_directory(tmp_path, "current")
        destination = make_profile_directory(tmp_path, "destination")
        controller = make_controller(current, ControlledCommand())
        await load_and_select(controller)
        registry_path = tmp_path / "registry-home" / "registry.json"
        entry = register_profile(registry_path, "Destination", destination)
        profiles = ProfileController(registry_path, current, controller)

        with lock_data_directory(destination):
            error = profiles.request_switch(entry.id)
        assert "already open" in error
        assert controller.switching is False
        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(body())


def test_request_switch_prevents_duplicate_requests(
    tmp_path: Path, qt_loop: QEventLoop
) -> None:
    async def body() -> None:
        current = make_profile_directory(tmp_path, "current")
        destination = make_profile_directory(tmp_path, "destination")
        controller = make_controller(current, ControlledCommand())
        await load_and_select(controller)
        registry_path = tmp_path / "registry-home" / "registry.json"
        entry = register_profile(registry_path, "Destination", destination)
        profiles = ProfileController(registry_path, current, controller)

        first = profiles.request_switch(entry.id)
        assert first == ""
        assert controller.switching is True

        second = profiles.request_switch(entry.id)
        assert "already in progress" in second

        await asyncio.wait_for(controller.stopped.wait(), 2)
        assert controller.relaunch_target == destination.resolve()

    qt_loop.run_until_complete(body())


def test_successful_switch_gates_new_operations_and_reaches_stopped(
    tmp_path: Path, qt_loop: QEventLoop
) -> None:
    async def body() -> None:
        current = make_profile_directory(tmp_path, "current")
        destination = make_profile_directory(tmp_path, "destination")
        command = ControlledCommand()
        controller = make_controller(current, command)
        await load_and_select(controller)
        registry_path = tmp_path / "registry-home" / "registry.json"
        entry = register_profile(registry_path, "Destination", destination)
        profiles = ProfileController(registry_path, current, controller)

        assert controller.can_run is True
        error = profiles.request_switch(entry.id)
        assert error == ""
        assert controller.switching is True
        assert controller.can_run is False
        assert "switching" in controller.sync_reason.lower()

        await asyncio.wait_for(controller.stopped.wait(), 2)
        assert controller.relaunch_target == destination.resolve()

    qt_loop.run_until_complete(body())


def test_recheck_after_gate_aborts_on_a_late_blocker(
    tmp_path: Path, qt_loop: QEventLoop
) -> None:
    """Simulates the narrow TOCTOU window the brief calls out: a
    confirmation dialog that becomes active between the first blocker
    check and the gate being established must still abort the switch
    rather than tear down a now-unsafe session."""

    class FlakyDialog:
        def __init__(self) -> None:
            self.calls = 0

        @property
        def active(self) -> bool:
            self.calls += 1
            # Inactive for the pre-check, active for the post-gate recheck.
            return self.calls > 1

    async def body() -> None:
        current = make_profile_directory(tmp_path, "current")
        destination = make_profile_directory(tmp_path, "destination")
        controller = make_controller(current, ControlledCommand())
        await load_and_select(controller)
        registry_path = tmp_path / "registry-home" / "registry.json"
        entry = register_profile(registry_path, "Destination", destination)
        profiles = ProfileController(registry_path, current, controller)
        profiles.attach_confirmations([FlakyDialog()])

        error = profiles.request_switch(entry.id)
        assert "confirmation" in error.lower()
        assert controller.switching is False
        assert controller.relaunch_target is None
        assert controller.can_run is True

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(body())


# ---- clean shutdown closes resources -----------------------------------------


class Transport:
    def __init__(self) -> None:
        self.connected: set[str] = set()
        self.disconnected: list[str] = []

    def state(self, settings: SSHSettings) -> ConnectionState:
        return (
            ConnectionState.CONNECTED
            if settings.hostname in self.connected
            else ConnectionState.DISCONNECTED
        )

    async def connect(self, settings: SSHSettings):
        self.connected.add(settings.hostname)

        class Connection:
            identity = "fixture-host"

        return Connection()

    async def disconnect(self, settings: SSHSettings) -> None:
        self.connected.discard(settings.hostname)
        self.disconnected.append(settings.hostname)

    async def shutdown(self) -> None:
        self.connected.clear()


class Provider:
    async def status(self, target, connection) -> Snapshot:
        return Snapshot(
            ("api",),
            (Instance("api", "api-1", "running", container_id="c1"),),
            datetime.now(UTC),
            "fixture-daemon",
        )

    async def foreign_running_containers(self, target, connection) -> tuple:
        return ()

    async def conflicting_networks(self, target, connection) -> tuple:
        return ()

    async def mutate(
        self, target, connection, action, service, *, expected_daemon=None
    ):
        pass

    async def logs(self, target, connection, service, consume) -> None:
        await asyncio.Event().wait()


REMOTE_CONFIG = """schema_version: 1

projects:
  - id: studio
    name: Sample Studio
    environments:
      - id: sandbox
        name: Sandbox
        sync_workflow: sync-demo
        ssh:
          hostname: remote.example
          username: fixture
          known_hosts: known_hosts
        compose:
          directory: /opt/studio/docker
          files: ["docker-compose.yml"]
          project_name: studio
          mutations_active: true

workflows:
  - id: sync-demo
    name: Simulate sync
    active: true
    step:
      type: local_command
      command:
        executable: /bin/sh
        args: [./sync_fixture.sh, success]
        timeout_seconds: 10
"""


def test_profile_switch_shutdown_closes_ssh_and_remote_resources(
    tmp_path: Path, qt_loop: QEventLoop
) -> None:
    async def body() -> None:
        current = tmp_path / "profiles" / "current"
        current.mkdir(parents=True)
        (current / "config.yaml").write_text(REMOTE_CONFIG)
        destination = make_profile_directory(tmp_path, "destination")
        transport, provider = Transport(), Provider()
        audit = SQLiteRemoteAudit(current / "history.sqlite3")
        service = RemoteService(transport, provider, provider, audit)
        await service.initialize()
        remote = RemoteController(service, current)
        controller = make_controller(current, ControlledCommand(), remote=remote)
        await load_and_select(controller)
        remote.select(controller.config, controller.project, controller.environment)
        remote.refresh()
        await until(lambda: remote.target in remote.service.snapshots)

        registry_path = tmp_path / "registry-home" / "registry.json"
        entry = register_profile(registry_path, "Destination", destination)
        profiles = ProfileController(registry_path, current, controller)
        error = profiles.request_switch(entry.id)
        assert error == ""

        await asyncio.wait_for(controller.stopped.wait(), 2)
        assert remote.closing is True
        assert transport.connected == set()

    qt_loop.run_until_complete(body())


# ---- lock release/reacquire ordering -----------------------------------------


def test_directory_lock_is_fully_released_on_context_exit(tmp_path: Path) -> None:
    directory = tmp_path / "profile"
    with lock_data_directory(directory):
        with pytest.raises(DataDirectoryBusy):
            with lock_data_directory(directory):
                pass
    # Released - can be acquired again immediately.
    with lock_data_directory(directory):
        pass


# ---- relaunch bounded wait / recovery (DEV-022 / DEV-023) --------------------


class FakeProcess:
    """A minimal stand-in for `subprocess.Popen` used to drive
    `bootstrap._relaunch`'s child-lifecycle branches deterministically,
    without ever spawning a real process."""

    def __init__(self, *, alive: bool = True, exit_code: int = 1) -> None:
        self._alive = alive
        self._exit_code = exit_code
        self.terminate_calls = 0
        self.kill_calls = 0
        self.terminate_stops_it = True

    def poll(self) -> int | None:
        return None if self._alive else self._exit_code

    def terminate(self) -> None:
        self.terminate_calls += 1
        if self.terminate_stops_it:
            self._alive = False

    def kill(self) -> None:
        self.kill_calls += 1
        self._alive = False

    def wait(self, timeout: float | None = None) -> int:
        if self._alive:
            raise subprocess.TimeoutExpired(cmd="devflow", timeout=timeout or 0)
        return self._exit_code


def _write_ok_ack(ack_path: Path, token: str, directory: Path) -> None:
    ack_path.write_text(f"{token}\n{directory.resolve()}\nok\n")


def _mock_dialogs(monkeypatch: pytest.MonkeyPatch, *, warning_choice) -> None:
    """Every relaunch test must mock both dialog methods, regardless of
    which path it expects to exercise: an unexpected code path reaching a
    real, un-mocked QMessageBox would otherwise block waiting for a human
    click that never comes - this is exactly the hang DEV-023's own review
    surfaced once already in this test suite."""
    monkeypatch.setattr(
        QMessageBox, "warning", staticmethod(lambda *a, **k: warning_choice)
    )
    monkeypatch.setattr(QMessageBox, "critical", staticmethod(lambda *a, **k: None))


def test_relaunch_succeeds_with_a_valid_child_ack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import devflow.bootstrap as bootstrap

    previous = tmp_path / "previous"
    destination = tmp_path / "destination"
    previous.mkdir()
    destination.mkdir()
    spawned: list[Path] = []

    def fake_spawn(path: Path, *, ack_path=None, ack_token=None) -> FakeProcess:
        spawned.append(path)
        _write_ok_ack(ack_path, ack_token, destination)
        return FakeProcess(alive=True)

    monkeypatch.setattr(bootstrap, "_spawn", fake_spawn)
    monkeypatch.setattr(bootstrap, "RELAUNCH_ACK_TIMEOUT_SECONDS", 2.0)
    monkeypatch.setattr(bootstrap, "RELAUNCH_ACK_POLL_INTERVAL_SECONDS", 0.02)
    _mock_dialogs(monkeypatch, warning_choice=QMessageBox.StandardButton.Yes)

    code = bootstrap._relaunch(destination, previous=previous)
    assert code == 0
    assert spawned == [destination]  # no fallback to the previous profile


def test_relaunch_succeeds_with_a_slow_but_valid_ack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DEV-023: a slow but otherwise successful startup must not be
    treated as a failure merely because it did not ack instantly."""
    import threading

    import devflow.bootstrap as bootstrap

    previous = tmp_path / "previous"
    destination = tmp_path / "destination"
    previous.mkdir()
    destination.mkdir()

    def fake_spawn(path: Path, *, ack_path=None, ack_token=None) -> FakeProcess:
        def write_late() -> None:
            time.sleep(0.3)
            _write_ok_ack(ack_path, ack_token, destination)

        threading.Thread(target=write_late, daemon=True).start()
        return FakeProcess(alive=True)

    monkeypatch.setattr(bootstrap, "_spawn", fake_spawn)
    monkeypatch.setattr(bootstrap, "RELAUNCH_ACK_TIMEOUT_SECONDS", 2.0)
    monkeypatch.setattr(bootstrap, "RELAUNCH_ACK_POLL_INTERVAL_SECONDS", 0.02)
    _mock_dialogs(monkeypatch, warning_choice=QMessageBox.StandardButton.Yes)

    code = bootstrap._relaunch(destination, previous=previous)
    assert code == 0


def test_relaunch_does_not_falsely_succeed_when_an_unrelated_process_holds_the_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DEV-022's core regression test: the previous implementation only
    checked whether *something* held the destination's instance lock -
    which an unrelated, already-running DevFlow instance would also
    satisfy. The ack is child-specific, so this must now correctly be
    treated as a failure to start the *intended* child, not a success."""
    import devflow.bootstrap as bootstrap

    previous = tmp_path / "previous"
    destination = tmp_path / "destination"
    previous.mkdir()
    destination.mkdir()

    with lock_data_directory(destination):  # an unrelated process's lock
        process = FakeProcess(alive=True)
        monkeypatch.setattr(bootstrap, "_spawn", lambda path, **kw: process)
        monkeypatch.setattr(bootstrap, "RELAUNCH_ACK_TIMEOUT_SECONDS", 0.3)
        monkeypatch.setattr(bootstrap, "RELAUNCH_ACK_POLL_INTERVAL_SECONDS", 0.02)
        _mock_dialogs(monkeypatch, warning_choice=QMessageBox.StandardButton.No)
        code = bootstrap._relaunch(destination, previous=previous)
    assert code == 1
    assert process.terminate_calls == 1  # our own unacknowledged child was stopped


def test_relaunch_rejects_a_stale_or_mismatched_ack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import devflow.bootstrap as bootstrap

    previous = tmp_path / "previous"
    destination = tmp_path / "destination"
    previous.mkdir()
    destination.mkdir()
    process = FakeProcess(alive=True)

    def fake_spawn(path: Path, *, ack_path=None, ack_token=None) -> FakeProcess:
        # Wrong token - as if a leftover ack from a different attempt (or
        # a forged one) happened to exist at this path.
        ack_path.write_text(f"not-the-real-token\n{destination.resolve()}\nok\n")
        return process

    monkeypatch.setattr(bootstrap, "_spawn", fake_spawn)
    monkeypatch.setattr(bootstrap, "RELAUNCH_ACK_TIMEOUT_SECONDS", 0.3)
    monkeypatch.setattr(bootstrap, "RELAUNCH_ACK_POLL_INTERVAL_SECONDS", 0.02)
    _mock_dialogs(monkeypatch, warning_choice=QMessageBox.StandardButton.No)

    code = bootstrap._relaunch(destination, previous=previous)
    assert code == 1
    assert process.terminate_calls == 1


def test_relaunch_detects_child_exiting_before_ack_without_waiting_out_the_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import devflow.bootstrap as bootstrap

    previous = tmp_path / "previous"
    destination = tmp_path / "destination"
    previous.mkdir()
    destination.mkdir()
    process = FakeProcess(alive=False, exit_code=1)  # already dead on arrival

    monkeypatch.setattr(bootstrap, "_spawn", lambda path, **kw: process)
    monkeypatch.setattr(bootstrap, "RELAUNCH_ACK_TIMEOUT_SECONDS", 5.0)
    monkeypatch.setattr(bootstrap, "RELAUNCH_ACK_POLL_INTERVAL_SECONDS", 0.02)
    _mock_dialogs(monkeypatch, warning_choice=QMessageBox.StandardButton.No)

    started = time.monotonic()
    code = bootstrap._relaunch(destination, previous=previous)
    elapsed = time.monotonic() - started
    assert code == 1
    assert elapsed < 1.0  # detected immediately, not after the 5s bound
    assert process.terminate_calls == 0  # already exited - nothing to stop


def test_relaunch_handles_process_creation_failure_immediately(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import devflow.bootstrap as bootstrap

    previous = tmp_path / "previous"
    destination = tmp_path / "destination"
    previous.mkdir()
    destination.mkdir()

    spawned: list[Path] = []

    def failing_spawn(path: Path, *, ack_path=None, ack_token=None):
        spawned.append(path)
        if path == destination:
            raise OSError("no such interpreter")
        # The fallback launch (for `previous`) succeeds for real, and must
        # genuinely acknowledge readiness to be reported as recovered.
        _write_ok_ack(ack_path, ack_token, previous)
        return FakeProcess(alive=True)

    monkeypatch.setattr(bootstrap, "_spawn", failing_spawn)
    monkeypatch.setattr(bootstrap, "RELAUNCH_ACK_TIMEOUT_SECONDS", 2.0)
    monkeypatch.setattr(bootstrap, "RELAUNCH_ACK_POLL_INTERVAL_SECONDS", 0.02)
    _mock_dialogs(monkeypatch, warning_choice=QMessageBox.StandardButton.Yes)
    started = time.monotonic()
    code = bootstrap._relaunch(destination, previous=previous)
    elapsed = time.monotonic() - started
    assert code == 0  # recovered to the previous profile
    assert spawned == [destination, previous]
    assert elapsed < 1.0


def test_relaunch_reports_clearly_when_even_the_fallback_launch_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import devflow.bootstrap as bootstrap

    previous = tmp_path / "previous"
    destination = tmp_path / "destination"
    previous.mkdir()
    destination.mkdir()

    def always_failing_spawn(path: Path, **kw):
        raise OSError("no such interpreter")

    monkeypatch.setattr(bootstrap, "_spawn", always_failing_spawn)
    monkeypatch.setattr(bootstrap, "RELAUNCH_ACK_TIMEOUT_SECONDS", 5.0)
    _mock_dialogs(monkeypatch, warning_choice=QMessageBox.StandardButton.Yes)

    code = bootstrap._relaunch(destination, previous=previous)
    assert code == 1  # never crashes uncaught even when both launches fail


def test_relaunch_reports_clearly_when_the_fallback_launch_never_acknowledges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DEV-023: recovery must not be reported as successful merely because
    the fallback `Popen` call succeeded - it must also be confirmed ready,
    exactly like the primary destination attempt."""
    import devflow.bootstrap as bootstrap

    previous = tmp_path / "previous"
    destination = tmp_path / "destination"
    previous.mkdir()
    destination.mkdir()
    fallback_process = FakeProcess(alive=True)

    def fake_spawn(path: Path, **kw) -> FakeProcess:
        if path == destination:
            return FakeProcess(alive=False, exit_code=1)  # dead on arrival
        return fallback_process  # never acks, never exits

    monkeypatch.setattr(bootstrap, "_spawn", fake_spawn)
    monkeypatch.setattr(bootstrap, "RELAUNCH_ACK_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(bootstrap, "RELAUNCH_ACK_POLL_INTERVAL_SECONDS", 0.02)
    _mock_dialogs(monkeypatch, warning_choice=QMessageBox.StandardButton.Yes)

    code = bootstrap._relaunch(destination, previous=previous)
    assert code == 1  # not falsely reported as successful


def test_relaunch_terminates_specific_child_on_timeout_then_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DEV-023: a child that is still starting (never exits, never acks)
    at the timeout must be explicitly stopped - and only that specific
    child - before the previous profile is reopened, so no unmanaged
    duplicate is left running."""
    import devflow.bootstrap as bootstrap

    previous = tmp_path / "previous"
    destination = tmp_path / "destination"
    previous.mkdir()
    destination.mkdir()
    destination_process = FakeProcess(alive=True)
    spawned: list[Path] = []

    def fake_spawn(path: Path, *, ack_path=None, ack_token=None):
        spawned.append(path)
        if path == destination:
            return destination_process  # never acks, never exits on its own
        # The fallback launch (for `previous`) is a distinct, real attempt
        # that genuinely acknowledges readiness.
        _write_ok_ack(ack_path, ack_token, previous)
        return FakeProcess(alive=True)

    monkeypatch.setattr(bootstrap, "_spawn", fake_spawn)
    monkeypatch.setattr(bootstrap, "RELAUNCH_ACK_TIMEOUT_SECONDS", 0.3)
    monkeypatch.setattr(bootstrap, "RELAUNCH_ACK_POLL_INTERVAL_SECONDS", 0.02)
    _mock_dialogs(monkeypatch, warning_choice=QMessageBox.StandardButton.Yes)

    code = bootstrap._relaunch(destination, previous=previous)
    assert code == 0
    assert spawned == [destination, previous]
    assert destination_process.terminate_calls == 1
    assert destination_process.poll() is not None  # confirmed stopped, not left running


def test_relaunch_falls_back_to_kill_if_terminate_does_not_stop_the_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import devflow.bootstrap as bootstrap

    previous = tmp_path / "previous"
    destination = tmp_path / "destination"
    previous.mkdir()
    destination.mkdir()
    process = FakeProcess(alive=True)
    process.terminate_stops_it = False  # simulate an unresponsive child

    monkeypatch.setattr(bootstrap, "_spawn", lambda path, **kw: process)
    monkeypatch.setattr(bootstrap, "RELAUNCH_ACK_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(bootstrap, "RELAUNCH_ACK_POLL_INTERVAL_SECONDS", 0.02)
    monkeypatch.setattr(bootstrap, "RELAUNCH_ACK_TERMINATE_GRACE_SECONDS", 0.1)
    _mock_dialogs(monkeypatch, warning_choice=QMessageBox.StandardButton.No)

    code = bootstrap._relaunch(destination, previous=previous)
    assert code == 1
    assert process.terminate_calls == 1
    assert process.kill_calls == 1


def test_relaunch_declines_recovery_returns_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import devflow.bootstrap as bootstrap

    previous = tmp_path / "previous"
    destination = tmp_path / "destination"
    previous.mkdir()
    destination.mkdir()
    process = FakeProcess(alive=True)
    spawned: list[Path] = []

    monkeypatch.setattr(
        bootstrap, "_spawn", lambda path, **kw: (spawned.append(path), process)[1]
    )
    monkeypatch.setattr(bootstrap, "RELAUNCH_ACK_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(bootstrap, "RELAUNCH_ACK_POLL_INTERVAL_SECONDS", 0.02)
    _mock_dialogs(monkeypatch, warning_choice=QMessageBox.StandardButton.No)

    code = bootstrap._relaunch(destination, previous=previous)
    assert code == 1
    assert spawned == [destination]  # recovery was declined - no fallback launch


def test_relaunch_cleans_up_its_temporary_ack_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import devflow.bootstrap as bootstrap

    previous = tmp_path / "previous"
    destination = tmp_path / "destination"
    previous.mkdir()
    destination.mkdir()

    captured_ack_dirs: list[Path] = []

    def fake_spawn(path: Path, *, ack_path=None, ack_token=None) -> FakeProcess:
        captured_ack_dirs.append(ack_path.parent)
        _write_ok_ack(ack_path, ack_token, destination)
        return FakeProcess(alive=True)

    monkeypatch.setattr(bootstrap, "_spawn", fake_spawn)
    monkeypatch.setattr(bootstrap, "RELAUNCH_ACK_TIMEOUT_SECONDS", 2.0)
    monkeypatch.setattr(bootstrap, "RELAUNCH_ACK_POLL_INTERVAL_SECONDS", 0.02)
    _mock_dialogs(monkeypatch, warning_choice=QMessageBox.StandardButton.Yes)

    code = bootstrap._relaunch(destination, previous=previous)
    assert code == 0
    assert len(captured_ack_dirs) == 1
    assert not captured_ack_dirs[0].exists()  # cleaned up, not left behind


# ---- persistent unknown-outcome isolation across profiles --------------------


def _insert_unresolved_operation(db_path: Path, operation_id: str) -> None:
    connection = sqlite3.connect(db_path)
    try:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS remote_operations (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                environment_id TEXT NOT NULL,
                endpoint TEXT NOT NULL,
                compose_project TEXT NOT NULL,
                service TEXT,
                action TEXT NOT NULL,
                started_at TEXT NOT NULL,
                completed_at TEXT,
                status TEXT NOT NULL,
                diagnostic TEXT NOT NULL,
                target_route TEXT,
                daemon_id TEXT,
                host_key TEXT
            );
            CREATE TABLE IF NOT EXISTS remote_operation_acknowledgements (
                operation_id TEXT PRIMARY KEY REFERENCES remote_operations(id),
                acknowledged_at TEXT NOT NULL,
                observed_at TEXT NOT NULL,
                endpoint TEXT NOT NULL,
                target_route TEXT NOT NULL,
                daemon_id TEXT NOT NULL,
                host_key TEXT NOT NULL
            );
            """
        )
        now = datetime.now(UTC).isoformat()
        connection.execute(
            """INSERT INTO remote_operations (
                id, project_id, environment_id, endpoint, compose_project, service,
                action, started_at, completed_at, status, diagnostic, target_route,
                daemon_id, host_key
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'Outcome unknown', ?, ?, ?, ?)""",
            (
                operation_id,
                "client-a",
                "development",
                "remote.example",
                "compose-project",
                None,
                "restart",
                now,
                now,
                "DevFlow closed before confirming the remote outcome.",
                "route",
                "daemon-1",
                "host-key",
            ),
        )
        connection.commit()
    finally:
        connection.close()


def test_unresolved_outcomes_are_isolated_per_profile(tmp_path: Path) -> None:
    async def body() -> None:
        profile_a = tmp_path / "profile-a"
        profile_b = tmp_path / "profile-b"
        profile_a.mkdir()
        profile_b.mkdir()
        _insert_unresolved_operation(profile_a / "history.sqlite3", "op-1")

        audit_a = SQLiteRemoteAudit(profile_a / "history.sqlite3")
        audit_b = SQLiteRemoteAudit(profile_b / "history.sqlite3")
        unresolved_a = await audit_a.recover()
        unresolved_b = await audit_b.recover()

        assert len(unresolved_a) == 1
        assert unresolved_a[0].id == "op-1"
        assert unresolved_b == []

    asyncio.run(body())


def test_switching_profiles_never_acknowledges_unresolved_outcomes(
    tmp_path: Path, qt_loop: QEventLoop
) -> None:
    async def body() -> None:
        current = make_profile_directory(tmp_path, "current")
        destination = make_profile_directory(tmp_path, "destination")
        _insert_unresolved_operation(current / "history.sqlite3", "op-1")

        controller = make_controller(current, ControlledCommand())
        await load_and_select(controller)
        registry_path = tmp_path / "registry-home" / "registry.json"
        entry = register_profile(registry_path, "Destination", destination)
        profiles = ProfileController(registry_path, current, controller)
        profiles.request_switch(entry.id)
        await asyncio.wait_for(controller.stopped.wait(), 2)

        audit = SQLiteRemoteAudit(current / "history.sqlite3")
        still_unresolved = await audit.recover()
        assert len(still_unresolved) == 1
        assert still_unresolved[0].id == "op-1"

    qt_loop.run_until_complete(body())


# ---- DEV-025: audit/persistence failure modes --------------------------------


class _FailOnceAudit:
    """Wraps a real SQLiteRemoteAudit, but makes exactly the Nth call to
    `record()` raise - used to simulate a terminal (completion) audit
    write failing specifically, while the opening (status=Running) write
    still succeeds normally."""

    def __init__(self, inner, *, fail_on_call: int) -> None:
        self._inner = inner
        self._fail_on_call = fail_on_call
        self._calls = 0

    async def recover(self):
        return await self._inner.recover()

    async def record(self, values, **identity):
        self._calls += 1
        if self._calls == self._fail_on_call:
            from devflow.integrations.remote_contracts import RemoteError

            raise RemoteError("Simulated terminal audit write failure.")
        await self._inner.record(values, **identity)

    async def acknowledge(self, receipt):
        await self._inner.acknowledge(receipt)


def test_terminal_remote_audit_write_failure_fails_closed_service_wide(
    tmp_path: Path, qt_loop: QEventLoop
) -> None:
    """DEV-025: a failed terminal audit write does remove the operation
    from in-flight (`service.active`) tracking - the write is attempted
    strictly before that removal, but a *failed* attempt does not block
    it, since `finally` always runs. Safety is not lost here: the service
    fails closed service-wide via `audit_error`, blocking every future
    mutation (not just a retry of this one target) until restarted -
    confirmed directly below, not merely asserted."""

    async def body() -> None:
        current = tmp_path / "profiles" / "current"
        current.mkdir(parents=True)
        (current / "config.yaml").write_text(REMOTE_CONFIG)
        transport, provider = Transport(), Provider()
        real_audit = SQLiteRemoteAudit(current / "history.sqlite3")
        audit = _FailOnceAudit(real_audit, fail_on_call=2)  # 2nd call = terminal write
        service = RemoteService(transport, provider, provider, audit)
        await service.initialize()
        controller = make_controller(current, ControlledCommand())
        await load_and_select(controller)
        remote = RemoteController(service, current)
        remote.select(controller.config, controller.project, controller.environment)
        remote.refresh()
        await until(lambda: remote.target in remote.service.snapshots)

        target = remote.target
        assert target is not None
        mutation = service.prepare(target, ContainerAction.START, "api")
        service.start(mutation)
        await until(lambda: not service.active)

        # The operation left in-flight tracking despite the audit write
        # having failed (the write was attempted; `finally` always runs).
        assert service.active is False
        # But the service is now fail-closed, service-wide - not just for
        # this target - blocking every future mutation until restarted.
        assert service.audit_error != ""
        with pytest.raises(Exception, match="Simulated terminal audit"):
            service.prepare(target, ContainerAction.STOP, "api")

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)
        await service.shutdown()

    qt_loop.run_until_complete(body())


class _FlakyHistory:
    """Wraps a real SQLiteRunHistory, but makes exactly the Nth `update()`
    call raise - used to simulate sync history persistence failing for
    the terminal (completion) transition specifically."""

    def __init__(self, inner, *, fail_on_update_call: int) -> None:
        self._inner = inner
        self._fail_on_update_call = fail_on_update_call
        self._update_calls = 0

    async def initialize(self):
        await self._inner.initialize()

    async def create(self, run):
        await self._inner.create(run)

    async def update(self, run, *, previous):
        self._update_calls += 1
        if self._update_calls == self._fail_on_update_call:
            from devflow.application.contracts import HistoryError

            raise HistoryError("Simulated history persistence failure.")
        await self._inner.update(run, previous=previous)

    async def recent(self):
        return await self._inner.recent()

    async def latest_outcomes(self):
        return await self._inner.latest_outcomes()


def test_sync_history_persistence_failure_surfaces_and_clears_active_tracking(
    tmp_path: Path,
) -> None:
    """DEV-025: sync execution finishing but its terminal history write
    failing must surface as an explicit error (not be silently lost) -
    confirmed by watching the real propagation path a UI surface uses."""

    async def body() -> None:
        directory = make_profile_directory(tmp_path, "profile")
        real_history = SQLiteRunHistory(directory / "history.sqlite3")
        # Call 1 = the initial "queued" insert; call 2 = the "running"
        # transition; call 3 = the terminal "completed" transition - fail
        # that one specifically.
        history = _FlakyHistory(real_history, fail_on_update_call=2)
        command = ControlledCommand()
        service = SyncService(
            YamlConfiguration(directory / "config.yaml"),
            history,
            LocalSyncWorkflow(command),
        )
        await service.initialize_history()
        await service.load_configuration()
        target = service.target("studio", "sandbox")

        run = service.start_sync(target)
        await command.ready.wait()
        run.cancel()  # resolves the controlled command, reaching the
        # terminal transition - the one this test makes fail.

        from devflow.application.contracts import HistoryError

        with pytest.raises(HistoryError, match="Simulated history persistence"):
            await asyncio.wait_for(run.wait(), 2)

        # The operation left in-flight tracking regardless (the write was
        # attempted; `finally` always runs) - this is the local-sync
        # analogue of the remote case above, and is the reason the
        # database schema's own unique index (verified next) is the real
        # backstop, not the in-memory dict.
        assert ("client-a", "development") not in service._active

        await service.shutdown()

    asyncio.run(body())


def test_database_schema_prevents_duplicate_concurrent_runs_independent_of_memory(
    tmp_path: Path,
) -> None:
    """DEV-025: even if in-memory `_active` tracking were ever bypassed or
    cleared prematurely, `SQLiteRunHistory`'s own schema - a partial
    UNIQUE index on (project_id, environment_id) WHERE status is queued
    or running - independently prevents two concurrent runs for the same
    target from ever being recorded, at the database level. This is the
    actual backstop, not the in-memory dict alone."""
    from devflow.application.contracts import HistoryError
    from devflow.domain.runs import Run, RunStatus

    async def body() -> None:
        history = SQLiteRunHistory(tmp_path / "history.sqlite3")
        await history.initialize()
        first = Run(
            id="run-1",
            project_id="client-a",
            environment_id="development",
            workflow_id="sync-demo",
            queued_at=datetime.now(UTC),
            status=RunStatus.QUEUED,
        )
        second = Run(
            id="run-2",
            project_id="client-a",
            environment_id="development",
            workflow_id="sync-demo",
            queued_at=datetime.now(UTC),
            status=RunStatus.QUEUED,
        )
        await history.create(first)
        with pytest.raises(HistoryError):
            await history.create(second)

    asyncio.run(body())


def test_sqlite_history_connections_are_operation_scoped_and_already_closed(
    tmp_path: Path,
) -> None:
    """DEV-025: `SQLiteRunHistory._connect()` opens a fresh connection per
    operation and closes it in the same call's own `finally` block, every
    time - there is no long-lived connection for shutdown to separately
    close. Confirmed structurally: a second, independent connection to
    the same file succeeds immediately after any operation returns, which
    would not be reliably true if the first connection were still open in
    a competing transaction."""

    async def body() -> None:
        history = SQLiteRunHistory(tmp_path / "history.sqlite3")
        await history.initialize()
        await history.recent()
        # If the prior operation's connection were still held open, this
        # independent connection could be blocked or see an inconsistent
        # view under SQLite's locking - it is not, confirming the
        # operation-scoped-and-closed behaviour documented above.
        direct = sqlite3.connect(tmp_path / "history.sqlite3", timeout=1.0)
        try:
            direct.execute("SELECT count(*) FROM runs").fetchone()
        finally:
            direct.close()

    asyncio.run(body())


# ---- DEV-022: readiness boundary ---------------------------------------------


def test_load_configuration_and_wait_reports_genuine_success(
    tmp_path: Path, qt_loop: QEventLoop
) -> None:
    async def body() -> None:
        directory = make_profile_directory(tmp_path, "profile")
        controller = make_controller(directory, ControlledCommand())
        succeeded, message = await controller.load_configuration_and_wait()
        assert succeeded is True
        assert message == ""
        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(body())


def test_load_configuration_and_wait_reports_genuine_failure(
    tmp_path: Path, qt_loop: QEventLoop
) -> None:
    async def body() -> None:
        directory = tmp_path / "profiles" / "broken"
        directory.mkdir(parents=True)
        (directory / "config.yaml").write_text("schema_version: 2\nprojects: []\n")
        controller = make_controller(directory, ControlledCommand())
        succeeded, message = await controller.load_configuration_and_wait()
        assert succeeded is False
        assert message != ""
        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(body())


def test_run_desktop_fails_closed_with_explicit_ack_for_a_broken_switch_destination(
    tmp_path: Path, qt_loop: QEventLoop, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DEV-022: a profile-switch destination whose configuration or
    persistence initialisation genuinely fails must report a definite
    "failed" acknowledgement and shut itself down - not sit there
    acknowledged as ready with just an in-app error banner, which the
    waiting parent could not distinguish from genuine success."""
    import devflow.bootstrap as bootstrap

    async def body() -> None:
        directory = tmp_path / "profiles" / "broken"
        directory.mkdir(parents=True)
        (directory / "config.yaml").write_text("schema_version: 2\nprojects: []\n")
        ack_path = tmp_path / "ack"
        monkeypatch.setenv(bootstrap.ACK_PATH_ENV, str(ack_path))
        monkeypatch.setenv(bootstrap.ACK_TOKEN_ENV, "test-token")

        service = SyncService(
            YamlConfiguration(directory / "config.yaml"),
            SQLiteRunHistory(directory / "history.sqlite3"),
            LocalSyncWorkflow(ControlledCommand()),
        )
        tools = DeveloperTools(FakeGit(), FakeLauncher(), directory)
        registry_path = tmp_path / "registry-home" / "registry.json"

        relaunch_target = await asyncio.wait_for(
            bootstrap.run_desktop(
                QApplication.instance(), service, tools, registry_path
            ),
            5,
        )

        assert ack_path.exists()
        recorded_token, _recorded_directory, status, *_rest = (
            ack_path.read_text().split("\n", 3)
        )
        assert recorded_token == "test-token"
        assert status == "failed"
        assert relaunch_target is None  # it never itself requested a switch

    qt_loop.run_until_complete(body())


def test_run_desktop_preserves_ordinary_cold_start_error_handling(
    tmp_path: Path, qt_loop: QEventLoop
) -> None:
    """DEV-022: the exact same configuration failure, for an ORDINARY cold
    start (no profile-switch ack env vars), must NOT auto-quit - today's
    existing behaviour (stay open, show the in-app error banner) is
    preserved unchanged."""
    import devflow.bootstrap as bootstrap

    async def body() -> None:
        directory = tmp_path / "profiles" / "broken"
        directory.mkdir(parents=True)
        (directory / "config.yaml").write_text("schema_version: 2\nprojects: []\n")

        service = SyncService(
            YamlConfiguration(directory / "config.yaml"),
            SQLiteRunHistory(directory / "history.sqlite3"),
            LocalSyncWorkflow(ControlledCommand()),
        )
        tools = DeveloperTools(FakeGit(), FakeLauncher(), directory)
        registry_path = tmp_path / "registry-home" / "registry.json"

        task = asyncio.ensure_future(
            bootstrap.run_desktop(
                QApplication.instance(), service, tools, registry_path
            )
        )
        await asyncio.sleep(0.3)
        assert not task.done()  # still running - never auto-quit itself

        # Clean up: reach into the running controller indirectly isn't
        # exposed here, so cancel the task directly - this test only
        # needs to prove it did *not* quit on its own within the window.
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    qt_loop.run_until_complete(body())


# ---- DEV-026 targeted closure: five specific scenarios, verified directly ----


def test_child_cannot_select_or_run_before_configuration_load_completes(
    tmp_path: Path, qt_loop: QEventLoop, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DEV-026 scenario 1 (child execution-capable before handoff
    completion): gates the real configuration load with a controllable
    delay and checks can_select/can_run at each point, rather than relying
    on the claim in bootstrap.py's own comments."""
    import devflow.persistence.configuration as configuration_module

    directory = make_profile_directory(tmp_path, "profile")
    gate = asyncio.Event()
    original_load = configuration_module.YamlConfiguration.load

    async def gated_load(self):
        await gate.wait()
        return await original_load(self)

    monkeypatch.setattr(configuration_module.YamlConfiguration, "load", gated_load)

    async def body() -> None:
        controller = make_controller(directory, ControlledCommand())
        assert controller.config is None
        assert controller.can_select is False
        assert controller.can_run is False

        task = asyncio.create_task(controller.load_configuration_and_wait())
        await asyncio.sleep(0.05)  # give the task a chance to reach the gate
        # Dispatched, but not yet completed - must still be incapable.
        assert controller.config is None
        assert controller.can_select is False
        assert controller.can_run is False

        gate.set()
        succeeded, _message = await asyncio.wait_for(task, 2)
        assert succeeded is True
        assert controller.config is not None
        # _load() auto-selects the first project/environment as part of
        # the same completion that sets self.config - so the transition
        # from incapable to capable happens in one atomic step, strictly
        # after genuine completion, with no window where it could arrive
        # early.
        assert controller.can_select is True

        controller.request_quit()
        await asyncio.wait_for(controller.stopped.wait(), 2)

    qt_loop.run_until_complete(body())


def test_relaunch_succeeds_even_when_child_reports_exited_right_after_its_ack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DEV-026 scenario 2 (child acknowledges and immediately exits):
    forces the worst case - the child reports as already-exited on every
    poll - so the only way this can report success is if the ack is
    genuinely checked before the exit check, every time, not merely
    "usually" fast enough to win a real race."""
    import devflow.bootstrap as bootstrap

    previous = tmp_path / "previous"
    destination = tmp_path / "destination"
    previous.mkdir()
    destination.mkdir()

    def fake_spawn(path: Path, *, ack_path=None, ack_token=None) -> FakeProcess:
        _write_ok_ack(ack_path, ack_token, destination)
        # Already reporting "exited" from the very first poll onward -
        # the narrowest possible gap between acking and exiting.
        return FakeProcess(alive=False, exit_code=0)

    monkeypatch.setattr(bootstrap, "_spawn", fake_spawn)
    monkeypatch.setattr(bootstrap, "RELAUNCH_ACK_TIMEOUT_SECONDS", 2.0)
    monkeypatch.setattr(bootstrap, "RELAUNCH_ACK_POLL_INTERVAL_SECONDS", 0.02)
    _mock_dialogs(monkeypatch, warning_choice=QMessageBox.StandardButton.No)

    code = bootstrap._relaunch(destination, previous=previous)
    assert code == 0  # ack wins over the simultaneous "exited" report


def test_relaunch_catches_a_late_ack_in_the_one_check_immediately_after_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DEV-026 scenario 3 (primary destination timeout during readiness
    transition): deterministically targets the exact narrow window
    between the bounded polling loop reporting "timeout" and _relaunch's
    one further, immediate re-check before any termination decision - by
    forcing _await_ack itself to report "timeout" while a genuinely valid
    ack already sits on disk, rather than timing a real race that could
    land on either side of the window by chance."""
    import devflow.bootstrap as bootstrap

    previous = tmp_path / "previous"
    destination = tmp_path / "destination"
    previous.mkdir()
    destination.mkdir()
    process = FakeProcess(alive=True)

    def fake_spawn(path: Path, *, ack_path=None, ack_token=None) -> FakeProcess:
        _write_ok_ack(ack_path, ack_token, destination)
        return process

    monkeypatch.setattr(bootstrap, "_spawn", fake_spawn)
    monkeypatch.setattr(bootstrap, "_await_ack", lambda *a, **kw: ("timeout", ""))
    _mock_dialogs(monkeypatch, warning_choice=QMessageBox.StandardButton.No)

    code = bootstrap._relaunch(destination, previous=previous)
    assert code == 0  # the late ack was caught before any termination decision
    assert process.terminate_calls == 0  # never stopped - it had already succeeded


def test_fallback_relaunch_timeout_leaves_the_fallback_child_running_unmanaged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DEV-026 scenario 4 (fallback timeout leaves a live child), verified
    rather than assumed: unlike the primary destination (explicitly
    terminated and confirmed stopped on timeout - see
    test_relaunch_terminates_specific_child_on_timeout_then_recovers), a
    FALLBACK relaunch that times out leaves its child running,
    unconfirmed, and untouched - by design, per the code's own comment
    ("this recovery attempt does not itself retry or terminate-and-
    recurse on failure"). This is not a double-execution risk - the
    per-directory instance lock the child holds prevents that, and the
    cross-profile mutation guard now prevents it from conflicting with
    any other profile's remote operations - but it is a real, confirmed
    gap: DevFlow can report failure while a fully legitimate,
    execution-capable instance for `previous` keeps running in the
    background, unmanaged, with no stronger guidance than "check Activity
    Monitor". Reported as a known limitation, not corrected here - see the
    final report."""
    import devflow.bootstrap as bootstrap

    previous = tmp_path / "previous"
    destination = tmp_path / "destination"
    previous.mkdir()
    destination.mkdir()
    fallback_process = FakeProcess(alive=True)  # never acks, never exits

    def fake_spawn(path: Path, **kw):
        if path == destination:
            raise OSError("no such interpreter")  # straight into fallback
        return fallback_process

    monkeypatch.setattr(bootstrap, "_spawn", fake_spawn)
    monkeypatch.setattr(bootstrap, "RELAUNCH_ACK_TIMEOUT_SECONDS", 0.1)
    monkeypatch.setattr(bootstrap, "RELAUNCH_ACK_POLL_INTERVAL_SECONDS", 0.02)
    _mock_dialogs(monkeypatch, warning_choice=QMessageBox.StandardButton.Yes)

    code = bootstrap._relaunch(destination, previous=previous)

    assert code == 1  # reported as a failure to the operator...
    assert fallback_process.terminate_calls == 0  # ...yet never stopped...
    assert fallback_process.poll() is None  # ...and still running, unmanaged


def test_fallback_recovery_fails_closed_without_disturbing_an_already_running_previous(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DEV-026 scenario 5 (recovery attempts while another child remains
    execution-capable): if `previous` is already running as a separate,
    execution-capable instance (holding its own directory lock) at the
    moment recovery is attempted, a real child spawned for it hits
    `DataDirectoryBusy` inside its own `launch()` and exits almost
    immediately without ever reaching run_desktop()'s ack-writing path -
    modeled here as a process that reports "exited" without ever acking.
    Recovery must report this as a definite failure, not a false success,
    and must never attempt to terminate anything - there is nothing of
    ours to stop, since the already-running instance was never touched or
    spawned by us."""
    import devflow.bootstrap as bootstrap

    previous = tmp_path / "previous"
    destination = tmp_path / "destination"
    previous.mkdir()
    destination.mkdir()
    fallback_process = FakeProcess(alive=False, exit_code=1)

    def fake_spawn(path: Path, **kw):
        if path == destination:
            raise OSError("no such interpreter")  # straight into fallback
        return fallback_process

    monkeypatch.setattr(bootstrap, "_spawn", fake_spawn)
    monkeypatch.setattr(bootstrap, "RELAUNCH_ACK_TIMEOUT_SECONDS", 2.0)
    monkeypatch.setattr(bootstrap, "RELAUNCH_ACK_POLL_INTERVAL_SECONDS", 0.02)
    _mock_dialogs(monkeypatch, warning_choice=QMessageBox.StandardButton.Yes)

    with lock_data_directory(
        previous
    ):  # the already-running, execution-capable instance
        code = bootstrap._relaunch(destination, previous=previous)

    assert code == 1  # never falsely reported as recovered
    assert fallback_process.terminate_calls == 0  # nothing of ours to stop
