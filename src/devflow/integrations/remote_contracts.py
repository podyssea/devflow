from collections.abc import Callable
from typing import Protocol

from devflow.domain.remote import (
    ConnectionState,
    ContainerAction,
    LogRecord,
    RemoteTarget,
    Snapshot,
    SSHSettings,
)


class RemoteError(Exception):
    def __init__(
        self,
        message: str,
        *,
        unknown: bool = False,
        transient: bool = False,
        cancelled: bool = False,
        exit_code: int | None = None,
        unsupported_option: str | None = None,
        missing_container_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.unknown = unknown
        self.transient = transient
        self.cancelled = cancelled
        self.exit_code = exit_code
        self.unsupported_option = unsupported_option
        self.missing_container_id = missing_container_id


class CredentialStore(Protocol):
    async def get(self, reference: str) -> str: ...


class RemoteConnection(Protocol):
    @property
    def identity(self) -> str: ...

    async def capture(self, command: str, *, mutation: bool = False) -> bytes: ...

    async def stream(
        self, command: str, consume: Callable[[str, str], None]
    ) -> None: ...


class RemoteTransport(Protocol):
    def state(self, settings: SSHSettings) -> ConnectionState: ...

    async def connect(self, settings: SSHSettings) -> RemoteConnection: ...

    async def disconnect(self, settings: SSHSettings) -> None: ...

    async def shutdown(self) -> None: ...


class ContainerProvider(Protocol):
    async def status(
        self, target: RemoteTarget, connection: RemoteConnection
    ) -> Snapshot: ...

    async def mutate(
        self,
        target: RemoteTarget,
        connection: RemoteConnection,
        action: ContainerAction,
        service: str | None,
        *,
        expected_daemon: str | None = None,
    ) -> None: ...


class LogProvider(Protocol):
    async def logs(
        self,
        target: RemoteTarget,
        connection: RemoteConnection,
        service: str | None,
        consume: Callable[[LogRecord], None],
    ) -> None: ...
