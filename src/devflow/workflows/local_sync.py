import asyncio
from dataclasses import dataclass
from pathlib import Path

from devflow.domain.configuration import WorkflowStep
from devflow.domain.runs import RunStatus
from devflow.integrations.contracts import (
    CommandStatus,
    LocalCommandExecutor,
    OutputSink,
)


@dataclass(frozen=True)
class WorkflowOutcome:
    status: RunStatus
    exit_code: int | None = None
    diagnostic: str | None = None


class LocalSyncWorkflow:
    def __init__(self, executor: LocalCommandExecutor) -> None:
        self._executor = executor

    async def execute(
        self,
        step: WorkflowStep,
        *,
        config_directory: Path,
        cancel: asyncio.Event,
        output: OutputSink,
    ) -> WorkflowOutcome:
        command = step.command
        result = await self._executor.execute(
            command,
            directory=command.directory_relative_to(config_directory),
            cancel=cancel,
            output=output,
        )
        match result.status:
            case CommandStatus.EXITED if result.exit_code == 0:
                return WorkflowOutcome(RunStatus.SUCCEEDED, exit_code=0)
            case CommandStatus.EXITED:
                return WorkflowOutcome(
                    RunStatus.FAILED,
                    result.exit_code,
                    f"Command exited with code {result.exit_code}.",
                )
            case CommandStatus.CANCELLED:
                return WorkflowOutcome(
                    RunStatus.CANCELLED, diagnostic="Cancelled by the user."
                )
            case CommandStatus.TIMED_OUT | CommandStatus.FAILED:
                return WorkflowOutcome(RunStatus.FAILED, diagnostic=result.diagnostic)
