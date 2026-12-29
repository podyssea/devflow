from pathlib import Path

from devflow.domain.configuration import LaunchKind, Project
from devflow.integrations.desktop_contracts import (
    ApplicationLauncher,
    GitError,
    GitStatus,
    GitStatusReader,
    LaunchError,
    LaunchRequest,
)

DEFAULT_APPS = {
    LaunchKind.PYCHARM: "com.jetbrains.pycharm",
    LaunchKind.TABLEPLUS: "com.tinyapp.TablePlus",
    LaunchKind.FINDER: "com.apple.finder",
    LaunchKind.TERMINAL: "com.apple.Terminal",
}
PROJECT_TARGETS = frozenset(
    (LaunchKind.PYCHARM, LaunchKind.FINDER, LaunchKind.TERMINAL)
)


class DeveloperTools:
    def __init__(
        self,
        git: GitStatusReader,
        launcher: ApplicationLauncher,
        configuration_directory: Path,
    ) -> None:
        self._git = git
        self._launcher = launcher
        self._base = configuration_directory

    def _path(self, value: str) -> Path:
        return self._base / Path(value).expanduser()

    async def git_status(self, project: Project) -> GitStatus | None:
        directory = project.git_directory or project.directory
        if directory is None:
            return None
        try:
            path = self._path(directory)
        except RuntimeError:
            raise GitError("Could not expand the configured Git directory.") from None
        return await self._git.status(path)

    def launch_available(self, project: Project, kind: LaunchKind) -> bool:
        config = project.launchers.get(kind)
        if config is not None and not config.enabled:
            return False
        if kind in PROJECT_TARGETS:
            return bool(project.directory or (config and config.target_path))
        if kind is LaunchKind.TABLEPLUS:
            return True
        return config is not None

    def launch_reason(self, project: Project, kind: LaunchKind) -> str:
        """Explain why `kind` is unavailable for `project`, or "" if available."""
        config = project.launchers.get(kind)
        if config is not None and not config.enabled:
            return "Disabled in configuration for this project."
        if kind in PROJECT_TARGETS:
            if project.directory or (config and config.target_path):
                return ""
            return "No project directory or launcher path is configured."
        if kind is LaunchKind.TABLEPLUS:
            if config and config.target_path:
                return ""
            return (
                "Opens TablePlus only. No client-specific database connection "
                "is configured for this project."
            )
        return "" if config is not None else "Not configured for this project."

    async def request_open(self, project: Project, kind: LaunchKind) -> None:
        if not self.launch_available(project, kind):
            raise LaunchError("This action is not configured for the selected project.")
        config = project.launchers.get(kind)
        bundle_id = (config.bundle_id if config else None) or DEFAULT_APPS[kind]
        target = config.target_path if config else None
        if not target and kind in PROJECT_TARGETS:
            target = project.directory
        try:
            app_path = (
                self._path(config.application_path)
                if config and config.application_path
                else None
            )
            target_path = self._path(target) if target else None
        except RuntimeError:
            raise LaunchError("Could not expand the configured launch path.") from None
        await self._launcher.request_open(
            LaunchRequest(
                bundle_id=None if app_path else bundle_id,
                application_path=app_path,
                target=target_path,
                args=config.args if config else (),
                requires_directory=kind in (LaunchKind.FINDER, LaunchKind.TERMINAL),
            )
        )
