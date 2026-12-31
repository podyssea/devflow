import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from devflow.application.contracts import (
    ConfigurationSource,
    MutationGuard,
    NullMutationGuard,
    RunHistory,
)
from devflow.application.output import LiveOutput
from devflow.domain.configuration import Configuration, Workflow
from devflow.domain.remote import (
    ComposeSettings,
    LogSettings,
    RemoteTarget,
    SSHSettings,
    UnresolvedOperation,
)
from devflow.domain.runs import Run, RunStatus
from devflow.integrations.remote_contracts import RemoteError
from devflow.workflows.local_sync import LocalSyncWorkflow, WorkflowOutcome


class SyncError(Exception):
    pass


@dataclass(frozen=True)
class SyncTarget:
    project_id: str
    environment_id: str
    workflow: Workflow
    # Populated from the environment's own configuration when present, so
    # a sync affecting the same remote infrastructure as a Compose
    # mutation can be recognised as such by the shared cross-process
    # guard - sync itself never connects over SSH or touches these
    # directly, it only uses them to build its own conflict-detection
    # identity. `None` for an environment with no ssh/compose configured
    # at all - conflict detection then falls back to project/environment
    # identity alone, which is always meaningful.
    ssh: SSHSettings | None = None
    compose: ComposeSettings | None = None

    def _conflict_identity(self, operation_id: str) -> UnresolvedOperation:
        endpoint = ""
        route = None
        if self.ssh is not None:
            probe = RemoteTarget(
                self.project_id,
                self.environment_id,
                "",
                self.ssh,
                self.compose,
                LogSettings(),
            )
            endpoint = probe.endpoint
            route = probe.compose_route
        return UnresolvedOperation(
            operation_id,
            self.project_id,
            self.environment_id,
            endpoint,
            self.compose.project_name if self.compose else "",
            None,
            "sync",
            None,
            route,
            None,  # daemon identity is never evidence of a sync outcome
        )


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
        guard: MutationGuard | None = None,
    ) -> None:
        self._source = source
        self._history = history
        self._workflow = workflow
        self._guard: MutationGuard = guard if guard is not None else NullMutationGuard()
        self._config: Configuration | None = None
        self._active: dict[tuple[str, str], ActiveRun] = {}
        self._uncertain: dict[tuple[str, str], Run] = {}
        self.guard_error = ""
        self._closing = False

    @property
    def configuration_path(self) -> Path:
        return self._source.path

    async def initialize_history(self) -> None:
        await self._history.initialize()

    async def load_configuration(self) -> Configuration:
        self._config = None
        self._config = await self._source.load()
        await self._restore_uncertain_runs()
        return self._config

    async def _restore_uncertain_runs(self) -> None:
        """`_uncertain` is in-memory only, so it starts empty on every
        relaunch - without this, a destructive sync interrupted just
        before a restart would silently lose its recovery entry (no
        Dashboard warning, no Acknowledge action) even though the
        guard's durable record still blocks a new sync for that target.
        This reconstructs it from history for any target whose latest
        run is UNCERTAIN *and* whose guard record was never cleared -
        i.e. never acknowledged. A target already acknowledged in an
        earlier run is correctly left out, even though its history row
        stays UNCERTAIN forever by design."""
        latest: dict[tuple[str, str], Run] = {}
        for run in await self._history.recent():
            latest.setdefault((run.project_id, run.environment_id), run)
        for key, run in latest.items():
            if run.status is not RunStatus.UNCERTAIN or key in self._uncertain:
                continue
            try:
                target = self.target(*key)
            except SyncError:
                continue
            # A fresh, never-registered id, so the guard's own
            # self-exclusion in `find_conflict_for` does not mask the
            # original (differently-id'd) registered record.
            probe = target._conflict_identity(str(uuid4()))
            if self._guard.find_conflict_for(probe) is not None:
                self._uncertain[key] = run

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
                            return SyncTarget(
                                project_id,
                                environment_id,
                                workflow,
                                environment.ssh,
                                environment.compose,
                            )
        raise SyncError("Select a project and environment from a valid configuration.")

    def prepare_sync_acknowledgement(
        self, project_id: str, environment_id: str
    ) -> Run | None:
        """The run record for an uncertain, unacknowledged sync outcome
        for this target, or `None` if there is none - mirrors the remote
        side's `prepare_acknowledgement`."""
        return self._uncertain.get((project_id, environment_id))

    async def acknowledge_uncertain_sync(self, run: Run) -> None:
        """The explicit, operator-reviewed recovery procedure for an
        interrupted sync: clears the shared guard's durable record so
        other profiles and this client's own remote mutations are no
        longer blocked by it. The run's own history entry is left exactly
        as it was recorded - still UNCERTAIN - this only ever clears the
        guard, the same way acknowledging a remote operation never
        rewrites its own historical "unknown" status."""
        key = (run.project_id, run.environment_id)
        if self._uncertain.get(key) != run or run.status is not RunStatus.UNCERTAIN:
            raise SyncError(
                "The uncertain outcome changed. Review it again before acknowledging."
            )
        try:
            self._guard.clear(run.id)
        except RemoteError as error:
            raise SyncError(str(error)) from None
        del self._uncertain[key]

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
        if key in self._uncertain:
            raise SyncError(
                "A previous sync for this target has an uncertain outcome. "
                "Acknowledge it before running another sync."
            )

        run_id = str(uuid4())
        candidate = target._conflict_identity(run_id)
        # Atomic check-and-register: a separate check followed by a
        # separate register() call would leave a race window in which a
        # concurrent remote mutation (or another sync, in another
        # process) could also pass its own check before either had
        # registered anything, letting both through.
        try:
            conflict = self._guard.register_if_no_conflict(candidate)
        except RemoteError as error:
            raise SyncError(str(error)) from None
        if conflict is not None:
            raise SyncError(
                "Another pending operation conflicts with this sync's target. "
                "Resolve it before running this sync."
            )

        handle = ActiveRun(
            Run(
                id=run_id,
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
                        destructive=target.workflow.destructive,
                    )
                except Exception:
                    outcome = WorkflowOutcome(
                        RunStatus.UNCERTAIN
                        if target.workflow.destructive
                        else RunStatus.FAILED,
                        diagnostic="The local runner stopped unexpectedly. Check the command and retry.",
                    )
            await self._transition(handle, outcome)
            if outcome.status is RunStatus.UNCERTAIN:
                self._uncertain[key] = handle.run
            else:
                try:
                    self._guard.clear(handle.run.id)
                    self.guard_error = ""
                except RemoteError as error:
                    # The run itself resolved cleanly, but its guard
                    # record could not be cleared - reported, not
                    # swallowed, since it would otherwise leave this
                    # target wrongly blocked forever. No dedicated UI
                    # surfaces this yet (see the implementation report).
                    self.guard_error = str(error)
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
