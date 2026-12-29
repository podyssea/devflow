import asyncio
import os
import re
from collections.abc import Callable
from pathlib import Path

import asyncssh

from devflow.domain.remote import ConnectionState, SSHSettings
from devflow.integrations.redaction import StreamRedactor
from devflow.integrations.remote_contracts import CredentialStore, RemoteError

READ_BYTES = 4096
CAPTURE_LIMIT = 1024 * 1024
DIAGNOSTIC_LIMIT = 4096
CLOSE_TIMEOUT = 2
UNSUPPORTED_OPTION = re.compile(
    rb"(?:Error:\s*)?(?:unknown (?:flag|option)|no such option|unrecognized (?:option|argument)s?):"
    rb"\s*['\x22]?(--[a-z][a-z-]*|-[a-zA-Z])['\x22]?",
    re.IGNORECASE,
)
UNSUPPORTED_SHORTHAND = re.compile(
    rb"unknown shorthand flag: '([a-zA-Z])' in -[a-zA-Z]+"
)
MISSING_CONTAINER = re.compile(
    rb"(?:Error(?: response from daemon)?:\s*)?No such (?:object|container):\s*([0-9a-f]{12,64})",
    re.IGNORECASE,
)


def trusted_keys(settings: SSHSettings) -> tuple:
    endpoint = (
        settings.hostname
        if settings.port == 22
        else f"[{settings.hostname}]:{settings.port}"
    )
    try:
        lines = Path(settings.known_hosts).read_text(encoding="utf-8").splitlines()
        pinned = []
        for line in lines:
            fields = line.split()
            if not fields or line.lstrip().startswith("#"):
                continue
            if fields[0] == "@revoked":
                continue
            if fields[0].startswith("@"):
                continue
            patterns = fields[0].lower().split(",")
            if endpoint.lower() in patterns or fields[0].startswith("|1|"):
                pinned.append(line)
        keys = asyncssh.import_known_hosts("\n".join(pinned)).match(endpoint, "", None)[
            0
        ]
        all_hosts = asyncssh.import_known_hosts("\n".join(lines))
        revoked = all_hosts.match(endpoint, "", None)[2]
        if settings.port != 22:
            revoked += all_hosts.match(settings.hostname, "", None)[2]
    except (OSError, ValueError, asyncssh.Error):
        raise RemoteError(
            "Could not read the configured known_hosts file. Check its path and format."
        ) from None
    if not keys:
        raise RemoteError(
            "SSH host is unknown. Verify its fingerprint independently and enroll it in known_hosts."
        )
    return keys, [], revoked


async def _close_channel(process: asyncssh.SSHClientProcess[bytes]) -> None:
    process.close()
    try:
        async with asyncio.timeout(CLOSE_TIMEOUT):
            await process.wait_closed()
    except (TimeoutError, asyncssh.Error, OSError):
        pass


class SSHConnection:
    def __init__(
        self,
        connection: asyncssh.SSHClientConnection,
        timeout: float,
        secrets: tuple[str, ...],
    ) -> None:
        self.connection = connection
        self.timeout = timeout
        self._secrets = secrets
        key = connection.get_server_host_key()
        if key is None:
            raise RemoteError("The SSH server did not present a verified host key.")
        self.identity = key.get_fingerprint()

    async def capture(self, command: str, *, mutation: bool = False) -> bytes:
        output = bytearray()
        diagnostic = bytearray()

        def collect(source: str, chunk: bytes) -> None:
            if source == "stdout":
                output.extend(chunk)
                if len(output) > CAPTURE_LIMIT:
                    raise RemoteError(
                        "Remote command output exceeded the capture limit.",
                        unknown=mutation,
                    )
            elif not mutation and len(diagnostic) < DIAGNOSTIC_LIMIT:
                diagnostic.extend(chunk[: DIAGNOSTIC_LIMIT - len(diagnostic)])

        try:
            await self._execute(command, collect, mutation=mutation, continuing=False)
        except RemoteError as error:
            if diagnostic and error.exit_code is not None and not error.transient:
                first_line = diagnostic.lstrip().split(b"\n", 1)[0].strip()
                if match := UNSUPPORTED_OPTION.fullmatch(first_line):
                    error.unsupported_option = match[1].decode("ascii")
                elif match := UNSUPPORTED_SHORTHAND.fullmatch(first_line):
                    error.unsupported_option = "-" + match[1].decode("ascii")
                elif match := MISSING_CONTAINER.fullmatch(first_line):
                    error.missing_container_id = match[1].decode("ascii").lower()
            raise
        return bytes(output)

    async def stream(self, command: str, consume: Callable[[str, str], None]) -> None:
        redactors = {
            source: StreamRedactor(self._secrets) for source in ("stdout", "stderr")
        }

        def redact(source: str, chunk: bytes) -> None:
            if text := redactors[source].feed(chunk):
                consume(source, text)

        try:
            await self._execute(command, redact, mutation=False, continuing=True)
        finally:
            for source, redactor in redactors.items():
                if text := redactor.finish():
                    consume(source, text)

    async def _execute(
        self,
        command: str,
        consume: Callable[[str, bytes], None],
        *,
        mutation: bool,
        continuing: bool,
    ) -> None:
        if self.connection.is_closed():
            raise RemoteError(
                "SSH is disconnected. Connect and refresh the observed state.",
                transient=True,
            )
        process = None
        readers: list[asyncio.Task[None]] = []

        async def drain(source: str, reader: asyncssh.SSHReader[bytes]) -> None:
            while chunk := await reader.read(READ_BYTES):
                consume(source, chunk)
                await asyncio.sleep(0)

        try:
            async with asyncio.timeout(self.timeout):
                process = await self.connection.create_process(
                    command, encoding=None, request_pty=False
                )
                process.stdin.write_eof()
                if not continuing:
                    readers = [
                        asyncio.create_task(drain("stdout", process.stdout)),
                        asyncio.create_task(drain("stderr", process.stderr)),
                    ]
                    await asyncio.gather(*readers)
                    await process.wait_closed()
            if continuing:
                readers = [
                    asyncio.create_task(drain("stdout", process.stdout)),
                    asyncio.create_task(drain("stderr", process.stderr)),
                ]
                await asyncio.gather(*readers)
                await process.wait_closed()
            if process.returncode is None:
                raise RemoteError(
                    "SSH closed before reporting command completion.",
                    unknown=mutation,
                    transient=True,
                )
            if process.returncode != 0:
                raise RemoteError(
                    f"Remote command exited with status {process.returncode}.",
                    exit_code=process.returncode,
                )
        except asyncio.CancelledError:
            if mutation:
                raise RemoteError(
                    "Stopped local observation. Remote command completion is unconfirmed.",
                    unknown=True,
                    cancelled=True,
                ) from None
            raise
        except TimeoutError:
            raise RemoteError("Remote command timed out.", unknown=mutation) from None
        except (asyncssh.Error, OSError):
            raise RemoteError(
                "SSH command channel closed or could not be opened. Check the connection.",
                unknown=mutation,
                transient=True,
            ) from None
        finally:
            if process is not None:
                for reader in readers:
                    reader.cancel()
                await asyncio.gather(*readers, return_exceptions=True)
                await _close_channel(process)


class AsyncSSHTransport:
    def __init__(self, credentials: CredentialStore) -> None:
        self._credentials = credentials
        self._connections: dict[SSHSettings, SSHConnection] = {}
        self._pending: dict[SSHSettings, asyncio.Task[SSHConnection]] = {}
        self._closed = False

    def state(self, settings: SSHSettings) -> ConnectionState:
        connection = self._connections.get(settings)
        if connection and not connection.connection.is_closed():
            return ConnectionState.CONNECTED
        if settings in self._pending:
            return ConnectionState.CONNECTING
        return ConnectionState.DISCONNECTED

    async def connect(self, settings: SSHSettings) -> SSHConnection:
        if self._closed:
            raise RemoteError("DevFlow is shutting down.")
        if self.state(settings) is ConnectionState.CONNECTED:
            return self._connections[settings]
        if settings not in self._pending:
            self._pending[settings] = asyncio.create_task(self._open(settings))
        return await asyncio.shield(self._pending[settings])

    async def _open(self, settings: SSHSettings) -> SSHConnection:
        agent = None
        secret = None
        try:
            async with asyncio.timeout(settings.connect_timeout):
                trust = await asyncio.to_thread(trusted_keys, settings)
                if settings.auth == "agent":
                    if not os.environ.get("SSH_AUTH_SOCK"):
                        raise RemoteError(
                            "SSH agent is unavailable. Start it and add the intended key."
                        )
                    try:
                        agent = await asyncssh.connect_agent()
                        keys = await agent.get_keys()
                    except (OSError, asyncssh.Error):
                        raise RemoteError(
                            "Could not access the local SSH agent."
                        ) from None
                    if not keys:
                        raise RemoteError(
                            "No SSH keys are loaded into the local agent."
                        )
                else:
                    if settings.passphrase_ref:
                        secret = await self._credentials.get(settings.passphrase_ref)
                        if "\n" in secret or "\r" in secret:
                            raise RemoteError(
                                "A Keychain SSH passphrase must be a single line."
                            )
                    try:
                        keys = [
                            await asyncio.to_thread(
                                asyncssh.read_private_key, settings.key_file, secret
                            )
                        ]
                    except (OSError, ValueError, asyncssh.Error):
                        raise RemoteError(
                            "Could not load the configured SSH key. Check its path and passphrase."
                        ) from None

                connection = await asyncssh.connect(
                    settings.hostname,
                    port=settings.port,
                    username=settings.username,
                    known_hosts=trust,
                    client_keys=keys,
                    config=None,
                    agent_path=None,
                    agent_forwarding=False,
                    password_auth=False,
                    kbdint_auth=False,
                    x509_trusted_certs=None,
                    keepalive_interval=15,
                    keepalive_count_max=2,
                )
                wrapped = SSHConnection(
                    connection, settings.command_timeout, (secret,) if secret else ()
                )
                self._connections[settings] = wrapped
                return wrapped
        except asyncssh.HostKeyNotVerifiable:
            raise RemoteError(
                "SSH host key did not match known_hosts. Verify the fingerprint before updating trust."
            ) from None
        except asyncssh.PermissionDenied:
            raise RemoteError(
                "SSH authentication was rejected. Check the configured username and key."
            ) from None
        except TimeoutError:
            raise RemoteError("SSH connection timed out.", transient=True) from None
        except (asyncssh.ConnectionLost, OSError):
            raise RemoteError(
                "Could not reach the configured SSH target.", transient=True
            ) from None
        except asyncssh.Error:
            raise RemoteError(
                "SSH negotiation failed. Check the target configuration."
            ) from None
        finally:
            if agent:
                agent.close()
            self._pending.pop(settings, None)

    async def disconnect(self, settings: SSHSettings) -> None:
        if pending := self._pending.get(settings):
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
        if wrapped := self._connections.pop(settings, None):
            wrapped.connection.close()
            try:
                async with asyncio.timeout(CLOSE_TIMEOUT):
                    await wrapped.connection.wait_closed()
            except TimeoutError:
                wrapped.connection.abort()

    async def shutdown(self) -> None:
        self._closed = True
        keys = self._connections.keys() | self._pending.keys()
        await asyncio.gather(*(self.disconnect(key) for key in keys))
