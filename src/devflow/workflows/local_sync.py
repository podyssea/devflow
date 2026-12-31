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
        destructive: bool = False,
    ) -> WorkflowOutcome:
        command = step.command
        result = await self._executor.execute(
            command,
            directory=command.directory_relative_to(config_directory),
            cancel=cancel,
            output=output,
        )
        # Only two outcomes are ever definitive for a destructive workflow,
        # because DevFlow treats the configured command as an opaque
        # script and cannot know which internal step produced a given
        # result:
        #   - a clean zero exit: the script completed and reported its own
        #     success - the workflow's own contract (its exit code) is the
        #     thing that makes this interpretation safe, not an assumption
        #     DevFlow makes independently.
        #   - CommandStatus.FAILED: a spawn-time failure (executable not
        #     found, permission denied) - the process never actually ran,
        #     so nothing remote could have happened.
        # Everything else is genuinely uncertain for a destructive
        # workflow: CANCELLED/TIMED_OUT mean DevFlow itself terminated an
        # already-running process before it reported its own outcome, and
        # a NONZERO exit from a multi-step script (dry-run, validation,
        # build, then the real remote-affecting command) cannot be
        # assumed to mean "nothing happened" - the failing step could be
        # the last one, after partial remote changes were already made.
        # Terminating the local subprocess never proves a remote effect
        # it may have started also stopped.
        uncertain_status = RunStatus.UNCERTAIN if destructive else None
        match result.status:
            case CommandStatus.EXITED if result.exit_code == 0:
                return WorkflowOutcome(RunStatus.SUCCEEDED, exit_code=0)
            case CommandStatus.EXITED:
                return WorkflowOutcome(
                    uncertain_status or RunStatus.FAILED,
                    result.exit_code,
                    f"Command exited with code {result.exit_code}."
                    if uncertain_status is None
                    else f"Command exited with code {result.exit_code}. Some "
                    "remote changes may have already been applied before "
                    "this point.",
                )
            case CommandStatus.CANCELLED:
                return WorkflowOutcome(
                    uncertain_status or RunStatus.CANCELLED,
                    diagnostic="Cancelled by the user."
                    if uncertain_status is None
                    else "Cancelled while the command was still running. The "
                    "remote effect, if any, could not be confirmed stopped.",
                )
            case CommandStatus.TIMED_OUT:
                return WorkflowOutcome(
                    uncertain_status or RunStatus.FAILED, diagnostic=result.diagnostic
                )
            case CommandStatus.FAILED:
                return WorkflowOutcome(RunStatus.FAILED, diagnostic=result.diagnostic)
