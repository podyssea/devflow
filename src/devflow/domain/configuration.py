from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from devflow.domain.launch_arguments import validate_launch_arguments
from devflow.domain.remote import (
    ComposeSettings,
    LogSettings,
    SSHSettings,
    management_url,
)

Identifier = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,63}$")]
Name = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)
]
CommandPart = Annotated[str, StringConstraints(pattern=r"^[^\x00]*$")]
CommandPath = Annotated[str, StringConstraints(min_length=1, pattern=r"^[^\x00]+$")]


class ConfigModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class LocalCommand(ConfigModel):
    executable: CommandPath
    args: tuple[CommandPart, ...] = ()
    working_directory: CommandPath = "."
    timeout_seconds: Annotated[float, Field(gt=0, le=86400, strict=True)] = 60.0

    def directory_relative_to(self, base: Path) -> Path:
        return base / Path(self.working_directory).expanduser()


class WorkflowStep(ConfigModel):
    type: Literal["local_command"]
    command: LocalCommand


class Workflow(ConfigModel):
    id: Identifier
    name: Name
    step: WorkflowStep
    destructive: Annotated[bool, Field(strict=True)] = False
    active: Annotated[bool, Field(strict=True)] = False


class Environment(ConfigModel):
    id: Identifier
    name: Name
    sync_workflow: Identifier
    ssh: SSHSettings | None = None
    compose: ComposeSettings | None = None
    logs: LogSettings = Field(default_factory=LogSettings)
    management_url: Annotated[str, StringConstraints(max_length=2048)] | None = None

    @field_validator("management_url")
    @classmethod
    def validate_management_url(cls, value: str | None) -> str | None:
        return management_url(value) if value is not None else None

    @model_validator(mode="after")
    def validate_remote(self) -> "Environment":
        if self.compose is not None and self.ssh is None:
            raise ValueError("Compose settings require an SSH target.")
        return self


class LaunchKind(StrEnum):
    PYCHARM = "pycharm"
    TABLEPLUS = "tableplus"
    FINDER = "finder"
    TERMINAL = "terminal"


class ApplicationLaunch(ConfigModel):
    enabled: Annotated[bool, Field(strict=True)] = True
    bundle_id: (
        Annotated[
            str, StringConstraints(pattern=r"^[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")
        ]
        | None
    ) = None
    application_path: CommandPath | None = None
    target_path: CommandPath | None = None
    args: tuple[CommandPart, ...] = ()

    @model_validator(mode="after")
    def validate_application(self) -> "ApplicationLaunch":
        if self.bundle_id and self.application_path:
            raise ValueError("Choose either bundle_id or application_path.")
        if self.application_path and Path(self.application_path).suffix != ".app":
            raise ValueError("application_path must point to a macOS .app bundle.")
        return self

    @field_validator("args")
    @classmethod
    def validate_args(cls, args: tuple[str, ...]) -> tuple[str, ...]:
        validate_launch_arguments(args)
        return args

    @field_validator("target_path", "application_path")
    @classmethod
    def validate_path(cls, path: str | None) -> str | None:
        if path is not None and "://" in path:
            raise ValueError("Use a local filesystem path.")
        return path


class ProjectLaunchers(ConfigModel):
    pycharm: ApplicationLaunch | None = None
    tableplus: ApplicationLaunch | None = None
    finder: ApplicationLaunch | None = None
    terminal: ApplicationLaunch | None = None

    def get(self, kind: LaunchKind) -> ApplicationLaunch | None:
        return getattr(self, kind.value)


class Project(ConfigModel):
    id: Identifier
    name: Name
    environments: Annotated[tuple[Environment, ...], Field(min_length=1)]
    directory: CommandPath | None = None
    git_directory: CommandPath | None = None
    launchers: ProjectLaunchers = Field(default_factory=ProjectLaunchers)


class Configuration(ConfigModel):
    schema_version: Literal[1]
    projects: Annotated[tuple[Project, ...], Field(min_length=1)]
    workflows: Annotated[tuple[Workflow, ...], Field(min_length=1)]
