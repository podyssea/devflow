from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class GitStatus:
    branch: str | None
    modified: int
    staged: int
    untracked: int

    @property
    def dirty(self) -> bool:
        return bool(self.modified or self.staged or self.untracked)


class GitError(Exception):
    pass


class GitStatusReader(Protocol):
    async def status(self, directory: Path) -> GitStatus: ...


@dataclass(frozen=True)
class LaunchRequest:
    bundle_id: str | None
    application_path: Path | None
    target: Path | None
    args: tuple[str, ...]
    requires_directory: bool = False


class LaunchError(Exception):
    pass


class ApplicationLauncher(Protocol):
    async def request_open(self, request: LaunchRequest) -> None: ...
