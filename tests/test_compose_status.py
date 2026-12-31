import asyncio
import json
import shlex
from collections import deque
from dataclasses import replace

import pytest

from devflow.domain.remote import (
    ComposeSettings,
    LogSettings,
    RemoteTarget,
    SSHSettings,
)
from devflow.integrations.compose import DAEMON_MISMATCH_EXIT, DockerCompose
from devflow.integrations.remote_contracts import RemoteError

# Synthetic reconstruction of the options observed in standalone Compose 1.23.1.
LEGACY_HELP = b"""List containers.

Usage: ps [options] [SERVICE...]

Options:
    -q, --quiet     Only display IDs
    --services      Display services
    --filter KEY=VAL   Filter services by a property
"""
MODERN_HELP = b"""Options:
  -a, --all            Show all containers
      --format string  Format output
  -q, --quiet          Only display IDs
"""
FIRST = "a" * 64
SECOND = "b" * 64
THIRD = "c" * 64


def target(executable: str = "docker-compose") -> RemoteTarget:
    return RemoteTarget(
        "fixture",
        "legacy",
        "Fixture",
        SSHSettings(
            hostname="127.0.0.1", username="fixture", known_hosts="known_hosts"
        ),
        ComposeSettings(
            executable=executable,
            directory="/fixture",
            files=("base.yaml", "override.yaml"),
            project_name="demo",
            mutations_active=True,
        ),
        LogSettings(),
    )


def instance(name: str, state: str, **fields: str) -> bytes:
    return json.dumps(
        {"Service": "api", "Name": name, "State": state, **fields}
    ).encode()


class Connection:
    identity = "fixture-host"

    def __init__(self) -> None:
        self.commands: list[str] = []
        self.help = LEGACY_HELP
        self.services = b"api\nworker\n"
        self.quiet: deque[bytes | RemoteError] = deque([b""])
        self.structured: bytes | RemoteError = b"[]"
        self.status: dict[str, bytes | RemoteError] = {}
        self.health: dict[str, bytes | RemoteError] = {}
        self.daemon = b"fixture-daemon\n"

    async def capture(self, command: str, *, mutation: bool = False) -> bytes:
        assert not mutation
        self.commands.append(command)
        parts = shlex.split(command)
        if command.endswith("ps --help"):
            result = self.help
        elif command.endswith("config --services"):
            result = self.services
        elif command.endswith(("ps --all --format json", "ps --all --format json )")):
            result = self.structured
        elif parts[-3:] == ["info", "--format", "{{.ID}}"]:
            result = self.daemon
        elif parts[-2:] in (["ps", "-q"], ["ps", "--quiet"]) or parts[-3:] == [
            "ps",
            "-q",
            "--all",
        ]:
            result = self.quiet.popleft()
        else:
            assert parts[3:8] == [
                "docker",
                "inspect",
                "--type",
                "container",
                "--format",
            ]
            template, container_id = parts[8:]
            if ".State.Health.Status" in template:
                assert ".Config" not in template
                result = self.health.get(container_id, b"null")
            else:
                assert ".State.Status" in template and ".Name" in template
                assert ".Config.Env" not in template
                assert "com.docker.compose.service" in template
                assert "com.docker.compose.project" in template
                result = self.status[container_id]
        if isinstance(result, RemoteError):
            raise result
        return result

    def count(self, suffix: str) -> int:
        return sum(command.endswith(suffix) for command in self.commands)


def test_legacy_exit_replicas_optional_fields_and_configured_services() -> None:
    connection = Connection()
    connection.quiet = deque([f"{FIRST}\n{SECOND}\n{THIRD}\n".encode()])
    connection.status = {
        FIRST: instance("/api-1", "exited", Project="demo"),
        SECOND: instance("/api-2", "running"),
        THIRD: instance("/api-3", "running", Project="demo"),
    }
    connection.health[THIRD] = b'"healthy"'
    snapshot = asyncio.run(DockerCompose().status(target(), connection))
    assert snapshot.services == ("api", "worker")
    assert [(row.name, row.state, row.health) for row in snapshot.instances] == [
        ("api-1", "exited", None),
        ("api-2", "running", None),
        ("api-3", "running", "healthy"),
    ]
    assert snapshot.daemon_id is None
    assert connection.count("ps -q") == 1
    assert not any(
        "--format json" in cmd or "ps -q --all" in cmd for cmd in connection.commands
    )
    assert not any(" info " in cmd for cmd in connection.commands)


@pytest.mark.parametrize("services", [b"", b"api\n"])
def test_empty_legacy_listing_still_reports_configured_services(
    services: bytes,
) -> None:
    connection = Connection()
    connection.services = services
    snapshot = asyncio.run(DockerCompose().status(target(), connection))
    assert snapshot.services == (("api",) if services else ())
    assert snapshot.instances == ()
    assert len(connection.commands) == 3


@pytest.mark.parametrize("array", [True, False])
def test_modern_structured_status_preserves_daemon_guard(array: bool) -> None:
    connection = Connection()
    connection.help = MODERN_HELP
    rows = (instance("api-1", "running", Health="healthy"), instance("api-2", "exited"))
    connection.structured = b"[" + b",".join(rows) + b"]" if array else b"\n".join(rows)
    snapshot = asyncio.run(DockerCompose().status(target("docker compose"), connection))
    assert snapshot.daemon_id == "fixture-daemon"
    assert [row.state for row in snapshot.instances] == ["running", "exited"]
    assert '[ "$daemon_id" = fixture-daemon ]' in connection.commands[-1]
    assert connection.count("ps --all --format json )") == 1
    assert connection.count("ps -q") == 0


@pytest.mark.parametrize(
    "raw", [b"abc", b"--help", b"caf\xc3\xa9", b"a" * 65, f"{FIRST} {FIRST}".encode()]
)
def test_legacy_rejects_malformed_ids_before_any_inspection(raw: bytes) -> None:
    connection = Connection()
    connection.quiet = deque([raw])
    with pytest.raises(RemoteError, match="container IDs"):
        asyncio.run(DockerCompose().status(target(), connection))
    assert len(connection.commands) == 3


@pytest.mark.parametrize(
    ("status", "health"),
    [
        (b"{}", b"null"),
        (b"[]", b"null"),
        (instance("api-1", "unparseable"), b"null"),
        (instance("api-1", "running", Project="other"), b"null"),
        (instance("api-1", "running"), b""),
        (instance("api-1", "running"), b'"unparseable"'),
    ],
)
def test_incomplete_legacy_observation_fails(status: bytes, health: bytes) -> None:
    connection = Connection()
    connection.quiet = deque([FIRST.encode()])
    connection.status[FIRST] = status
    connection.health[FIRST] = health
    with pytest.raises(RemoteError):
        asyncio.run(DockerCompose().status(target(), connection))
    assert connection.count("ps -q") == 1


@pytest.mark.parametrize("raw", [b'{"Message":"offline"}', b"[1]", b"broken json"])
def test_malformed_modern_status_does_not_fall_back(raw: bytes) -> None:
    connection = Connection()
    connection.help = MODERN_HELP
    connection.structured = raw
    with pytest.raises(RemoteError, match="status format"):
        asyncio.run(DockerCompose().status(target(), connection))
    assert connection.count("ps -q") == 0


def test_disappearing_container_restarts_observation_from_latest_listing() -> None:
    connection = Connection()
    connection.quiet = deque([f"{FIRST}\n{SECOND}\n".encode(), THIRD.encode()])
    connection.status = {
        FIRST: instance("old", "exited"),
        SECOND: instance("gone", "exited"),
        THIRD: instance("new", "running"),
    }
    connection.health[SECOND] = RemoteError(
        "No such container", missing_container_id=SECOND
    )
    snapshot = asyncio.run(DockerCompose().status(target(), connection))
    assert [row.name for row in snapshot.instances] == ["new"]
    assert connection.count("ps -q") == 2


def test_container_disappearance_can_confirm_an_empty_listing() -> None:
    connection = Connection()
    connection.quiet = deque([FIRST.encode(), b""])
    connection.status[FIRST] = RemoteError(
        "No such container", missing_container_id=FIRST
    )
    snapshot = asyncio.run(DockerCompose().status(target(), connection))
    assert snapshot.services == ("api", "worker")
    assert snapshot.instances == ()
    assert connection.count("ps -q") == 2


@pytest.mark.parametrize(("missing", "attempts"), [(FIRST, 2), (SECOND, 1)])
def test_disappearance_recovery_is_bounded_and_scoped(
    missing: str, attempts: int
) -> None:
    connection = Connection()
    connection.quiet = deque([FIRST.encode(), FIRST.encode()])
    connection.status[FIRST] = RemoteError(
        "No such container", missing_container_id=missing
    )
    with pytest.raises(RemoteError, match="disappeared|No such container"):
        asyncio.run(DockerCompose().status(target(), connection))
    assert connection.count("ps -q") == attempts


@pytest.mark.parametrize(
    ("message", "attributes"),
    [
        ("Permission denied", {"exit_code": 1}),
        ("Cannot connect to the Docker daemon", {"exit_code": 1}),
        ("SSH authentication was rejected", {}),
        ("SSH channel closed", {"transient": True}),
        ("Remote command timed out", {}),
    ],
)
@pytest.mark.parametrize("modern", [True, False])
def test_operational_failures_never_trigger_a_fallback(
    message: str, attributes: dict[str, bool | int], modern: bool
) -> None:
    connection = Connection()
    error = RemoteError(message, **attributes)
    if modern:
        connection.help = MODERN_HELP
        connection.structured = error
    else:
        connection.quiet = deque([FIRST.encode()])
        connection.status[FIRST] = error
    with pytest.raises(RemoteError) as caught:
        asyncio.run(DockerCompose().status(target(), connection))
    assert caught.value is error
    assert connection.count("ps --help") == 1
    assert connection.count("ps -q") == (0 if modern else 1)


def test_status_capability_cache_tracks_session_and_compose_route() -> None:
    async def check() -> None:
        provider = DockerCompose()
        connection = Connection()
        item = target()
        assert item.compose is not None
        connection.quiet = deque([b""] * 4)
        await provider.status(item, connection)
        await provider.status(item, connection)
        assert connection.count("ps --help") == 1
        await provider.status(
            replace(
                item,
                compose=item.compose.model_copy(
                    update={"files": tuple(reversed(item.compose.files))}
                ),
            ),
            connection,
        )
        await provider.status(
            replace(
                item,
                compose=item.compose.model_copy(
                    update={"binary": "/fixture/alternate-compose"}
                ),
            ),
            connection,
        )
        assert connection.count("ps --help") == 3
        replacement = Connection()
        await provider.status(item, replacement)
        assert replacement.count("ps --help") == 1

    asyncio.run(check())


def test_status_option_mismatch_invalidates_cache_and_reprobes_on_next_refresh() -> (
    None
):
    async def check() -> None:
        provider = DockerCompose()
        connection = Connection()
        item = target()
        connection.help = MODERN_HELP
        await provider.status(item, connection)
        connection.structured = RemoteError(
            "Remote command exited", exit_code=1, unsupported_option="--format"
        )
        connection.help = LEGACY_HELP
        with pytest.raises(RemoteError, match="Refresh to detect"):
            await provider.status(item, connection)
        assert connection.count("ps -q") == 0
        assert connection.count("ps --help") == 1
        await provider.status(item, connection)
        assert connection.count("ps -q") == 1
        assert connection.count("ps --help") == 2

    asyncio.run(check())


def test_daemon_route_mismatch_reprobes_capabilities_on_next_refresh() -> None:
    async def check() -> None:
        provider = DockerCompose()
        connection = Connection()
        connection.help = MODERN_HELP
        item = target("docker compose")
        connection.structured = RemoteError(
            "Daemon changed", exit_code=DAEMON_MISMATCH_EXIT
        )
        with pytest.raises(RemoteError, match="Docker daemon changed"):
            await provider.status(item, connection)
        connection.structured = b"[]"
        await provider.status(item, connection)
        assert connection.count("ps --help") == 2
        assert connection.count("ps -q") == 0

    asyncio.run(check())
