import asyncio
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal

from devflow.application.contracts import ConfigurationError, HistoryError
from devflow.application.developer_tools import DeveloperTools
from devflow.application.sync import ActiveRun, SyncError, SyncService, SyncTarget
from devflow.domain.configuration import (
    Configuration,
    Environment,
    LaunchKind,
    Project,
    Workflow,
)
from devflow.domain.runs import Run, RunStatus
from devflow.integrations.desktop_contracts import GitError, GitStatus, LaunchError
from devflow.presentation.remote_controller import RemoteController

GIT_DEBOUNCE_MS = 220


class DesktopController(QObject):
    selection_changed = Signal()
    state_changed = Signal()
    run_updated = Signal()
    history_changed = Signal()
    git_changed = Signal()
    launch_changed = Signal()
    profile_switch_requested = Signal()

    def __init__(
        self,
        sync: SyncService,
        tools: DeveloperTools,
        remote: RemoteController | None = None,
    ) -> None:
        super().__init__()
        self.sync = sync
        self.tools = tools
        self.remote = remote
        self.config: Configuration | None = None
        self.project: Project | None = None
        self.environment: Environment | None = None
        self.config_message = "Loading configuration…"
        self.message = ""
        self.run: ActiveRun | None = None
        self.run_target = ""
        self.run_error = False
        self.history: list[Run] = []
        self._outcomes: dict[tuple[str, str], RunStatus] = {}
        self.git: GitStatus | None = None
        self.git_message = ""
        self.launch_message = ""
        self.launch_error = False
        self.quitting = False
        self.switching = False
        self.relaunch_target: Path | None = None
        self.stopped = asyncio.Event()
        self._history_ready = False
        self._load_task: asyncio.Task[None] | None = None
        self._run_task: asyncio.Task[None] | None = None
        self._launch_task: asyncio.Task[None] | None = None
        self._git_task: asyncio.Task[None] | None = None
        self._git_generation = 0

        self._git_timer = QTimer(self)
        self._git_timer.setSingleShot(True)
        self._git_timer.setInterval(GIT_DEBOUNCE_MS)
        self._git_timer.timeout.connect(self._start_git_refresh)
        self._run_timer = QTimer(self)
        self._run_timer.setInterval(100)
        self._run_timer.timeout.connect(self.run_updated.emit)

    @property
    def target_label(self) -> str:
        if self.project and self.environment:
            return f"{self.project.name} / {self.environment.name}"
        return "No project selected"

    @property
    def last_outcome(self) -> RunStatus | None:
        if self.project and self.environment:
            return self._outcomes.get((self.project.id, self.environment.id))
        return None

    @property
    def can_reload(self) -> bool:
        return not (
            self.quitting or self.switching or self._load_task or self._run_task
        )

    @property
    def can_select(self) -> bool:
        return bool(
            self.config
            and self.project
            and self.environment
            and not self.quitting
            and not self.switching
            and not self._load_task
        )

    def _resolve_workflow(self) -> Workflow | None:
        """Look up the current environment's sync workflow.

        A valid `Configuration` always resolves this reference (enforced at
        load time), so `None` here means something has gone wrong with the
        selection state itself, not a normal unconfigured/inactive case.
        """
        if not (self.config and self.project and self.environment):
            return None
        return next(
            (
                item
                for item in self.config.workflows
                if item.id == self.environment.sync_workflow
            ),
            None,
        )

    @property
    def can_run(self) -> bool:
        workflow = self._resolve_workflow()
        return bool(
            self.can_select
            and self._history_ready
            and self._run_task is None
            and workflow is not None
            and workflow.active
        )

    @property
    def sync_reason(self) -> str:
        """Explain why Run sync is unavailable, or "" if it is available."""
        if self.switching:
            return "DevFlow is switching profiles."
        if self.quitting:
            return "DevFlow is shutting down."
        if self.config is None:
            return "Fix the configuration error above before running a sync."
        if not (self.project and self.environment):
            return "Select a project and environment."
        if not self._history_ready:
            return "Loading run history…"
        workflow = self._resolve_workflow()
        if workflow is None:
            return (
                "The configured sync workflow could not be found. "
                "Check the environment's sync_workflow reference."
            )
        if not workflow.active:
            return "Sync is not yet activated for this workflow."
        if self._run_task is not None:
            return "A sync is already running for this client."
        return ""

    @property
    def can_cancel(self) -> bool:
        return bool(
            self.run
            and self._run_task
            and self.run.run.status.active
            and not self.quitting
            and not self.run.cancelling
            and not self.run_error
        )

    @property
    def run_status(self) -> str:
        if self.run_error:
            return "History error"
        if self.run is None:
            return "Ready"
        return (
            "Cancelling…" if self.run.cancelling else self.run.run.status.value.title()
        )

    def load_configuration(self) -> None:
        if self.can_reload:
            self._load_task = asyncio.create_task(self._load())
            self.state_changed.emit()

    async def load_configuration_and_wait(self) -> tuple[bool, str]:
        """Like `load_configuration()`, but awaits the load's actual
        completion and reports whether it succeeded - used by bootstrap
        at startup, where genuine readiness (not just "dispatched") must
        be known, unlike the UI's fire-and-forget reload action."""
        self.load_configuration()
        if self._load_task is not None:
            await self._load_task
        return (not self.message, self.message)

    async def _load(self) -> None:
        history_message = ""
        try:
            if not self._history_ready:
                await self.sync.initialize_history()
                self._history_ready = True
            await self._refresh_history()
        except HistoryError as error:
            history_message = str(error)

        config_error = ""
        try:
            self.config = await self.sync.load_configuration()
        except ConfigurationError as error:
            self.config = None
            config_error = str(error)
        self.config_message = config_error or "Configuration loaded · schema version 1"
        self.message = "\n".join(filter(None, (config_error, history_message)))
        self._load_task = None
        self._select(
            self.project.id if self.project else None,
            self.environment.id if self.environment else None,
        )
        self.state_changed.emit()

    def select_project(self, project_id: str) -> None:
        if self.can_select:
            self._select(project_id, None)

    def select_environment(self, environment_id: str) -> None:
        if self.can_select and self.project:
            self._select(self.project.id, environment_id)

    def _select(self, project_id: str | None, environment_id: str | None) -> None:
        projects = self.config.projects if self.config else ()
        self.project = next(
            (p for p in projects if p.id == project_id),
            projects[0] if projects else None,
        )
        environments = self.project.environments if self.project else ()
        self.environment = next(
            (e for e in environments if e.id == environment_id),
            environments[0] if environments else None,
        )
        self.launch_message = ""
        self.selection_changed.emit()
        self.refresh_git()
        self.state_changed.emit()

    def sync_target(self) -> SyncTarget | None:
        if self.can_run and self.project and self.environment:
            return self.sync.target(self.project.id, self.environment.id)
        return None

    def start_sync(self, target: SyncTarget, *, confirmed: bool = False) -> None:
        if not self.can_run or target != self.sync_target():
            return
        try:
            self.run = self.sync.start_sync(target, confirmed=confirmed)
        except SyncError as error:
            self.message = str(error)
            self.state_changed.emit()
            return
        self.message = ""
        self.run_error = False
        self.run_target = self.target_label
        self._run_task = asyncio.create_task(self._watch_run(self.run))
        self._run_timer.start()
        self.state_changed.emit()
        self.run_updated.emit()

    def pending_sync_acknowledgement(self) -> Run | None:
        """The uncertain, unacknowledged sync outcome for the current
        selection, if any - independent of `can_run`/workflow activation,
        since an uncertain outcome from a destructive sync must stay
        visible and actionable even if the workflow is later deactivated."""
        if self.project and self.environment:
            return self.sync.prepare_sync_acknowledgement(
                self.project.id, self.environment.id
            )
        return None

    def acknowledge_sync(self, run: Run) -> None:
        """The explicit, operator-reviewed recovery procedure for an
        interrupted destructive sync - clears the shared guard so other
        profiles and this client's own remote mutations are no longer
        blocked by it. Never rewrites the run's own history (it stays
        UNCERTAIN) and never bypasses SyncService's own verification that
        this is still the exact pending record."""

        async def save() -> None:
            try:
                await self.sync.acknowledge_uncertain_sync(run)
            except SyncError as error:
                self.message = str(error)
            else:
                self.message = (
                    "Acknowledgement saved. The original outcome remains uncertain."
                )
            self.state_changed.emit()

        asyncio.create_task(save())

    def cancel_sync(self) -> None:
        if self.run and self.can_cancel:
            self.run.cancel()
            self.state_changed.emit()
            self.run_updated.emit()

    async def _watch_run(self, handle: ActiveRun) -> None:
        try:
            await handle.wait()
            self.run_updated.emit()
            await self._refresh_history()
        except HistoryError as error:
            self.message = str(error)
            self.run_error = True
        finally:
            self._run_task = None
            self._run_timer.stop()
            self.state_changed.emit()
            self.run_updated.emit()

    async def _refresh_history(self) -> None:
        self.history = await self.sync.recent_runs()
        self._outcomes = await self.sync.latest_outcomes()
        self.history_changed.emit()

    def refresh_git(self) -> None:
        if self.quitting or self.switching:
            return
        self._git_generation += 1
        self.git = None
        self.git_message = (
            "Checking Git…" if self.project else "Select a project to check Git."
        )
        self.git_changed.emit()
        self._git_timer.start()

    def _start_git_refresh(self) -> None:
        # Keep a single subprocess in flight. Its generation will be stale if a
        # new request came in during execution.
        if self._git_task is not None or self.project is None:
            return
        self._git_task = asyncio.create_task(
            self._refresh_git(self.project, self._git_generation)
        )

    async def _refresh_git(self, project: Project, generation: int) -> None:
        status = None
        message = ""
        try:
            status = await self.tools.git_status(project)
            if status is None:
                message = "Set a project or Git directory in configuration."
        except GitError as error:
            message = str(error)
        finally:
            self._git_task = None
        if self.quitting:
            return
        if generation == self._git_generation:
            self.git = status
            self.git_message = message
            self.git_changed.emit()
        elif not self._git_timer.isActive():
            self._start_git_refresh()

    def launch_available(self, kind: LaunchKind) -> bool:
        return bool(
            self.can_select
            and self.project
            and self._launch_task is None
            and self.tools.launch_available(self.project, kind)
        )

    def launch_reason(self, kind: LaunchKind) -> str:
        """Explain why `kind` is unavailable, or "" if it is available."""
        if self.switching:
            return "DevFlow is switching profiles."
        if self.quitting:
            return "DevFlow is shutting down."
        if not (self.config and self.project and self.environment):
            return "Select a project and environment."
        if self._launch_task is not None:
            return "A launch is already in progress."
        return self.tools.launch_reason(self.project, kind)

    def request_launch(self, kind: LaunchKind) -> None:
        if not self.launch_available(kind) or self.project is None:
            return
        self.launch_message = ""
        self._launch_task = asyncio.create_task(self._launch(self.project, kind))
        self.launch_changed.emit()

    async def _launch(self, project: Project, kind: LaunchKind) -> None:
        error_message = ""
        try:
            await self.tools.request_open(project, kind)
        except LaunchError as error:
            error_message = str(error)
        finally:
            self._launch_task = None
        if self.project == project and not self.quitting:
            self.launch_error = bool(error_message)
            self.launch_message = (
                error_message or "Open request accepted by macOS. Check the target app."
            )
        self.launch_changed.emit()

    def request_quit(self) -> None:
        if not self.quitting:
            self.quitting = True
            self.state_changed.emit()
            asyncio.create_task(self._shutdown())

    def begin_profile_switch(self, destination: Path) -> None:
        """Enter the switching gate, but do not yet start shutdown.

        Callers (ProfileController) must validate the destination and
        check for active-operation blockers *before* calling this - once
        called, no new sync, launch, or remote mutation can start, and
        `profile_switch_requested` gives presentation surfaces (the
        compact widget) a chance to flush their own local state. The
        caller is expected to immediately recheck for blockers that may
        have appeared in the validation window and either call
        `confirm_profile_switch()` or `abort_profile_switch()` - nothing
        here is irreversible yet.
        """
        if self.quitting or self.switching:
            return
        self.switching = True
        self.relaunch_target = destination
        self.profile_switch_requested.emit()
        self.state_changed.emit()

    def confirm_profile_switch(self) -> None:
        """Commit to the switch begun by `begin_profile_switch`, reusing
        the existing clean shutdown path verbatim."""
        if self.switching and self.relaunch_target is not None:
            asyncio.create_task(self._shutdown())

    def abort_profile_switch(self) -> None:
        """Back out of a switch begun by `begin_profile_switch` before
        `confirm_profile_switch` - nothing has been shut down yet."""
        if self.switching:
            self.switching = False
            self.relaunch_target = None
            self.state_changed.emit()

    async def _shutdown(self) -> None:
        self._git_timer.stop()
        for task in (self._git_task, self._launch_task):
            if task is not None:
                task.cancel()
        background = (
            self._git_task,
            self._launch_task,
            self._load_task,
            self._run_task,
        )
        if self.remote is not None:
            await asyncio.gather(self.sync.shutdown(), self.remote.shutdown())
        else:
            await self.sync.shutdown()
        await asyncio.gather(
            *(task for task in background if task is not None), return_exceptions=True
        )
        self.stopped.set()
