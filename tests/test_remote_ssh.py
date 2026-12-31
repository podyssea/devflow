import asyncio
import runpy
from pathlib import Path
from unittest.mock import Mock

import asyncssh
import pytest

from devflow.application.logs import LogBuffer
from devflow.application.remote import RemoteService
from devflow.domain.remote import (
    ComposeSettings,
    ConnectionState,
    ContainerAction,
    LogSettings,
    OperationStatus,
    RemoteTarget,
    SSHSettings,
)
from devflow.integrations.compose import DockerCompose
from devflow.integrations.remote_contracts import RemoteError
from devflow.integrations.ssh import AsyncSSHTransport, SSHConnection
from devflow.persistence.remote_audit import SQLiteRemoteAudit

DEMO = runpy.run_path(str(Path(__file__).parents[1] / "examples" / "remote_demo.py"))


class Credentials:
    def __init__(self) -> None:
        self.lookups: list[str] = []
        self.secret = "synthetic-passphrase"

    async def get(self, reference: str) -> str:
        self.lookups.append(reference)
        return self.secret


def settings(tmp_path: Path, port: int, **extra) -> SSHSettings:
    return SSHSettings(
        hostname="127.0.0.1",
        port=port,
        username="demo",
        known_hosts=str(tmp_path / "known_hosts"),
        auth="key_file",
        key_file=str(tmp_path / "demo-client"),
        **extra,
    )


def test_trusted_ssh_reuse_disconnect_and_keychain_resolution(tmp_path: Path) -> None:
    async def check() -> None:
        server, fixture, key_file = await DEMO["start_server"](tmp_path)
        agent = Credentials()
        key = asyncssh.read_private_key(key_file)
        key_file.write_bytes(key.export_private_key(passphrase=agent.secret))
        transport = AsyncSSHTransport(agent)
        target = settings(tmp_path, server.get_port(), passphrase_ref="test-passphrase")
        async with server:
            first = await transport.connect(target)
            assert first is await transport.connect(target)
            assert agent.lookups == ["test-passphrase"]
            assert (
                await first.capture(
                    "cd /fixture && docker compose --project-name demo --file /fixture/compose.yaml config --services"
                )
                == b"api\nworker\n"
            )
            compose_target = RemoteTarget(
                "fixture",
                "remote",
                "Fixture",
                target,
                ComposeSettings(
                    directory="/fixture",
                    files=("compose.yaml",),
                    project_name="demo",
                    mutations_active=True,
                ),
                LogSettings(),
            )
            snapshot = await DockerCompose().status(compose_target, first)
            assert snapshot.daemon_id == "fixture-daemon"
            assert [row.state for row in snapshot.instances] == [
                "running",
                "running",
                "exited",
            ]
            await transport.disconnect(target)
            assert transport.state(target) is ConnectionState.DISCONNECTED
            assert first.connection.is_closed()
            assert fixture.channels == 0
            await transport.shutdown()

    asyncio.run(check())


@pytest.mark.parametrize(
    ("diagnostic", "mutation", "flag", "container_id"),
    [
        (b"Error: No such option: --all", False, "--all", None),
        (b"unknown flag: --format", False, "--format", None),
        (b"unknown shorthand flag: 'q' in -q", False, "-q", None),
        (b"Error: No such object: abcdef123456", False, None, "abcdef123456"),
        (
            b"permission denied: synthetic-token\nunknown flag: --format",
            False,
            None,
            None,
        ),
        (b"unknown flag: --format", True, None, None),
    ],
)
def test_capture_classifies_only_known_diagnostics_without_exposing_stderr(
    monkeypatch: pytest.MonkeyPatch,
    diagnostic: bytes,
    mutation: bool,
    flag: str | None,
    container_id: str | None,
) -> None:
    async def execute(_command, collect, **_options):
        collect("stderr", diagnostic[:10])
        collect("stderr", diagnostic[10:])
        raise RemoteError("Remote command exited with status 1.", exit_code=1)

    connection = SSHConnection(Mock(), 1, ("synthetic-token",))
    monkeypatch.setattr(connection, "_execute", execute)
    with pytest.raises(
        RemoteError, match="^Remote command exited with status 1.$"
    ) as caught:
        asyncio.run(connection.capture("synthetic status", mutation=mutation))
    assert caught.value.unsupported_option == flag
    assert caught.value.missing_container_id == container_id


@pytest.mark.parametrize("trust", ["unknown", "changed", "wrong-port"])
def test_unknown_changed_and_wrong_port_host_keys(tmp_path: Path, trust: str) -> None:
    async def check() -> None:
        server, _, key_file = await DEMO["start_server"](tmp_path)
        target = settings(tmp_path, server.get_port())
        path = tmp_path / "known_hosts"
        line = path.read_bytes()
        if trust == "unknown":
            path.write_text("")
        elif trust == "changed":
            replacement = asyncssh.generate_private_key("ssh-ed25519")
            path.write_bytes(line.split()[0] + b" " + replacement.export_public_key())
        else:
            path.write_bytes(b"127.0.0.1 " + line.split(b" ", 1)[1])
        transport = AsyncSSHTransport(Credentials())
        async with server:
            with pytest.raises(RemoteError, match="unknown|did not match"):
                await transport.connect(target)
            assert transport.state(target) is ConnectionState.DISCONNECTED
            assert key_file.exists()
        await transport.shutdown()

    asyncio.run(check())


def test_authentication_rejection_and_connect_timeout(tmp_path: Path) -> None:
    async def check() -> None:
        server, _, key_path = await DEMO["start_server"](tmp_path)
        key_path.write_bytes(
            asyncssh.generate_private_key("ssh-ed25519").export_private_key()
        )
        transport = AsyncSSHTransport(Credentials())
        async with server:
            with pytest.raises(RemoteError, match="authentication was rejected"):
                await transport.connect(settings(tmp_path, server.get_port()))

        async def stall(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            try:
                await reader.read()
            finally:
                writer.close()
                await writer.wait_closed()

        blackhole = await asyncio.start_server(stall, "127.0.0.1", 0)
        async with blackhole:
            port = blackhole.sockets[0].getsockname()[1]
            path = tmp_path / "known_hosts"
            _, key = path.read_bytes().split(b" ", 1)
            path.write_bytes(f"[127.0.0.1]:{port} ".encode() + key)
            with pytest.raises(RemoteError, match="connection timed out") as captured:
                await transport.connect(settings(tmp_path, port, connect_timeout=0.1))
            assert captured.value.transient
        await transport.shutdown()

    asyncio.run(check())


def test_stream_redaction_command_timeout_and_remote_disconnection(
    tmp_path: Path,
) -> None:
    async def check() -> None:
        server, fixture, _ = await DEMO["start_server"](tmp_path)
        target = settings(tmp_path, server.get_port(), command_timeout=0.12)
        transport = AsyncSSHTransport(Credentials())
        prefix = "cd /fixture && docker compose --project-name demo --file /fixture/compose.yaml "
        async with server:
            connection = await transport.connect(target)
            with pytest.raises(RemoteError, match="command timed out") as captured:
                await connection.capture(prefix + "stop api", mutation=True)
            assert captured.value.unknown

            output: list[str] = []
            seen = asyncio.Event()

            def consume(_source: str, text: str) -> None:
                output.append(text)
                if "[redacted]" in text:
                    seen.set()

            stream = asyncio.create_task(
                connection.stream(
                    prefix + "logs --follow --timestamps --no-color --tail 4 api",
                    consume,
                )
            )
            await asyncio.wait_for(seen.wait(), 2)
            assert "Traceback" in "".join(output)
            assert "synthetic-fixture-token" not in "".join(output)
            await transport.disconnect(target)
            with pytest.raises(RemoteError, match="closed") as error:
                await asyncio.wait_for(stream, 2)
            assert error.value.transient
            assert transport.state(target) is ConnectionState.DISCONNECTED
            async with asyncio.timeout(2):
                while fixture.channels:
                    await asyncio.sleep(0.01)
            await transport.shutdown()

    asyncio.run(check())


def test_combined_observation_cancels_without_changing_loopback_compose_state(
    tmp_path: Path,
) -> None:
    async def check() -> None:
        server, fixture, _ = await DEMO["start_server"](tmp_path)
        transport = AsyncSSHTransport(Credentials())
        ssh = settings(tmp_path, server.get_port())
        target = RemoteTarget(
            "fixture",
            "remote",
            "Fixture",
            ssh,
            ComposeSettings(
                directory="/fixture",
                files=("compose.yaml",),
                project_name="demo",
                mutations_active=True,
            ),
            LogSettings(),
        )
        async with server:
            connection = await transport.connect(ssh)
            compose = DockerCompose()
            before = await compose.status(target, connection)
            buffer = LogBuffer()
            stream = asyncio.create_task(
                compose.logs(target, connection, None, buffer.append)
            )
            try:
                async with asyncio.timeout(2):
                    while len(buffer.parser.detected) < 2:
                        await asyncio.sleep(0.01)
                assert {trace.source for trace in buffer.parser.detected} == {
                    "demo-api-1",
                    "demo-api-2",
                }
                assert any(not item.identified for item in buffer.records)
                assert any("[redacted]" in item.text for item in buffer.records)
            finally:
                stream.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await stream
            after = await compose.status(target, connection)
            assert before.instances == after.instances
            async with asyncio.timeout(2):
                while fixture.channels:
                    await asyncio.sleep(0.01)
            await transport.shutdown()

    asyncio.run(check())


def test_confirmed_project_restart_on_loopback_compose(tmp_path: Path) -> None:
    async def check() -> None:
        server, fixture, _ = await DEMO["start_server"](tmp_path)
        ssh = settings(tmp_path, server.get_port())
        target = RemoteTarget(
            "fixture",
            "remote",
            "Fixture",
            ssh,
            ComposeSettings(
                directory="/fixture",
                files=("compose.yaml",),
                project_name="demo",
                mutations_active=True,
            ),
            LogSettings(),
        )
        compose = DockerCompose()
        service = RemoteService(
            AsyncSSHTransport(Credentials()),
            compose,
            compose,
            SQLiteRemoteAudit(tmp_path / "audit.db"),
        )
        async with server:
            try:
                await service.initialize()
                service.configure({target})
                await service.refresh(target)
                assert fixture.states == {"api": "running", "worker": "exited"}
                request = service.prepare(target, ContainerAction.RESTART_PROJECT, None)
                assert request.daemon_id == "fixture-daemon"
                operation = service.start(request, service.confirm_restart(request))
                async with asyncio.timeout(3):
                    while service.active:
                        await asyncio.sleep(0.01)
                assert operation.status is OperationStatus.COMPLETED
                assert operation.restart_status_verified is True
                assert fixture.states == {"api": "running", "worker": "running"}
                assert all(
                    row.state == "running"
                    for row in service.snapshots[target].instances
                )
            finally:
                await service.shutdown()

    asyncio.run(check())


def test_authentication_with_disposable_ssh_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import shutil
    import tempfile

    if shutil.which("ssh-agent") is None or shutil.which("ssh-add") is None:
        pytest.skip("OpenSSH agent tools are required for this integration test.")

    async def check() -> None:
        server, _, key_path = await DEMO["start_server"](tmp_path)
        with tempfile.TemporaryDirectory(
            prefix="devflow-agent-", dir="/tmp"
        ) as directory:
            socket = Path(directory) / "agent"
            agent = await asyncio.create_subprocess_exec(
                "ssh-agent",
                "-D",
                "-a",
                str(socket),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            async with server:
                transport = AsyncSSHTransport(Credentials())
                try:
                    async with asyncio.timeout(3):
                        while not socket.exists():
                            await asyncio.sleep(0.01)
                    monkeypatch.setenv("SSH_AUTH_SOCK", str(socket))
                    add = await asyncio.create_subprocess_exec(
                        "ssh-add",
                        str(key_path),
                        env={**os.environ, "SSH_AUTH_SOCK": str(socket)},
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.DEVNULL,
                    )
                    assert await add.wait() == 0
                    target = SSHSettings(
                        hostname="127.0.0.1",
                        port=server.get_port(),
                        username="demo",
                        known_hosts=str(tmp_path / "known_hosts"),
                        auth="agent",
                    )
                    assert (await transport.connect(target)).identity.startswith(
                        "SHA256:"
                    )
                finally:
                    await transport.shutdown()
                    agent.terminate()
                    await agent.wait()

    asyncio.run(check())
