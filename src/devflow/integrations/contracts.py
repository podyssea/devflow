from asyncio import Event
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from devflow.domain.configuration import LocalCommand


class OutputStream(StrEnum):
    STDOUT = "stdout"
    STDERR = "stderr"


type OutputSink = Callable[[OutputStream, str], None]


class CommandStatus(StrEnum):
    EXITED = "exited"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class CommandResult:
    status: CommandStatus
    exit_code: int | None = None
    diagnostic: str | None = None


class LocalCommandExecutor(Protocol):
    async def execute(
        self,
        command: LocalCommand,
        *,
        directory: Path,
        cancel: Event,
        output: OutputSink,
    ) -> CommandResult: ...
