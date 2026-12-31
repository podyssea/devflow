import json
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from ipaddress import ip_address
from pathlib import Path, PurePosixPath
from typing import Annotated, Literal
from urllib.parse import parse_qsl, urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from devflow.domain.launch_arguments import CREDENTIAL_OPTION

Text = Annotated[
    str,
    StringConstraints(min_length=1, max_length=1024, pattern=r"^[^\x00-\x1f\x7f]+$"),
]
Identity = Annotated[
    str, StringConstraints(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
]
Duration = Annotated[float, Field(gt=0, le=600, strict=True)]


class RemoteConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SSHSettings(RemoteConfig):
    hostname: Text
    port: Annotated[int, Field(ge=1, le=65535, strict=True)] = 22
    username: Identity
    known_hosts: Text
    auth: Literal["agent", "key_file"] = "agent"
    key_file: Text | None = None
    passphrase_ref: Identity | None = None
    connect_timeout: Duration = 10
    command_timeout: Duration = 30

    @field_validator("hostname")
    @classmethod
    def validate_host(cls, value: str) -> str:
        try:
            return str(ip_address(value))
        except ValueError:
            labels = value.rstrip(".").split(".")
            if len(value) > 253 or not all(
                label
                and label.isascii()
                and len(label) <= 63
                and label[0].isalnum()
                and label[-1].isalnum()
                and all(part.isalnum() or part == "-" for part in label)
                for label in labels
            ):
                raise ValueError("Use a hostname or IP address.") from None
        return value.lower().rstrip(".")

    @model_validator(mode="after")
    def validate_auth(self) -> "SSHSettings":
        if self.auth == "key_file" and self.key_file is None:
            raise ValueError("key_file authentication requires a key file path.")
        if self.auth == "agent" and (self.key_file or self.passphrase_ref):
            raise ValueError(
                "Agent authentication does not take a key file or passphrase reference."
            )
        return self

    def resolve(self, base: Path) -> "SSHSettings":
        return self.model_copy(
            update={
                "known_hosts": str(base / Path(self.known_hosts).expanduser()),
                "key_file": str(base / Path(self.key_file).expanduser())
                if self.key_file
                else None,
            }
        )


class ComposeSettings(RemoteConfig):
    executable: Literal["docker compose", "docker-compose"] = "docker compose"
    binary: Text | None = None
    directory: Text
    files: Annotated[tuple[Text, ...], Field(min_length=1, max_length=16)]
    project_name: Annotated[
        str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,62}$")
    ]
    allow_volume_removal: Annotated[bool, Field(strict=True)] = False
    # Missing/omitted defaults to False, exactly like Workflow.active - a
    # configuration written before this field existed loads the same way,
    # with every environment's remote mutations defaulting to inactive.
    # SSH connection, status observation, and log streaming are NOT
    # gated by this - only Start/Stop/Restart/Remove-volumes dispatch.
    mutations_active: Annotated[bool, Field(strict=True)] = False

    @field_validator("directory", "binary")
    @classmethod
    def absolute_path(cls, value: str | None) -> str | None:
        if value is not None and not PurePosixPath(value).is_absolute():
            raise ValueError("Use an absolute remote POSIX path.")
        return value


class LogSettings(RemoteConfig):
    tail: Annotated[int, Field(ge=0, le=5000, strict=True)] = 100


def management_url(value: str) -> str:
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise ValueError("Enter a valid HTTP or HTTPS management URL.") from None
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or (port is not None and port < 1)
        or any(char.isspace() or ord(char) < 32 or char == "\\" for char in value)
        or any(
            CREDENTIAL_OPTION.search(key)
            or key.casefold()
            in {
                "user",
                "username",
                "auth",
                "key",
                "sig",
                "signature",
                "x-amz-signature",
            }
            for section in (
                parts.query,
                parts.fragment,
                parts.fragment.partition("?")[2],
            )
            for key, _ in parse_qsl(section, keep_blank_values=True)
        )
    ):
        raise ValueError("Enter an HTTP or HTTPS management URL without credentials.")
    return value


@dataclass(frozen=True)
class RemoteTarget:
    project_id: str
    environment_id: str
    label: str
    ssh: SSHSettings
    compose: ComposeSettings | None
    logs: LogSettings

    @property
    def endpoint(self) -> str:
        host = self.ssh.hostname
        if ":" in host:
            host = f"[{host}]"
        return f"{self.ssh.username}@{host}:{self.ssh.port}"

    @property
    def description(self) -> str:
        project = f" · {self.compose.project_name}" if self.compose else ""
        return f"{self.label} · {self.endpoint}{project}"

    @property
    def compose_route(self) -> str | None:
        if self.compose is None:
            return None
        directory = PurePosixPath(self.compose.directory)
        return json.dumps(
            (
                self.compose.executable,
                self.compose.binary,
                str(directory),
                [str(directory / file) for file in self.compose.files],
            ),
            separators=(",", ":"),
        )


class ConnectionState(StrEnum):
    DISCONNECTED = "Disconnected"
    CONNECTING = "Connecting"
    CONNECTED = "Connected"


class ContainerAction(StrEnum):
    START = "Start"
    STOP = "Stop"
    RESTART = "Restart"
    RESTART_PROJECT = "Restart project"
    REMOVE_VOLUMES = "Remove project volumes"


@dataclass(frozen=True)
class Instance:
    service: str
    name: str
    state: str
    health: str | None = None
    container_id: str | None = None


@dataclass(frozen=True)
class Snapshot:
    services: tuple[str, ...]
    instances: tuple[Instance, ...]
    observed_at: datetime
    daemon_id: str | None = None


@dataclass(frozen=True)
class UnresolvedOperation:
    id: str
    project_id: str
    environment_id: str
    endpoint: str
    compose_project: str
    service: str | None
    action: str
    finished_at: datetime | None
    route: str | None
    daemon_id: str | None

    def conflicts_with(self, target: RemoteTarget) -> bool:
        return bool(
            target.compose
            and (
                target.compose.project_name == self.compose_project
                or (target.project_id, target.environment_id)
                == (self.project_id, self.environment_id)
                or (
                    self.route is not None
                    and target.endpoint == self.endpoint
                    and target.compose_route == self.route
                )
            )
        )

    def conflicts_with_operation(self, other: "UnresolvedOperation") -> bool:
        """Symmetric form of `conflicts_with()` for comparing two pending
        operations directly rather than an operation against a live
        `RemoteTarget` - used where no `RemoteTarget` exists at all (a
        local sync workflow has no SSH/Compose settings of its own, only
        a project/environment identity, optionally enriched with its
        environment's own compose identity when configured). An empty
        `compose_project` on either side never counts as a match, so two
        otherwise-unrelated unconfigured operations are not treated as
        conflicting merely because both left it blank."""
        return bool(
            (self.compose_project and self.compose_project == other.compose_project)
            or (self.project_id, self.environment_id)
            == (other.project_id, other.environment_id)
            or (
                self.route is not None
                and other.route is not None
                and self.endpoint == other.endpoint
                and self.route == other.route
            )
        )

    def matches_route(self, target: RemoteTarget) -> bool:
        return bool(
            target.compose
            and self.route is not None
            and target.compose.project_name == self.compose_project
            and target.endpoint == self.endpoint
            and target.compose_route == self.route
        )


@dataclass(frozen=True)
class Acknowledgement:
    operation_id: str
    target: RemoteTarget
    daemon_id: str
    host_key: str
    observed_at: datetime


class OperationStatus(StrEnum):
    RUNNING = "Running"
    COMPLETED = "Completed"
    FAILED = "Failed"
    CANCELLED = "Cancelled"
    UNKNOWN = "Outcome unknown"


@dataclass(frozen=True)
class LogRecord:
    source: str
    text: str
    timestamp: str = ""
    severity: str = ""
    identified: bool = True
