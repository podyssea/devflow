import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from devflow.application.contracts import ConfigurationSource, RunHistory
from devflow.application.output import LiveOutput
from devflow.domain.configuration import Configuration, Workflow
from devflow.domain.runs import Run, RunStatus
from devflow.workflows.local_sync import LocalSyncWorkflow, WorkflowOutcome


class SyncError(Exception):
    pass


@dataclass(frozen=True)
class SyncTarget:
    project_id: str
    environment_id: str
    workflow: Workflow


@dataclass
class ActiveRun:
    run: Run
    output: LiveOutput = field(default_factory=LiveOutput)
    _cancel: asyncio.Event = field(default_factory=asyncio.Event)
    _task: asyncio.Task[Run] = field(init=False, repr=False)

    @property
    def cancelling(self) -> bool:
        return self._cancel.is_set() and self.run.status.active

    def cancel(self) -> None:
        self._cancel.set()

    async def wait(self) -> Run:
        return await asyncio.shield(self._task)


class SyncService:
    def __init__(
        self,
        source: ConfigurationSource,
        history: RunHistory,
        workflow: LocalSyncWorkflow,
    ) -> None:
        self._source = source
        self._history = history
        self._workflow = workflow
        self._config: Configuration | None = None
        self._active: dict[tuple[str, str], ActiveRun] = {}
        self._closing = False

    @property
    def configuration_path(self) -> Path:
        return self._source.path

    async def initialize_history(self) -> None:
        await self._history.initialize()

    async def load_configuration(self) -> Configuration:
        self._config = None
        self._config = await self._source.load()
        return self._config

    async def recent_runs(self) -> list[Run]:
        return await self._history.recent()

    async def latest_outcomes(self) -> dict[tuple[str, str], RunStatus]:
        return await self._history.latest_outcomes()

    def target(self, project_id: str, environment_id: str) -> SyncTarget:
        if self._config is not None:
            for project in self._config.projects:
                if project.id == project_id:
                    for environment in project.environments:
                        if environment.id == environment_id:
                            workflow = next(
                                item
                                for item in self._config.workflows
                                if item.id == environment.sync_workflow
                            )
                            return SyncTarget(project_id, environment_id, workflow)
        raise SyncError("Select a project and environment from a valid configuration.")

    def start_sync(self, target: SyncTarget, *, confirmed: bool = False) -> ActiveRun:
        if self._closing:
            raise SyncError("DevFlow is shutting down.")
        if target != self.target(target.project_id, target.environment_id):
            raise SyncError(
                "The workflow changed. Review the current selection and try again."
            )
        if not target.workflow.active:
            raise SyncError("This workflow is not activated and cannot be run.")
        if target.workflow.destructive and not confirmed:
            raise SyncError(
                "Confirm the destructive action before running this workflow."
            )

        key = (target.project_id, target.environment_id)
        if key in self._active:
            raise SyncError(
                "A sync is already active for this project and environment."
            )

        handle = ActiveRun(
            Run(
                id=str(uuid4()),
                project_id=target.project_id,
                environment_id=target.environment_id,
                workflow_id=target.workflow.id,
                queued_at=datetime.now(UTC),
            )
        )
        self._active[key] = handle
        handle._task = asyncio.create_task(self._execute(key, target, handle))
        return handle

    async def _execute(
        self, key: tuple[str, str], target: SyncTarget, handle: ActiveRun
    ) -> Run:
        try:
            await self._history.create(handle.run)
            if handle._cancel.is_set():
                outcome = WorkflowOutcome(
                    RunStatus.CANCELLED, diagnostic="Cancelled before launch."
                )
            else:
                await self._transition(handle, WorkflowOutcome(RunStatus.RUNNING))
                try:
                    outcome = await self._workflow.execute(
                        target.workflow.step,
                        config_directory=self.configuration_path.parent,
                        cancel=handle._cancel,
                        output=handle.output.append,
                    )
                except Exception:
                    outcome = WorkflowOutcome(
                        RunStatus.FAILED,
                        diagnostic="The local runner stopped unexpectedly. Check the command and retry.",
                    )
            await self._transition(handle, outcome)
            return handle.run
        finally:
            del self._active[key]

    async def _transition(self, handle: ActiveRun, outcome: WorkflowOutcome) -> None:
        run = handle.run.transition(
            outcome.status,
            datetime.now(UTC),
            exit_code=outcome.exit_code,
            diagnostic=outcome.diagnostic,
        )
        await self._history.update(run, previous=handle.run.status)
        handle.run = run

    async def shutdown(self) -> None:
        self._closing = True
        handles = tuple(self._active.values())
        for handle in handles:
            handle.cancel()
        await asyncio.gather(
            *(handle.wait() for handle in handles), return_exceptions=True
        )
