from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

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


class Environment(ConfigModel):
    id: Identifier
    name: Name
    sync_workflow: Identifier


class Project(ConfigModel):
    id: Identifier
    name: Name
    environments: Annotated[tuple[Environment, ...], Field(min_length=1)]


class Configuration(ConfigModel):
    schema_version: Literal[1]
    projects: Annotated[tuple[Project, ...], Field(min_length=1)]
    workflows: Annotated[tuple[Workflow, ...], Field(min_length=1)]
