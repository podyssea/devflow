import asyncio
import shlex
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from devflow.application.remote import RemoteService
from devflow.domain.remote import (
    Acknowledgement,
    ComposeSettings,
    ConnectionState,
    ContainerAction,
    Instance,
    LogRecord,
    LogSettings,
    OperationStatus,
    RemoteTarget,
    Snapshot,
    SSHSettings,
    UnresolvedOperation,
)
from devflow.integrations.compose import DockerCompose, compose_command, parse_instances
from devflow.integrations.remote_contracts import RemoteError
from devflow.persistence.cross_profile_guard import FileMutationGuard
from devflow.persistence.remote_audit import SQLiteRemoteAudit


def target(
    *,
    project: str = "project",
    env: str = "fixture",
    removal: bool = False,
    executable: str = "docker compose",
    compose_project: str = "demo",
    hostname: str = "127.0.0.1",
    directory: str = "/fixtures/dev's project",
    mutations_active: bool = True,
) -> RemoteTarget:
    return RemoteTarget(
        project,
        env,
        f"Sample / {env}",
        SSHSettings(hostname=hostname, username="fixture", known_hosts="known_hosts"),
        ComposeSettings(
            executable=executable,
            directory=directory,
            files=("one.yaml", "with spaces.yaml"),
            project_name=compose_project,
            mutations_active=mutations_active,
            allow_volume_removal=removal,
        ),
        LogSettings(),
    )


class CapturedConnection:
    identity = "fixture-host"

    def __init__(self) -> None:
        self.commands: list[tuple[str, bool]] = []
        self.status_output = b""
        self.running_containers_output = b""
        self.config_output = b"services:\n  api:\n    image: demo\n"
        self.networks_output = b""
        self.remaining_containers_output = b""

    async def capture(self, command: str, *, mutation: bool = False) -> bytes:
        self.commands.append((command, mutation))
        if command.startswith("docker ps --filter status=running"):
            return self.running_containers_output
        if command.startswith("docker ps --all"):
            return self.remaining_containers_output
        if command.startswith("docker network ls -q"):
            return self.networks_output
        if command.endswith("ps --help"):
            return b"Options:\n  -a, --all       Show all\n      --format string   Format output\n"
        if command.endswith("config --services"):
            return b"api\nworker\n"
        if command.endswith("config"):
            return self.config_output
        if command.endswith("ps --all --format json"):
            return self.status_output
        return b""


def test_compose_quoting_status_replicas_and_lifecycle() -> None:
    async def check() -> None:
        item = target()
        assert shlex.split(compose_command(item, "config", "--services")) == [
            "cd",
            "/fixtures/dev's project",
            "&&",
            "docker",
            "compose",
            "--project-name",
            "demo",
            "--file",
            "/fixtures/dev's project/one.yaml",
            "--file",
            "/fixtures/dev's project/with spaces.yaml",
            "config",
            "--services",
        ]
        connection = CapturedConnection()
        connection.status_output = (
            b'{"Service":"api","Name":"one","State":"running","Health":"healthy"}\n'
            b'{"Service":"api","Name":"two","State":"exited","Health":""}\n'
        )
        provider = DockerCompose()
        snapshot = await provider.status(item, connection)
        assert snapshot.services == ("api", "worker")
        assert [instance.name for instance in snapshot.instances] == ["one", "two"]
        assert (
            parse_instances(b'[{"Service":"api","Name":"one","State":"running"}]')[
                0
            ].name
            == "one"
        )
        for action, service in (
            (ContainerAction.START, None),
            (ContainerAction.STOP, None),
            (ContainerAction.START, "api"),
            (ContainerAction.STOP, "api"),
            (ContainerAction.RESTART, "api"),
        ):
            await provider.mutate(item, connection, action, service)
        assert [
            shlex.split(cmd)[-2:] for cmd, write in connection.commands if write
        ] == [
            ["--no-recreate", "--no-build"],
            ["/fixtures/dev's project/with spaces.yaml", "stop"],
            ["--no-build", "api"],
            ["stop", "api"],
            ["restart", "api"],
        ]
        assert all("down" not in shlex.split(cmd) for cmd, _ in connection.commands)
        with pytest.raises(RemoteError, match="disabled"):
            await provider.mutate(
                item, connection, ContainerAction.REMOVE_VOLUMES, None
            )

    asyncio.run(check())


def test_foreign_running_containers_established_by_labels_not_names() -> None:
    """Ownership is established the same way Compose itself does - the
    project and config_files labels - not image or service names, which
    could coincidentally match. A container with no labels, or labels
    that only partially match, is reported as foreign: ownership could
    not be reliably established, so this fails closed rather than
    assuming it is safe."""

    async def check() -> None:
        item = target()  # project "demo", directory "/fixtures/dev's project"
        own_files = (
            "/fixtures/dev's project/one.yaml,/fixtures/dev's project/with spaces.yaml"
        )
        connection = CapturedConnection()
        connection.running_containers_output = "\n".join(
            [
                f"own1\tproject_app_1\tdemo\t{own_files}",  # genuinely ours
                "foreign1\tsecond_client_app_1\tdocker\t/opt/development/SecondClient/docker/docker-compose.yml",
                "foreign2\tunlabeled_container\t\t",  # no labels at all - ambiguous
                "foreign3\tcoincidental_name\tdemo\t/unrelated/path/docker-compose.yml",  # project matches, config_files does not
            ]
        ).encode()
        provider = DockerCompose()
        foreign = await provider.foreign_running_containers(item, connection)
        assert foreign == (
            "second_client_app_1",
            "unlabeled_container",
            "coincidental_name",
        )

    asyncio.run(check())


def test_conflicting_networks_detected_by_subnet_not_owned_by_this_project() -> None:
    """A retained network from another client can block (or silently
    attach to) this client's Start even with no container running at all
    - detected by comparing this project's own declared subnet against
    every existing network's subnet, the same ownership labels used for
    containers (not name, which could coincidentally collide, as it did
    here with SecondClient' pre-existing network)."""

    async def check() -> None:
        item = target()  # project "demo"
        connection = CapturedConnection()
        connection.config_output = (
            b"networks:\n  network_demo:\n    ipam:\n      config:\n"
            b"        - subnet: 172.28.100.0/24\n"
        )
        connection.networks_output = "\n".join(
            [
                "demo_network_demo\tdemo\t172.28.100.0/24",  # genuinely ours
                "docker_network_demo\tdocker\t172.28.100.0/24",  # foreign, same subnet
                "unrelated_bridge\t\t172.20.0.0/16",  # foreign, different subnet - fine
            ]
        ).encode()
        provider = DockerCompose()
        conflicting = await provider.conflicting_networks(item, connection)
        assert conflicting == ("docker_network_demo",)

    asyncio.run(check())


def test_conflicting_networks_is_a_noop_when_nothing_is_declared() -> None:
    """Short-circuits cleanly (no network inventory query at all) when
    the project's own compose config declares no subnet."""

    async def check() -> None:
        item = target()
        connection = CapturedConnection()
        connection.config_output = b"services:\n  api:\n    image: demo\n"
        provider = DockerCompose()
        conflicting = await provider.conflicting_networks(item, connection)
        assert conflicting == ()
        assert not any(
            cmd.startswith("docker network ls") for cmd, _ in connection.commands
        )

    asyncio.run(check())


class Transport:
    def __init__(self) -> None:
        self.connection = CapturedConnection()
        self.connected = False
        self.failures = 0
        self.calls = 0
        self.closed = False

    def state(self, _settings) -> ConnectionState:
        return (
            ConnectionState.CONNECTED
            if self.connected
            else ConnectionState.DISCONNECTED
        )

    async def connect(self, _settings) -> CapturedConnection:
        self.calls += 1
        if self.failures:
            self.failures -= 1
            raise RemoteError("Fixture unreachable", transient=True)
        self.connected = True
        return self.connection

    async def disconnect(self, _settings) -> None:
        self.connected = False

    async def shutdown(self) -> None:
        self.closed = True
        self.connected = False


class Provider:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.finish = asyncio.Event()
        self.log_started = asyncio.Event()
        self.log_closed = asyncio.Event()
        self.mutations: list[tuple[RemoteTarget, ContainerAction, str | None]] = []
        self.foreign: tuple[str, ...] = ()
        self.conflicting: tuple[str, ...] = ()
        self.remaining: tuple[str, ...] = ()

    async def status(self, target, connection) -> Snapshot:
        return Snapshot(("api",), (), datetime.now(UTC), "fixture-daemon")

    async def foreign_running_containers(self, target, connection) -> tuple[str, ...]:
        return self.foreign

    async def conflicting_networks(self, target, connection) -> tuple[str, ...]:
        return self.conflicting

    async def remaining_project_containers(self, target, connection) -> tuple[str, ...]:
        return self.remaining

    async def mutate(
        self, target, connection, action, service, *, expected_daemon=None
    ) -> None:
        self.mutations.append((target, action, service))
        self.started.set()
        try:
            await self.finish.wait()
        except asyncio.CancelledError:
            raise RemoteError("Stopped local observation", unknown=True) from None

    async def logs(self, target, connection, service, consume) -> None:
        self.log_started.set()
        try:
            await asyncio.Event().wait()
        finally:
            self.log_closed.set()


class Audit:
    def __init__(self) -> None:
        self.rows: list[tuple] = []

    async def recover(self) -> list:
        return []

    async def record(self, values: tuple, **identity) -> None:
        self.rows.append(values)

    async def acknowledge(self, receipt) -> None:
        pass


async def finish(service: RemoteService) -> None:
    async with asyncio.timeout(2):
        while service.active:
            await asyncio.sleep(0.01)


def test_conflicts_unknown_reconnect_and_captured_operation_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("devflow.application.remote.RECONNECT_DELAYS", (0, 0, 0))

    async def check() -> None:
        transport = Transport()
        provider = Provider()
        audit = Audit()
        service = RemoteService(transport, provider, provider, audit)
        await service.initialize()
        first, other = target(), target(env="other")
        service.configure({first, other})
        await service.refresh(first)
        await service.refresh(other)
        operation = service.start(
            service.prepare(first, ContainerAction.RESTART, "api")
        )
        await provider.started.wait()
        with pytest.raises(RemoteError, match="already active"):
            service.prepare(other, ContainerAction.STOP, "api")
        operation.cancel()
        await finish(service)
        assert operation.status is OperationStatus.UNKNOWN
        assert provider.mutations == [(first, ContainerAction.RESTART, "api")]
        assert audit.rows[-1][-2] == "Outcome unknown"
        await service.disconnect(first)
        assert service.freshness(first) == "Stale"
        transport.failures = 2
        before = transport.calls
        await service.restore_monitoring(first)
        assert transport.calls - before == 3
        assert service.freshness(first) == "Current"
        assert operation.status is OperationStatus.UNKNOWN
        with pytest.raises(RemoteError, match="acknowledge"):
            service.prepare(first, ContainerAction.STOP, "api")
        await service.acknowledge(service.prepare_acknowledgement(first))
        assert operation.status is OperationStatus.UNKNOWN
        await service.shutdown()

    asyncio.run(check())


def test_two_clients_sharing_one_ssh_host_stay_fully_isolated() -> None:
    """Independent clients (distinct project/environment/Compose project and
    remote directory) sharing one SSH host must never conflict, block, or
    share cached status, even though the endpoint is identical."""

    async def check() -> None:
        transport = Transport()
        provider = Provider()
        audit = Audit()
        service = RemoteService(transport, provider, provider, audit)
        await service.initialize()
        example_client = target(
            project="example-client",
            env="development",
            compose_project="example_client",
            hostname="shared.example",
            directory="/opt/development/ExampleClient/docker",
        )
        second_client = target(
            project="second_client",
            env="development",
            compose_project="second_client",
            hostname="shared.example",
            directory="/opt/development/SecondClient/docker",
        )
        assert example_client != second_client
        assert example_client.endpoint == second_client.endpoint
        service.configure({example_client, second_client})
        await service.refresh(example_client)
        await service.refresh(second_client)

        operation = service.start(
            service.prepare(example_client, ContainerAction.RESTART, "api")
        )
        await provider.started.wait()
        assert service.is_busy(second_client) is False
        # Preparing an action for the other client must not raise or be
        # redirected to the in-flight operation on the first client.
        service.prepare(second_client, ContainerAction.STOP, "api")
        provider.finish.set()
        await finish(service)
        assert operation.status is OperationStatus.COMPLETED
        assert provider.mutations == [(example_client, ContainerAction.RESTART, "api")]

        # Cached status is kept per client, not per SSH endpoint.
        assert service.snapshots[example_client] is not service.snapshots[second_client]
        await service.shutdown()

    asyncio.run(check())


def test_misconfigured_clients_pointing_at_the_same_remote_directory_still_conflict() -> (
    None
):
    """If two client profiles are misconfigured to point at the identical
    remote Compose directory/files, the existing route-based conflict guard
    must still block concurrent mutations rather than silently diverging."""

    async def check() -> None:
        transport = Transport()
        provider = Provider()
        audit = Audit()
        service = RemoteService(transport, provider, provider, audit)
        await service.initialize()
        first = target(project="example-client", compose_project="example_client")
        other = target(project="second_client", compose_project="second_client")
        service.configure({first, other})
        await service.refresh(first)
        await service.refresh(other)
        service.start(service.prepare(first, ContainerAction.RESTART, "api"))
        await provider.started.wait()
        with pytest.raises(RemoteError, match="already active"):
            service.prepare(other, ContainerAction.STOP, "api")
        provider.finish.set()
        await finish(service)
        await service.shutdown()

    asyncio.run(check())


def test_delayed_connection_for_a_switched_away_client_is_rejected_not_cached() -> None:
    """A connection that resolves after the client was switched away from
    must not be cached or attributed to any still-configured client."""

    class DelayedTransport(Transport):
        def __init__(self) -> None:
            super().__init__()
            self.release = asyncio.Event()

        async def connect(self, settings):
            await self.release.wait()
            return await super().connect(settings)

    async def check() -> None:
        transport = DelayedTransport()
        provider = Provider()
        service = RemoteService(transport, provider, provider, Audit())
        await service.initialize()
        item = target(project="second_client", compose_project="second_client")
        service.configure({item})
        refresh_task = asyncio.create_task(service.refresh(item))
        await asyncio.sleep(0)
        service.configure(set())  # the client was switched away from
        transport.release.set()
        with pytest.raises(RemoteError, match="no longer available"):
            await refresh_task
        assert item not in service.snapshots
        await service.shutdown()

    asyncio.run(check())


def test_confirmation_is_target_bound_single_use_and_audited() -> None:
    async def check() -> None:
        transport, audit, provider = Transport(), Audit(), Provider()
        service = RemoteService(transport, provider, provider, audit)
        await service.initialize()
        first, other = target(removal=True), target(env="other", removal=True)
        service.configure({first, other})
        await service.refresh(first)
        await service.refresh(other)
        request = service.prepare(first, ContainerAction.REMOVE_VOLUMES, None)
        with pytest.raises(RemoteError, match="Confirm permanent"):
            service.start(request)
        token = service.confirm_removal(request)
        with pytest.raises(RemoteError, match="exact target"):
            service.start(
                service.prepare(other, ContainerAction.REMOVE_VOLUMES, None), token
            )
        token = service.confirm_removal(request)
        provider.finish.set()
        approved = service.start(request, token)
        await finish(service)
        assert approved.status is OperationStatus.COMPLETED
        assert provider.mutations == [(first, ContainerAction.REMOVE_VOLUMES, None)]
        assert audit.rows[-1][-3] is not None
        with pytest.raises(RemoteError, match="Confirm permanent"):
            service.start(request, token)
        new_receipt = service.confirm_removal(request)
        service.configure({other})
        with pytest.raises(RemoteError, match="no longer available"):
            service.start(request, new_receipt)
        await service.shutdown()

    asyncio.run(check())


def test_remove_volumes_verifies_resources_actually_released() -> None:
    """A successful dispatch alone is not proof the resources are gone -
    verified with a fresh, read-only observation immediately after."""

    async def check() -> None:
        transport, audit, provider = Transport(), Audit(), Provider()
        service = RemoteService(transport, provider, provider, audit)
        await service.initialize()
        item = target(removal=True)
        service.configure({item})
        await service.refresh(item)
        request = service.prepare(item, ContainerAction.REMOVE_VOLUMES, None)
        token = service.confirm_removal(request)
        provider.finish.set()
        operation = service.start(request, token)
        await finish(service)
        assert operation.status is OperationStatus.COMPLETED
        assert operation.diagnostic == ""

        await service.shutdown()

    asyncio.run(check())


def test_remove_volumes_reports_incomplete_release_instead_of_hiding_it() -> None:
    """If a container for this project is still observed after a
    "successful" removal, this is reported, not silently treated as a
    clean outcome - and nothing is automatically cleaned up further."""

    async def check() -> None:
        transport, audit, provider = Transport(), Audit(), Provider()
        provider.remaining = ("demo_api_1",)
        service = RemoteService(transport, provider, provider, audit)
        await service.initialize()
        item = target(removal=True)
        service.configure({item})
        await service.refresh(item)
        request = service.prepare(item, ContainerAction.REMOVE_VOLUMES, None)
        token = service.confirm_removal(request)
        provider.finish.set()
        operation = service.start(request, token)
        await finish(service)
        assert operation.status is OperationStatus.COMPLETED
        assert "still present after removal" in operation.diagnostic
        assert "demo_api_1" not in operation.diagnostic  # count only, no raw detail

        await service.shutdown()

    asyncio.run(check())


def test_shutdown_waits_for_active_operation_and_log_subscription() -> None:
    async def check() -> None:
        transport, provider, audit = Transport(), Provider(), Audit()
        service = RemoteService(transport, provider, provider, audit)
        await service.initialize()
        item = target()
        service.configure({item})
        await service.refresh(item)
        log = service.stream(item, "api")
        operation = service.start(service.prepare(item, ContainerAction.START, "api"))
        await asyncio.gather(provider.log_started.wait(), provider.started.wait())
        await service.shutdown()
        assert provider.log_closed.is_set() and not log.active
        assert operation.status is OperationStatus.UNKNOWN
        assert transport.closed

    asyncio.run(check())


def test_audit_write_completes_before_operation_leaves_active_tracking() -> None:
    """DEV-025: a mutation must not disappear from `service.active` before
    its terminal outcome has actually been durably recorded - otherwise a
    profile switch (or anything else) could observe "nothing active" while
    the audit write is still in flight."""

    class OrderTrackingAudit(Audit):
        def __init__(self) -> None:
            super().__init__()
            self.order: list[str] = []
            self.release = asyncio.Event()

        async def record(self, values: tuple, **identity) -> None:
            self.order.append(f"record:{values[9]}")  # status column
            if values[9] != "Running":
                await self.release.wait()
            await super().record(values, **identity)

    async def check() -> None:
        transport, provider = Transport(), Provider()
        audit = OrderTrackingAudit()
        service = RemoteService(transport, provider, provider, audit)
        await service.initialize()
        item = target()
        service.configure({item})
        await service.refresh(item)
        provider.finish.set()
        operation = service.start(service.prepare(item, ContainerAction.START, "api"))
        await asyncio.sleep(0.05)
        # The completion record is blocked on `audit.release` - the
        # operation must still be reported active while that write is
        # in flight, not already removed from tracking.
        assert service.active
        assert operation.id in service._active
        audit.release.set()
        await finish(service)
        assert audit.order == ["record:Running", "record:Completed"]
        assert operation.id not in service._active
        await service.shutdown()

    asyncio.run(check())


# ---- cross-profile mutation guard (Stage F item 5) --------------------------


def test_cross_profile_guard_serializes_mutations_across_separate_services(
    tmp_path: Path,
) -> None:
    """Two independent `RemoteService` instances sharing one guard
    directory simulate two separate DevFlow profiles (separate processes
    in reality) that happen to target the same or unrelated remote
    infrastructure. The second must be rejected for the whole duration of
    the first's mutation - this is the conservative, blunt, app-wide
    guard: it does not try to tell whether the two targets actually
    conflict."""
    from devflow.persistence.cross_profile_guard import FileMutationGuard

    async def check() -> None:
        guard_dir = tmp_path / "shared-guard"
        transport_a, provider_a, audit_a = Transport(), Provider(), Audit()
        service_a = RemoteService(
            transport_a, provider_a, provider_a, audit_a, FileMutationGuard(guard_dir)
        )
        transport_b, provider_b, audit_b = Transport(), Provider(), Audit()
        service_b = RemoteService(
            transport_b, provider_b, provider_b, audit_b, FileMutationGuard(guard_dir)
        )
        await service_a.initialize()
        await service_b.initialize()
        item_a = target()
        item_b = target(
            project="unrelated-other-profile",
            env="unrelated-env",
            compose_project="unrelated",
            hostname="unrelated.example",
            directory="/fixtures/unrelated project",
        )
        assert item_a.compose_route != item_b.compose_route
        assert item_a.endpoint != item_b.endpoint
        service_a.configure({item_a})
        service_b.configure({item_b})
        await service_a.refresh(item_a)
        await service_b.refresh(item_b)

        operation_a = service_a.start(
            service_a.prepare(item_a, ContainerAction.RESTART, "api")
        )
        await provider_a.started.wait()

        # Profile B's mutation is on a genuinely unrelated target (distinct
        # project, environment, and Compose project - prepare()'s own
        # find_conflict() check would not reject this pair), but the
        # live, blunt guard is still rejected while A holds it: it does
        # not try to tell whether the two targets actually conflict.
        with pytest.raises(RemoteError, match="is active in another DevFlow profile"):
            service_b.start(service_b.prepare(item_b, ContainerAction.STOP, "api"))

        provider_a.finish.set()
        await finish(service_a)
        assert operation_a.status is OperationStatus.COMPLETED

        # Released once A's full lifecycle (including its post-mutation
        # status refresh) has actually finished - B can now proceed.
        operation_b = service_b.start(
            service_b.prepare(item_b, ContainerAction.STOP, "api")
        )
        await provider_b.started.wait()
        provider_b.finish.set()
        await finish(service_b)
        assert operation_b.status is OperationStatus.COMPLETED

        await service_a.shutdown()
        await service_b.shutdown()

    asyncio.run(check())


def test_cross_profile_guard_has_no_stale_state_after_a_simulated_crash(
    tmp_path: Path,
) -> None:
    """The guard is an OS-level advisory lock tied to an open file
    descriptor, not a marker file a crashed process could leave behind -
    closing the handle (exactly what the kernel does to every fd on
    process exit, clean or not) must release it immediately, with nothing
    left to detect or clean up afterward."""
    from devflow.persistence.cross_profile_guard import (
        open_remote_mutation_guard,
        release_remote_mutation_guard,
    )

    guard_dir = tmp_path / "shared-guard"
    orphaned_handle = open_remote_mutation_guard(guard_dir)  # "process A" starts...
    with pytest.raises(RemoteError, match="another DevFlow profile"):
        open_remote_mutation_guard(guard_dir)  # ...and "process B" is blocked.

    release_remote_mutation_guard(orphaned_handle)  # "process A" crashes / exits.

    # No stale lock remains - acquire-then-release works immediately.
    recovered_handle = open_remote_mutation_guard(guard_dir)
    release_remote_mutation_guard(recovered_handle)


def test_guard_defaults_to_in_process_only_when_none_is_wired(tmp_path: Path) -> None:
    """Every existing caller that does not explicitly pass a `guard` to
    `RemoteService` (every test above this one, and every test in the rest
    of the suite) keeps today's in-process-only behavior unchanged - this
    is NullMutationGuard's documented default, not a gap, and this test
    pins it down explicitly rather than leaving it merely implied by every
    other test's silence on the subject."""

    async def check() -> None:
        transport_a, provider_a, audit_a = Transport(), Provider(), Audit()
        service_a = RemoteService(transport_a, provider_a, provider_a, audit_a)
        transport_b, provider_b, audit_b = Transport(), Provider(), Audit()
        service_b = RemoteService(transport_b, provider_b, provider_b, audit_b)
        await service_a.initialize()
        await service_b.initialize()
        item_a, item_b = target(), target(project="other")
        service_a.configure({item_a})
        service_b.configure({item_b})
        await service_a.refresh(item_a)
        await service_b.refresh(item_b)

        service_a.start(service_a.prepare(item_a, ContainerAction.RESTART, "api"))
        await provider_a.started.wait()
        # No guard wired - B is free to start concurrently, by design.
        service_b.start(service_b.prepare(item_b, ContainerAction.STOP, "api"))
        await provider_b.started.wait()

        provider_a.finish.set()
        provider_b.finish.set()
        await finish(service_a)
        await finish(service_b)
        await service_a.shutdown()
        await service_b.shutdown()

    asyncio.run(check())


# ---- single-running-client model -----------------------------------------------


def test_project_start_blocked_by_a_foreign_running_container() -> None:
    """A fresh, verified observation immediately before dispatch - not the
    target's own cached snapshot - catches another client's deployment
    still occupying the shared host. Nothing is dispatched: the operation
    fails cleanly (not UNKNOWN), since the real mutate() was never
    called."""

    async def check() -> None:
        transport, provider, audit = Transport(), Provider(), Audit()
        provider.foreign = ("second_client_app_1",)
        service = RemoteService(transport, provider, provider, audit)
        await service.initialize()
        item = target()
        service.configure({item})
        await service.refresh(item)

        operation = service.start(service.prepare(item, ContainerAction.START, None))
        await finish(service)
        assert operation.status is OperationStatus.FAILED
        assert "Another client appears to be running" in operation.diagnostic
        assert provider.mutations == []  # never actually dispatched

        await service.shutdown()

    asyncio.run(check())


def test_project_start_proceeds_when_nothing_foreign_is_running() -> None:
    """The control case: an idle shared host (no foreign containers) does
    not block a project-level Start."""

    async def check() -> None:
        transport, provider, audit = Transport(), Provider(), Audit()
        service = RemoteService(transport, provider, provider, audit)
        await service.initialize()
        item = target()
        service.configure({item})
        await service.refresh(item)

        operation = service.start(service.prepare(item, ContainerAction.START, None))
        await provider.started.wait()
        provider.finish.set()
        await finish(service)
        assert operation.status is OperationStatus.COMPLETED
        assert provider.mutations == [(item, ContainerAction.START, None)]

        await service.shutdown()

    asyncio.run(check())


def test_service_level_start_is_also_subject_to_the_foreign_check() -> None:
    """Extended per Stage F follow-up: every action capable of starting a
    stopped container - project-level AND service-level Start, plus
    Restart/Restart-project - gets the fresh foreign-container check, not
    only a project-level Start."""

    async def check() -> None:
        transport, provider, audit = Transport(), Provider(), Audit()
        provider.foreign = ("second_client_app_1",)
        service = RemoteService(transport, provider, provider, audit)
        await service.initialize()
        item = target()
        service.configure({item})
        await service.refresh(item)

        operation = service.start(service.prepare(item, ContainerAction.START, "api"))
        await finish(service)
        assert operation.status is OperationStatus.FAILED
        assert "Another client appears to be running" in operation.diagnostic
        assert provider.mutations == []

        await service.shutdown()

    asyncio.run(check())


def test_service_level_start_proceeds_when_nothing_foreign_is_running() -> None:
    """The control case for the above."""

    async def check() -> None:
        transport, provider, audit = Transport(), Provider(), Audit()
        service = RemoteService(transport, provider, provider, audit)
        await service.initialize()
        item = target()
        service.configure({item})
        await service.refresh(item)

        operation = service.start(service.prepare(item, ContainerAction.START, "api"))
        await provider.started.wait()
        provider.finish.set()
        await finish(service)
        assert operation.status is OperationStatus.COMPLETED

        await service.shutdown()

    asyncio.run(check())


def test_restart_is_also_subject_to_the_foreign_check() -> None:
    """Restart can start an already-stopped container, so it needs the
    same fresh observation as Start."""

    async def check() -> None:
        transport, provider, audit = Transport(), Provider(), Audit()
        provider.foreign = ("second_client_app_1",)
        service = RemoteService(transport, provider, provider, audit)
        await service.initialize()
        item = target()
        service.configure({item})
        await service.refresh(item)

        operation = service.start(service.prepare(item, ContainerAction.RESTART, "api"))
        await finish(service)
        assert operation.status is OperationStatus.FAILED
        assert "Another client appears to be running" in operation.diagnostic
        assert provider.mutations == []

        await service.shutdown()

    asyncio.run(check())


def test_stop_is_not_subject_to_the_foreign_check() -> None:
    """Stop can never start a container, so it is correctly exempt from
    this check - the fixture's `foreign` value is deliberately ignored."""

    async def check() -> None:
        transport, provider, audit = Transport(), Provider(), Audit()
        provider.foreign = ("second_client_app_1",)
        service = RemoteService(transport, provider, provider, audit)
        await service.initialize()
        item = target()
        service.configure({item})
        await service.refresh(item)

        operation = service.start(service.prepare(item, ContainerAction.STOP, "api"))
        await provider.started.wait()
        provider.finish.set()
        await finish(service)
        assert operation.status is OperationStatus.COMPLETED

        await service.shutdown()

    asyncio.run(check())


# ---- explicit remote mutation activation gate ---------------------------------


def test_inactive_compose_mutations_are_rejected_service_wide() -> None:
    """ComposeSettings.mutations_active defaults to False (missing/omitted
    activation settings default to disabled) and gates every mutating
    action at the service layer - SSH connection, status, and logs are
    unaffected, since none of them call prepare()."""

    async def check() -> None:
        transport, provider, audit = Transport(), Provider(), Audit()
        service = RemoteService(transport, provider, provider, audit)
        await service.initialize()
        item = target(mutations_active=False)
        service.configure({item})
        await service.refresh(item)  # status/refresh unaffected by the gate

        with pytest.raises(RemoteError, match="not yet activated"):
            service.prepare(item, ContainerAction.START, None)
        with pytest.raises(RemoteError, match="not yet activated"):
            service.prepare(item, ContainerAction.STOP, "api")

        await service.shutdown()

    asyncio.run(check())


def test_active_compose_mutations_proceed_normally() -> None:
    """The gate does not interfere with a correctly-activated environment -
    this is the control case for the test above."""

    async def check() -> None:
        transport, provider, audit = Transport(), Provider(), Audit()
        service = RemoteService(transport, provider, provider, audit)
        await service.initialize()
        item = target(mutations_active=True)
        service.configure({item})
        await service.refresh(item)

        operation = service.start(service.prepare(item, ContainerAction.STOP, "api"))
        await provider.started.wait()
        provider.finish.set()
        await finish(service)
        assert operation.status is OperationStatus.COMPLETED

        await service.shutdown()

    asyncio.run(check())


# ---- durable pending-operation record (Stage F follow-up) --------------------


def test_durable_record_survives_crash_blocks_other_profiles_until_acknowledged(
    tmp_path: Path,
) -> None:
    """The live guard alone only protects while a process is actually
    running. A crash (or disconnect) during an operation with a
    genuinely unknown outcome must keep blocking every OTHER profile even
    after this process's own live guard handle is long gone - until the
    operation is resolved definitely or explicitly acknowledged. Exercises
    the full lifecycle: unknown outcome -> durable record blocks a
    separate profile -> acknowledging clears it -> the separate profile
    can now proceed."""
    guard_dir = tmp_path / "shared-guard"

    async def check() -> None:
        transport_a, provider_a, audit_a = Transport(), Provider(), Audit()
        service_a = RemoteService(
            transport_a, provider_a, provider_a, audit_a, FileMutationGuard(guard_dir)
        )
        await service_a.initialize()
        item = target()
        service_a.configure({item})
        await service_a.refresh(item)

        operation = service_a.start(
            service_a.prepare(item, ContainerAction.RESTART, "api")
        )
        await provider_a.started.wait()
        operation.cancel()  # simulated crash/disconnect mid-operation
        await finish(service_a)
        assert operation.status is OperationStatus.UNKNOWN

        # A separate profile, sharing only the guard directory (never this
        # profile's own audit database), must see this as a conflict.
        transport_b, provider_b, audit_b = Transport(), Provider(), Audit()
        service_b = RemoteService(
            transport_b, provider_b, provider_b, audit_b, FileMutationGuard(guard_dir)
        )
        await service_b.initialize()
        service_b.configure({item})
        await service_b.refresh(item)
        assert service_b.unresolved(item) is None  # not in B's OWN audit...
        with pytest.raises(RemoteError, match="unresolved outcome"):
            service_b.prepare(item, ContainerAction.STOP, "api")  # ...yet still blocked

        # Reconnect and acknowledge via the ORIGINAL profile (service_a) -
        # the one legitimate way to clear the durable record without a
        # definite resolved outcome.
        await service_a.disconnect(item)
        transport_a.failures = 0
        await service_a.restore_monitoring(item)
        await service_a.acknowledge(service_a.prepare_acknowledgement(item))

        # Now a different profile can proceed against the same target.
        service_b.prepare(item, ContainerAction.STOP, "api")  # no longer raises

        await service_a.shutdown()
        await service_b.shutdown()

    asyncio.run(check())


def test_durable_record_is_cleared_immediately_on_a_definite_outcome(
    tmp_path: Path,
) -> None:
    """A mutation that resolves definitely (not UNKNOWN) must have its
    durable record cleared as part of its own lifecycle - a separate
    profile must never be blocked by an operation that already completed
    cleanly."""
    guard_dir = tmp_path / "shared-guard"

    async def check() -> None:
        transport_a, provider_a, audit_a = Transport(), Provider(), Audit()
        service_a = RemoteService(
            transport_a, provider_a, provider_a, audit_a, FileMutationGuard(guard_dir)
        )
        await service_a.initialize()
        item = target()
        service_a.configure({item})
        await service_a.refresh(item)

        operation = service_a.start(
            service_a.prepare(item, ContainerAction.RESTART, "api")
        )
        await provider_a.started.wait()
        provider_a.finish.set()
        await finish(service_a)
        assert operation.status is OperationStatus.COMPLETED

        transport_b, provider_b, audit_b = Transport(), Provider(), Audit()
        service_b = RemoteService(
            transport_b, provider_b, provider_b, audit_b, FileMutationGuard(guard_dir)
        )
        await service_b.initialize()
        service_b.configure({item})
        await service_b.refresh(item)
        service_b.prepare(item, ContainerAction.STOP, "api")  # does not raise

        await service_a.shutdown()
        await service_b.shutdown()

    asyncio.run(check())


def test_profile_switch_backfill_registers_pre_existing_unresolved_operations(
    tmp_path: Path,
) -> None:
    """Upgrade safety: an operation already unresolved in one profile's own
    audit database *before* the shared guard existed must not silently
    stay invisible to a different profile launched afterward -
    `initialize()` writes every recovered unresolved record through to
    the shared store, idempotently."""
    guard_dir = tmp_path / "shared-guard"
    item = target()
    pre_existing = UnresolvedOperation(
        "legacy-op",
        item.project_id,
        item.environment_id,
        item.endpoint,
        item.compose.project_name,
        None,
        "restart",
        None,
        item.compose_route,
        "fixture-daemon",
    )

    class PreExistingAudit(Audit):
        async def recover(self) -> list:
            return [pre_existing]

    async def check() -> None:
        transport_a, provider_a = Transport(), Provider()
        service_a = RemoteService(
            transport_a,
            provider_a,
            provider_a,
            PreExistingAudit(),
            FileMutationGuard(guard_dir),
        )
        await service_a.initialize()  # backfills the shared store

        transport_b, provider_b, audit_b = Transport(), Provider(), Audit()
        service_b = RemoteService(
            transport_b, provider_b, provider_b, audit_b, FileMutationGuard(guard_dir)
        )
        await service_b.initialize()
        service_b.configure({item})
        await service_b.refresh(item)
        with pytest.raises(RemoteError, match="unresolved outcome"):
            service_b.prepare(item, ContainerAction.STOP, "api")

        await service_a.shutdown()
        await service_b.shutdown()

    asyncio.run(check())


def test_start_fails_closed_and_releases_the_live_guard_if_registration_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the pending operation cannot be durably recorded, the mutation
    must not be dispatched at all - fail-closed - and the just-acquired
    live guard must still be released, not held forever: a second,
    genuinely independent profile must be able to proceed normally
    afterward."""
    guard_dir = tmp_path / "shared-guard"

    async def check() -> None:
        transport, provider, audit = Transport(), Provider(), Audit()
        guard = FileMutationGuard(guard_dir)
        service = RemoteService(transport, provider, provider, audit, guard)
        await service.initialize()
        item = target()
        service.configure({item})
        await service.refresh(item)
        mutation = service.prepare(item, ContainerAction.RESTART, "api")

        def failing_register(operation: UnresolvedOperation):
            raise RemoteError("disk full (synthetic)")

        monkeypatch.setattr(guard, "register_if_no_conflict", failing_register)
        with pytest.raises(RemoteError, match="disk full"):
            service.start(mutation)
        assert service.active is False  # no Operation was created at all

        transport2, provider2, audit2 = Transport(), Provider(), Audit()
        service2 = RemoteService(
            transport2, provider2, provider2, audit2, FileMutationGuard(guard_dir)
        )
        await service2.initialize()
        service2.configure({item})
        await service2.refresh(item)
        operation = service2.start(
            service2.prepare(item, ContainerAction.RESTART, "api")
        )
        await provider2.started.wait()
        provider2.finish.set()
        await finish(service2)
        assert operation.status is OperationStatus.COMPLETED

        await service.shutdown()
        await service2.shutdown()

    asyncio.run(check())


def test_pending_store_is_race_free_under_truly_concurrent_registration(
    tmp_path: Path,
) -> None:
    """Many processes registering different operations at nearly the same
    moment must not lose one another's writes - the dedicated, short-
    lived lock around the shared JSON file's own read-modify-write
    transaction (separate from the long-held mutation-wide guard) exists
    exactly to prevent this classic lost-update race."""
    import threading

    guard = FileMutationGuard(tmp_path / "shared-guard")
    targets = [
        target(project=f"project-{i}", compose_project=f"compose-{i}")
        for i in range(20)
    ]
    operations = [
        UnresolvedOperation(
            f"op-{i}",
            item.project_id,
            item.environment_id,
            item.endpoint,
            item.compose.project_name,
            None,
            "restart",
            None,
            item.compose_route,
            None,
        )
        for i, item in enumerate(targets)
    ]
    threads = [
        threading.Thread(target=guard.register, args=(operation,))
        for operation in operations
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    for item in targets:
        assert guard.find_conflict(item) is not None, (
            f"lost a concurrent write for {item}"
        )


def test_register_if_no_conflict_is_atomic_under_genuine_concurrency(
    tmp_path: Path,
) -> None:
    """A separate find_conflict() followed by a separate register() call
    has a race window: two callers could both pass the check before
    either has registered anything, letting both through. Fires many
    genuinely concurrent attempts to register conflicting operations for
    the identical target and confirms exactly one ever wins, regardless
    of thread scheduling - proving register_if_no_conflict's single
    locked transaction, not merely asserting it from reading the code."""
    import threading

    guard = FileMutationGuard(tmp_path / "shared-guard")
    item = target()
    winners: list[str] = []
    lock = threading.Lock()

    def attempt(operation_id: str) -> None:
        candidate = UnresolvedOperation(
            operation_id,
            item.project_id,
            item.environment_id,
            item.endpoint,
            item.compose.project_name,
            None,
            "restart",
            None,
            item.compose_route,
            None,
        )
        if guard.register_if_no_conflict(candidate) is None:
            with lock:
                winners.append(operation_id)

    threads = [
        threading.Thread(target=attempt, args=(f"attempt-{i}",)) for i in range(20)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(winners) == 1, f"expected exactly one winner, got {winners}"


def test_corrupt_pending_store_fails_closed_for_every_check(tmp_path: Path) -> None:
    """An unreadable or malformed shared pending-operation record must
    block every mutation check that consults it - the same posture
    `persistence/location.py` already takes for an unreadable profile
    registry - rather than silently treating "cannot verify" as "nothing
    pending"."""
    guard_dir = tmp_path / "shared-guard"
    guard_dir.mkdir(parents=True)
    (guard_dir / ".pending-operations.json").write_text("{not valid json")
    guard = FileMutationGuard(guard_dir)
    item = target()

    with pytest.raises(RemoteError, match="could not be read"):
        guard.find_conflict(item)
    with pytest.raises(RemoteError, match="could not be read"):
        guard.register(
            UnresolvedOperation(
                "op",
                item.project_id,
                item.environment_id,
                item.endpoint,
                item.compose.project_name,
                None,
                "restart",
                None,
                None,
                None,
            )
        )
    with pytest.raises(RemoteError, match="could not be read"):
        guard.clear("op")


def test_shutdown_closes_transport_only_after_the_active_operation_is_audited() -> None:
    """DEV-025: SSH resources must close strictly after every in-flight
    operation's terminal audit write has completed, never concurrently
    with or before it - otherwise a profile switch could release the
    instance lock while a remote mutation's outcome is still unrecorded."""

    class OrderTrackingAudit(Audit):
        def __init__(self) -> None:
            super().__init__()
            self.order: list[str] = []
            self.release = asyncio.Event()

        async def record(self, values: tuple, **identity) -> None:
            if values[9] != "Running":
                self.order.append("audit-write-start")
                await self.release.wait()
                self.order.append("audit-write-done")
            await super().record(values, **identity)

    class OrderTrackingTransport(Transport):
        async def shutdown(self) -> None:
            tracking_order.append("transport-shutdown")
            await super().shutdown()

    tracking_order: list[str] = []

    async def check() -> None:
        transport = OrderTrackingTransport()
        provider = Provider()
        audit = OrderTrackingAudit()
        audit.order = tracking_order
        service = RemoteService(transport, provider, provider, audit)
        await service.initialize()
        item = target()
        service.configure({item})
        await service.refresh(item)
        service.start(service.prepare(item, ContainerAction.START, "api"))
        await provider.started.wait()
        provider.finish.set()
        await asyncio.sleep(0.05)

        shutdown_task = asyncio.create_task(service.shutdown())
        await asyncio.sleep(0.05)
        assert tracking_order == [
            "audit-write-start"
        ]  # blocked, transport not yet closed
        audit.release.set()
        await shutdown_task
        assert tracking_order == [
            "audit-write-start",
            "audit-write-done",
            "transport-shutdown",
        ]

    asyncio.run(check())


def test_legacy_read_only_fallback_uses_qualified_containers_without_raw_inspect() -> (
    None
):
    class Legacy(CapturedConnection):
        async def capture(self, command: str, *, mutation: bool = False) -> bytes:
            self.commands.append((command, mutation))
            if command.endswith("config --services"):
                return b"api\n"
            if command.endswith("ps --help"):
                return b"Options:\n  -q  Only display IDs\n"
            if command.endswith("ps -q"):
                return b"abcdef123456\n"
            parts = shlex.split(command)
            assert parts[3:8] == [
                "docker",
                "inspect",
                "--type",
                "container",
                "--format",
            ]
            assert ".Config.Env" not in command and command.endswith("abcdef123456")
            if ".State.Health" in command:
                return b"null"
            return b'{"Name":"/api-1","Service":"api","State":"running"}\n'

    connection = Legacy()
    snapshot = asyncio.run(
        DockerCompose().status(target(executable="docker-compose"), connection)
    )
    assert snapshot.instances[0].name == "api-1"
    assert all(not mutation for _, mutation in connection.commands)


def test_reconnection_attempts_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("devflow.application.remote.RECONNECT_DELAYS", (0, 0, 0))

    async def check() -> None:
        transport = Transport()
        provider = Provider()
        service = RemoteService(transport, provider, provider, Audit())
        await service.initialize()
        item = target()
        service.configure({item})
        transport.failures = 15
        with pytest.raises(RemoteError, match="unreachable"):
            await service.restore_monitoring(item)
        assert transport.calls == 3 and service.freshness(item) == "Unavailable"
        await service.shutdown()

    asyncio.run(check())


def test_failed_compose_refresh_preserves_the_last_successful_observation() -> None:
    class StatusConnection(CapturedConnection):
        async def capture(self, command: str, *, mutation: bool = False) -> bytes:
            if command.endswith("ps -q"):
                return self.status_output
            if command.endswith("ps --help"):
                return b"  -q, --quiet  Display IDs\n"
            return await super().capture(command, mutation=mutation)

    async def check() -> None:
        transport = Transport()
        connection = StatusConnection()
        transport.connection = connection
        provider = DockerCompose()
        service = RemoteService(transport, provider, provider, Audit())
        await service.initialize()
        item = target(executable="docker-compose")
        service.configure({item})
        connection.status_output = b"invalid"
        with pytest.raises(RemoteError, match="container IDs"):
            await service.refresh(item)
        assert service.freshness(item) == "Unavailable"
        connection.status_output = b""
        await service.refresh(item)
        assert service.freshness(item) == "Current"
        original = service.snapshots[item]
        connection.status_output = b"invalid"
        with pytest.raises(RemoteError, match="container IDs"):
            await service.refresh(item)
        assert service.freshness(item) == "Stale"
        assert service.snapshots[item] is original
        await service.shutdown()

    asyncio.run(check())


class FaultingAudit(SQLiteRemoteAudit):
    def __init__(self, path: Path, failure: str) -> None:
        super().__init__(path)
        self.failure = failure

    async def recover(self):
        if self.failure == "recovery":
            raise RemoteError("Fixture audit recovery failure.")
        return await super().recover()

    async def record(
        self, values: tuple[str | None, ...], **identity: str | None
    ) -> None:
        stage = "initial" if values[-2] == "Running" else "final"
        if self.failure == stage:
            raise RemoteError(f"Fixture {stage} audit write failure.")
        await super().record(values, **identity)

    async def acknowledge(self, receipt: Acknowledgement) -> None:
        if self.failure == "acknowledgement":
            raise RemoteError("Fixture acknowledgement persistence failure.")
        await super().acknowledge(receipt)


async def open_audited_service(
    audit: SQLiteRemoteAudit,
    *targets: RemoteTarget,
) -> tuple[RemoteService, Provider]:
    provider = Provider()
    service = RemoteService(Transport(), provider, provider, audit)
    await service.initialize()
    service.configure(set(targets))
    for item in targets:
        await service.refresh(item)
    return service, provider


async def leave_unknown(service: RemoteService, provider: Provider, item: RemoteTarget):
    operation = service.start(service.prepare(item, ContainerAction.RESTART, "api"))
    await asyncio.wait_for(provider.started.wait(), 2)
    operation.cancel()
    await finish(service)
    assert operation.status is OperationStatus.UNKNOWN
    return operation


def test_recovery_failure_blocks_mutations_but_allows_read_only_refresh(
    tmp_path: Path,
) -> None:
    async def check() -> None:
        item = target()
        service, provider = await open_audited_service(
            FaultingAudit(tmp_path / "audit.db", "recovery"), item
        )
        assert service.freshness(item) == "Current"
        with pytest.raises(RemoteError, match="audit recovery failure"):
            service.prepare(item, ContainerAction.STOP, "api")
        assert not provider.mutations
        await service.shutdown()

    asyncio.run(check())


@pytest.mark.parametrize("stage", ["initial", "final"])
def test_audit_write_failures_fail_closed_and_final_failure_recovers(
    tmp_path: Path,
    stage: str,
) -> None:
    async def check() -> None:
        path = tmp_path / "audit.db"
        item = target()
        service, provider = await open_audited_service(FaultingAudit(path, stage), item)
        operation = service.start(service.prepare(item, ContainerAction.STOP, "api"))
        if stage == "final":
            await asyncio.wait_for(provider.started.wait(), 2)
            with sqlite3.connect(path) as db:
                row = db.execute(
                    "SELECT status, endpoint, daemon_id FROM remote_operations WHERE id = ?",
                    (operation.id,),
                ).fetchone()
            assert row == ("Running", item.endpoint, "fixture-daemon")
        provider.finish.set()
        await finish(service)
        assert bool(provider.mutations) == (stage == "final")
        assert f"{stage} audit write failure" in operation.diagnostic
        with pytest.raises(RemoteError, match="Restart DevFlow"):
            service.prepare(item, ContainerAction.RESTART, "api")
        await service.shutdown()

        restarted, _ = await open_audited_service(SQLiteRemoteAudit(path), item)
        pending = restarted.unresolved(item)
        if stage == "final":
            assert pending and pending.id == operation.id
            with pytest.raises(RemoteError, match="unknown outcome"):
                restarted.prepare(item, ContainerAction.STOP, "api")
        else:
            assert pending is None
            restarted.prepare(item, ContainerAction.STOP, "api")
        await restarted.shutdown()

    asyncio.run(check())


def test_acknowledgement_failure_and_restart_after_success(tmp_path: Path) -> None:
    async def check() -> None:
        path = tmp_path / "audit.db"
        item = target()
        broken = FaultingAudit(path, "acknowledgement")
        service, provider = await open_audited_service(broken, item)
        operation = await leave_unknown(service, provider, item)
        receipt = service.prepare_acknowledgement(item)
        with pytest.raises(RemoteError, match="acknowledgement persistence failure"):
            await service.acknowledge(receipt)
        assert service.unresolved(item).id == operation.id
        await service.shutdown()

        recovered, _ = await open_audited_service(SQLiteRemoteAudit(path), item)
        assert recovered.unresolved(item).id == operation.id
        with sqlite3.connect(path) as db:
            original = db.execute(
                "SELECT * FROM remote_operations WHERE id = ?", (operation.id,)
            ).fetchone()
            assert db.execute(
                "SELECT count(*) FROM remote_operation_acknowledgements"
            ).fetchone() == (0,)
        receipt = recovered.prepare_acknowledgement(item)
        await recovered.acknowledge(receipt)
        assert recovered.unresolved(item) is None
        await recovered.shutdown()

        restarted, _ = await open_audited_service(SQLiteRemoteAudit(path), item)
        assert restarted.unresolved(item) is None
        restarted.prepare(item, ContainerAction.STOP, "api")
        with sqlite3.connect(path) as db:
            assert (
                db.execute(
                    "SELECT * FROM remote_operations WHERE id = ?", (operation.id,)
                ).fetchone()
                == original
            )
            assert db.execute(
                "SELECT operation_id, observed_at, daemon_id, endpoint FROM remote_operation_acknowledgements"
            ).fetchone() == (
                operation.id,
                receipt.observed_at.isoformat(),
                "fixture-daemon",
                item.endpoint,
            )
        await restarted.shutdown()

    asyncio.run(check())


def test_old_audit_schema_migrates_without_losing_history_or_releasing_guard(
    tmp_path: Path,
) -> None:
    async def check() -> None:
        path = tmp_path / "old-audit.db"
        item = target()
        with sqlite3.connect(path) as db:
            db.execute(
                """CREATE TABLE remote_operations (
                    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, environment_id TEXT NOT NULL,
                    endpoint TEXT NOT NULL, compose_project TEXT NOT NULL, service TEXT,
                    action TEXT NOT NULL, started_at TEXT NOT NULL, completed_at TEXT,
                    status TEXT NOT NULL, diagnostic TEXT NOT NULL
                )"""
            )
            time = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
            for id_, status in (
                ("completed", "Completed"),
                ("unknown", "Outcome unknown"),
                ("interrupted", "Running"),
            ):
                db.execute(
                    "INSERT INTO remote_operations VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        id_,
                        item.project_id,
                        item.environment_id,
                        item.endpoint,
                        item.compose.project_name,
                        "api",
                        "Restart",
                        time,
                        time if status != "Running" else None,
                        status,
                        "Original diagnostic",
                    ),
                )
        service, _ = await open_audited_service(SQLiteRemoteAudit(path), item)
        with sqlite3.connect(path) as db:
            rows = {
                row[0]: row[1:]
                for row in db.execute(
                    "SELECT id, status, diagnostic, target_route, daemon_id FROM remote_operations"
                )
            }
        assert rows["completed"] == ("Completed", "Original diagnostic", None, None)
        assert rows["unknown"] == ("Outcome unknown", "Original diagnostic", None, None)
        assert rows["interrupted"][0] == "Outcome unknown"
        assert rows["interrupted"][2:] == (None, None)
        with pytest.raises(RemoteError, match="unknown outcome"):
            service.prepare(item, ContainerAction.STOP, "api")
        with pytest.raises(
            RemoteError, match="could not verify the original Docker target"
        ):
            service.prepare_acknowledgement(item)
        await service.shutdown()

    asyncio.run(check())


def test_acknowledgement_rejects_stale_incorrect_or_ongoing_observations(
    tmp_path: Path,
) -> None:
    async def check() -> None:
        item = target()
        alias = replace(
            target(env="alias"),
            ssh=item.ssh.model_copy(update={"hostname": "alias.example.invalid"}),
        )
        service, provider = await open_audited_service(
            SQLiteRemoteAudit(tmp_path / "audit.db"), item, alias
        )
        operation = await leave_unknown(service, provider, item)
        with pytest.raises(RemoteError, match="Open the original target"):
            service.prepare_acknowledgement(alias)
        current = service.snapshots[item]
        service.snapshots[item] = replace(
            current, observed_at=operation.finished - timedelta(seconds=1)
        )
        with pytest.raises(RemoteError, match="Refresh the original target"):
            service.prepare_acknowledgement(item)
        service.snapshots[item] = replace(current, daemon_id="another-daemon")
        with pytest.raises(RemoteError, match="verify the original Docker daemon"):
            service.prepare_acknowledgement(item)
        service.snapshots[item] = replace(
            current, instances=(Instance("api", "api-1", "restarting"),)
        )
        with pytest.raises(RemoteError, match="evidence of ongoing work"):
            service.prepare_acknowledgement(item)
        service.snapshots[item] = current
        receipt = service.prepare_acknowledgement(item)
        await service.refresh(item)
        with pytest.raises(
            RemoteError, match="observation or unresolved operation changed"
        ):
            await service.acknowledge(receipt)
        assert service.unresolved(item).id == operation.id
        await service.shutdown()

    asyncio.run(check())


def test_config_edits_cannot_bypass_unknown_guard_and_host_key_rotation_can_be_reviewed(
    tmp_path: Path,
) -> None:
    async def check() -> None:
        item = target()
        path = tmp_path / "audit.db"
        service, provider = await open_audited_service(SQLiteRemoteAudit(path), item)
        operation = await leave_unknown(service, provider, item)
        await service.shutdown()
        redirected = replace(
            item,
            compose=item.compose.model_copy(
                update={"project_name": "renamed", "directory": "/new-directory"}
            ),
        )
        alias = replace(
            target(env="alias"),
            ssh=item.ssh.model_copy(update={"hostname": "unrelated.example.invalid"}),
        )
        recovered, _ = await open_audited_service(
            SQLiteRemoteAudit(path), redirected, alias
        )
        for replacement in (redirected, alias):
            with pytest.raises(RemoteError, match="unknown outcome"):
                recovered.prepare(replacement, ContainerAction.STOP, "api")
            with pytest.raises(RemoteError, match="Open the original target"):
                recovered.prepare_acknowledgement(replacement)
        recovered.configure({item})
        recovered.transport.connection.identity = "rotated-and-verified-fixture-key"
        await recovered.refresh(item)
        receipt = recovered.prepare_acknowledgement(item)
        assert (
            receipt.operation_id == operation.id
            and receipt.host_key == "rotated-and-verified-fixture-key"
        )
        await recovered.acknowledge(receipt)
        with sqlite3.connect(path) as db:
            assert db.execute("SELECT host_key FROM remote_operations").fetchone() == (
                "fixture-host",
            )
        await recovered.shutdown()

    asyncio.run(check())


class RestartProvider(Provider):
    def __init__(self, states: tuple[str, ...] = ("running", "exited")) -> None:
        super().__init__()
        self.daemon_id: str | None = "fixture-daemon"
        self.inventory = tuple(
            Instance(
                "api" if index == 1 else "worker",
                f"fixture-{index}",
                state,
                container_id=f"{index:064x}",
            )
            for index, state in enumerate(states, 1)
        )
        self.status_calls = 0
        self.status_failure: int | None = None
        self.mutation_error: RemoteError | None = None

    async def status(self, target, connection) -> Snapshot:
        self.status_calls += 1
        if self.status_calls == self.status_failure:
            raise RemoteError("Fixture status failure.")
        return Snapshot(
            ("api", "worker"), self.inventory, datetime.now(UTC), self.daemon_id
        )

    async def mutate(
        self, target, connection, action, service, *, expected_daemon=None
    ) -> None:
        await super().mutate(
            target, connection, action, service, expected_daemon=expected_daemon
        )
        if self.mutation_error:
            self.inventory = tuple(
                replace(row, state="running") for row in self.inventory
            )
            raise self.mutation_error


async def setup_restart(service: RemoteService, item: RemoteTarget) -> None:
    await service.initialize()
    service.configure({item})
    await service.refresh(item)


@pytest.mark.parametrize("states", [("exited", "exited"), ("exited", "running")])
def test_restart_requires_confirmation_for_the_observed_inventory(
    states: tuple[str, ...],
) -> None:
    async def check() -> None:
        provider, audit = RestartProvider(states), Audit()
        service = RemoteService(Transport(), provider, provider, audit)
        item = target()
        await setup_restart(service, item)
        request = service.prepare(item, ContainerAction.RESTART_PROJECT, None)
        assert request.restart_inventory is not None
        assert tuple(row.state for row in request.restart_inventory.instances) == states
        assert request.restart_inventory.services == ("api", "worker")
        with pytest.raises(RemoteError, match="Confirm the project restart"):
            service.start(request)
        token = service.confirm_restart(request)
        operation = service.start(request, token)
        with pytest.raises(RemoteError, match="already active"):
            service.prepare(item, ContainerAction.RESTART, "api")
        await asyncio.wait_for(provider.started.wait(), 2)
        assert audit.rows[0][-2] == "Running"
        assert provider.status_calls == 2
        provider.finish.set()
        await finish(service)
        assert operation.status is OperationStatus.COMPLETED
        assert operation.restart_status_verified is True
        assert provider.status_calls == 3
        assert provider.mutations == [(item, ContainerAction.RESTART_PROJECT, None)]
        with pytest.raises(RemoteError, match="Confirm the project restart"):
            service.start(request, token)
        await service.shutdown()

    asyncio.run(check())


@pytest.mark.parametrize("executable", ["docker-compose", "docker compose"])
def test_project_restart_uses_native_restart_without_service(executable: str) -> None:
    async def check() -> None:
        provider, connection = DockerCompose(), CapturedConnection()
        item = target(executable=executable)
        await provider.mutate(item, connection, ContainerAction.RESTART_PROJECT, None)
        assert connection.commands == [(compose_command(item, "restart"), True)]
        with pytest.raises(RemoteError, match="whole Compose project"):
            await provider.mutate(
                item, connection, ContainerAction.RESTART_PROJECT, "api"
            )
        assert len(connection.commands) == 1

    asyncio.run(check())


@pytest.mark.parametrize(
    "change", ["new-container", "state", "daemon", "stale", "session"]
)
def test_changed_or_stale_restart_review_cannot_be_confirmed(change: str) -> None:
    async def check() -> None:
        provider, transport = RestartProvider(), Transport()
        service = RemoteService(transport, provider, provider, Audit())
        item = target()
        await setup_restart(service, item)
        request = service.prepare(item, ContainerAction.RESTART_PROJECT, None)
        first, second = provider.inventory
        if change == "new-container":
            provider.inventory = (replace(first, container_id="f" * 64), second)
        elif change == "state":
            provider.inventory = (first, replace(second, state="running"))
        elif change == "daemon":
            provider.daemon_id = "other-daemon"
        elif change == "session":
            await service.disconnect(item)
            transport.connection = CapturedConnection()
        await service.refresh(item)
        if change == "stale":
            service.snapshots[item] = replace(
                service.snapshots[item],
                observed_at=datetime.now(UTC) - timedelta(minutes=5),
            )
        with pytest.raises(RemoteError, match="confirm again|Refresh current"):
            service.confirm_restart(request)
        assert not provider.mutations
        await service.shutdown()

    asyncio.run(check())


def test_restart_rechecks_inventory_after_initial_audit() -> None:
    class InventoryChanged(Audit):
        async def record(self, values: tuple, **identity) -> None:
            await super().record(values, **identity)
            if values[-2] == "Running":
                provider.inventory = provider.inventory[:1]

    provider = RestartProvider()

    async def check() -> None:
        service = RemoteService(Transport(), provider, provider, InventoryChanged())
        item = target()
        await setup_restart(service, item)
        request = service.prepare(item, ContainerAction.RESTART_PROJECT, None)
        operation = service.start(request, service.confirm_restart(request))
        await finish(service)
        assert operation.status is OperationStatus.FAILED
        assert "inventory changed" in operation.diagnostic
        assert service.snapshots[item].instances == provider.inventory
        assert not provider.mutations
        await service.shutdown()

    asyncio.run(check())


def test_project_restart_confirmation_expires_before_dispatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 0.0
    monkeypatch.setattr("devflow.application.remote.monotonic", lambda: now)

    class SlowAudit(Audit):
        async def record(self, values: tuple, **identity) -> None:
            nonlocal now
            await super().record(values, **identity)
            now += 60

    async def check() -> None:
        provider = RestartProvider()
        service = RemoteService(Transport(), provider, provider, SlowAudit())
        item = target()
        await setup_restart(service, item)
        request = service.prepare(item, ContainerAction.RESTART_PROJECT, None)
        operation = service.start(request, service.confirm_restart(request))
        await finish(service)
        assert "confirmation expired" in operation.diagnostic
        assert not provider.mutations
        await service.shutdown()

    asyncio.run(check())


@pytest.mark.parametrize("executable", ["docker-compose", "docker compose"])
def test_partial_restart_failure_persists_unknown_and_blocks_another_action(
    tmp_path, executable
) -> None:
    async def check() -> None:
        path = tmp_path / "restart.sqlite3"
        provider = RestartProvider()
        item = target(executable=executable)
        if executable == "docker-compose":
            provider.daemon_id = None
        provider.mutation_error = RemoteError("Restart exited nonzero.", exit_code=1)
        provider.finish.set()
        service = RemoteService(
            Transport(), provider, provider, SQLiteRemoteAudit(path)
        )
        await setup_restart(service, item)
        request = service.prepare(item, ContainerAction.RESTART_PROJECT, None)
        operation = service.start(request, service.confirm_restart(request))
        await finish(service)
        assert operation.status is OperationStatus.UNKNOWN
        assert "Some containers may have changed state" in operation.diagnostic
        assert operation.restart_status_verified is True
        assert all(row.state == "running" for row in service.snapshots[item].instances)
        await service.shutdown()

        service = RemoteService(
            Transport(), provider, provider, SQLiteRemoteAudit(path)
        )
        await setup_restart(service, item)
        assert service.unresolved(item).id == operation.id
        with pytest.raises(RemoteError, match="previous unknown outcome"):
            service.prepare(item, ContainerAction.STOP, "api")
        if executable == "docker-compose":
            with pytest.raises(
                RemoteError, match="could not verify the original Docker target"
            ):
                service.prepare_acknowledgement(item)
        await service.shutdown()

    asyncio.run(check())


@pytest.mark.parametrize("stage", ["initial", "final"])
def test_project_restart_audit_failure_remains_fail_closed(tmp_path, stage) -> None:
    async def check() -> None:
        path = tmp_path / "restart.sqlite3"
        provider = RestartProvider()
        service = RemoteService(
            Transport(), provider, provider, FaultingAudit(path, stage)
        )
        item = target()
        await setup_restart(service, item)
        request = service.prepare(item, ContainerAction.RESTART_PROJECT, None)
        operation = service.start(request, service.confirm_restart(request))
        provider.finish.set()
        await finish(service)
        assert bool(provider.mutations) == (stage == "final")
        assert f"{stage} audit write failure" in operation.diagnostic
        with pytest.raises(RemoteError, match="Restart DevFlow"):
            service.prepare(item, ContainerAction.RESTART, "api")
        await service.shutdown()

    asyncio.run(check())


@pytest.mark.parametrize("stage", ["before", "after"])
def test_restart_status_refresh_failure_is_not_verification(stage: str) -> None:
    async def check() -> None:
        provider = RestartProvider()
        provider.status_failure = 2 if stage == "before" else 3
        service = RemoteService(Transport(), provider, provider, Audit())
        item = target()
        await setup_restart(service, item)
        request = service.prepare(item, ContainerAction.RESTART_PROJECT, None)
        operation = service.start(request, service.confirm_restart(request))
        provider.finish.set()
        await finish(service)
        assert operation.status is (
            OperationStatus.FAILED if stage == "before" else OperationStatus.COMPLETED
        )
        assert "Fixture status failure." in operation.diagnostic
        assert service.freshness(item) == "Stale"
        assert bool(provider.mutations) == (stage == "after")
        assert operation.restart_status_verified is (
            None if stage == "before" else False
        )
        await service.shutdown()

    asyncio.run(check())


def test_cancelled_subscription_rejects_late_records_after_scope_switch() -> None:
    class LateProvider(Provider):
        def __init__(self) -> None:
            super().__init__()
            self.receivers = asyncio.Queue()
            self.late = asyncio.Event()

        async def logs(self, target, connection, service, consume) -> None:
            consume(LogRecord(service or "replica-one", "Buffered line"))
            await self.receivers.put(consume)
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                consume(LogRecord("replica-one", "Delayed cancellation output"))
                self.late.set()

    async def check() -> None:
        provider = LateProvider()
        service = RemoteService(Transport(), provider, provider, Audit())
        item = target()
        await setup_restart(service, item)
        first = service.stream(item, None)
        emit_late = await asyncio.wait_for(provider.receivers.get(), 2)
        first.cancel()
        second = service.stream(item, "api")
        await asyncio.wait_for(provider.receivers.get(), 2)
        await asyncio.wait_for(provider.late.wait(), 2)
        emit_late(LogRecord("replica-one", "Delayed after shutdown"))
        await first.task
        assert first.message == "Log stream stopped."
        assert [row.text for row in first.buffer.records] == ["Buffered line"]
        assert [row.source for row in second.buffer.records] == ["api"]
        assert not provider.mutations
        await service.disconnect(item)
        await second.task
        assert not second.active
        await service.shutdown()

    asyncio.run(check())


def test_remove_volumes_confirmation_identifies_client_and_affected_resources() -> None:
    """Understandable as a normal end-of-session action (frames it against
    the user's own `docker-compose down -v` habit) while still naming the
    destructive consequence and listing exactly what this client's
    observed services/containers are, not a generic warning alone."""
    from devflow.application.remote import Mutation
    from devflow.presentation.remote_dialogs import remove_volumes_text

    item = target()
    mutation = Mutation(
        item, "fixture-host", ContainerAction.REMOVE_VOLUMES, None, None
    )
    snapshot = Snapshot(
        ("api", "worker"),
        (
            Instance("api", "demo-api-1", "running", container_id="c1"),
            Instance("worker", "demo-worker-1", "exited", container_id="c2"),
        ),
        datetime.now(UTC),
        "fixture-daemon",
    )

    text = remove_volumes_text(mutation, snapshot)
    assert "docker-compose down -v" in text
    assert "api" in text and "worker" in text
    assert "demo-api-1" in text and "demo-worker-1" in text
    assert "another client" in text
    assert "may permanently erase" in text

    # Without a snapshot (e.g. not yet refreshed), it still identifies the
    # client and stays destructive, just without a resource list.
    assert "may permanently erase" in remove_volumes_text(mutation)
