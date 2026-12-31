import json
import re
import shlex
from collections import OrderedDict
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import PurePosixPath

from devflow.domain.remote import (
    ComposeSettings,
    ContainerAction,
    Instance,
    LogRecord,
    RemoteTarget,
    Snapshot,
    SSHSettings,
)
from devflow.integrations.remote_contracts import RemoteConnection, RemoteError

SERVICE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
CONTAINER_ID = re.compile(r"[0-9a-f]{12,64}\Z")
DAEMON_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9:_-]{0,127}\Z")
DAEMON_MISMATCH_EXIT = 75
CAPABILITY_CACHE_LIMIT = 32
STATUS_STATES = frozenset(
    ("created", "running", "paused", "restarting", "removing", "exited", "dead")
)
STATUS_OPTION = re.compile(
    r"^\s*(?:(-[A-Za-z])(?:,\s*(--[a-z][a-z-]*))?|(--[a-z][a-z-]*))(?=[\s=]|$)"
)
LEGACY_STATUS_TEMPLATE = (
    '{"Service":{{json (index .Config.Labels "com.docker.compose.service")}},'
    '"Project":{{json (index .Config.Labels "com.docker.compose.project")}},'
    '"Name":{{json .Name}},"State":{{json .State.Status}}}'
)
LEGACY_HEALTH_TEMPLATE = (
    "{{if .State.Health}}{{json .State.Health.Status}}{{else}}null{{end}}"
)

type StatusRoute = tuple[int, SSHSettings, ComposeSettings]
LOG_PREFIX = re.compile(
    r"^(?P<source>[A-Za-z0-9][A-Za-z0-9_.-]{0,127})\s+\| ?(?P<body>.*)$"
)
TIMESTAMP = re.compile(
    r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d))\s"
)
LEVEL = re.compile(r"^\[?(CRITICAL|ERROR|WARNING|WARN|INFO|DEBUG)\b")


def service_name(value: str) -> str:
    if SERVICE_NAME.fullmatch(value) is None:
        raise RemoteError("Compose returned an invalid service identifier.")
    return value


def compose_command(
    target: RemoteTarget, *args: str, expected_daemon: str | None = None
) -> str:
    settings = target.compose
    if settings is None:
        raise RemoteError("Compose is not configured for this environment.")
    directory = PurePosixPath(settings.directory)
    if settings.executable == "docker compose":
        argv = [settings.binary or "docker", "compose"]
    else:
        argv = [settings.binary or "docker-compose"]
    argv.extend(("--project-name", settings.project_name))
    for file in settings.files:
        argv.extend(("--file", str(directory / file)))
    command = shlex.join(argv + list(args))
    if expected_daemon is not None:
        if settings.executable != "docker compose" or not DAEMON_ID.fullmatch(
            expected_daemon
        ):
            raise RemoteError("Cannot verify the intended Docker daemon.")
        probe = shlex.join([argv[0], "info", "--format", "{{.ID}}"])
        command = (
            f'( daemon_id=$({probe}) && [ "$daemon_id" = {shlex.quote(expected_daemon)} ] '
            f"|| exit {DAEMON_MISMATCH_EXIT}; exec {command} )"
        )
    return f"cd {shlex.quote(str(directory))} && {command}"


def _health(value: object) -> str | None:
    if value is None or value in ("", "none", "unknown"):
        return None
    if value in ("healthy", "unhealthy", "starting"):
        return str(value)
    raise RemoteError("Compose returned invalid container health information.")


def _instance(
    row: dict[str, object], *, health: object = None, container_id: object = None
) -> Instance:
    service, name, state = row["Service"], row["Name"], row["State"]
    if (
        not isinstance(service, str)
        or not isinstance(name, str)
        or not isinstance(state, str)
    ):
        raise RemoteError("Compose returned incomplete container status.")
    if state not in STATUS_STATES:
        raise RemoteError("Compose returned an invalid container state.")
    if container_id is not None and (
        not isinstance(container_id, str)
        or CONTAINER_ID.fullmatch(container_id) is None
    ):
        raise RemoteError("Compose returned an invalid container ID.")
    return Instance(
        service_name(service),
        service_name(name.removeprefix("/")),
        state,
        _health(health),
        container_id,
    )


def parse_instances(raw: bytes) -> tuple[Instance, ...]:
    try:
        raw = raw.strip()
        if not raw:
            return ()
        if raw.startswith(b"["):
            rows = json.loads(raw)
        else:
            rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
        return tuple(
            _instance(row, health=row.get("Health"), container_id=row.get("ID"))
            for row in rows
        )
    except (ValueError, KeyError, TypeError, AttributeError):
        raise RemoteError(
            "Compose returned an unsupported container status format."
        ) from None


def _advertised_options(help_output: bytes) -> set[str]:
    try:
        help_text = help_output.decode()
    except UnicodeError:
        raise RemoteError("Compose returned unreadable command options.") from None
    flags: set[str] = set()
    for line in help_text.splitlines():
        if declaration := STATUS_OPTION.match(line):
            flags.update(flag for flag in declaration.groups() if flag)
    return flags


def _status_options(help_output: bytes) -> tuple[str, ...]:
    flags = _advertised_options(help_output)
    if {"--all", "--format"} <= flags:
        return ("--all", "--format", "json")
    quiet = "-q" if "-q" in flags else "--quiet" if "--quiet" in flags else None
    if quiet is None:
        raise RemoteError(
            "Compose did not advertise a supported container status format."
        )
    include_all = "--all" if "--all" in flags else "-a" if "-a" in flags else None
    return (quiet, include_all) if include_all else (quiet,)


def parse_log(source: str, line: str) -> LogRecord:
    prefix = LOG_PREFIX.match(line)
    if prefix:
        source = prefix["source"]
        line = prefix["body"]
    else:
        source = f"Unidentified ({source})"
    timestamp = ""
    if match := TIMESTAMP.match(line):
        timestamp = match[1]
        line = line[match.end() :]
    level = LEVEL.match(line)
    return LogRecord(
        source,
        line,
        timestamp=timestamp,
        severity=level[1] if level else "",
        identified=prefix is not None,
    )


class DockerCompose:
    def __init__(self) -> None:
        # Retain the connection with each entry so a recycled id cannot reuse its options.
        self._status_capabilities: OrderedDict[
            StatusRoute, tuple[RemoteConnection, tuple[str, ...]]
        ] = OrderedDict()

    async def _capabilities(
        self, route: StatusRoute, target: RemoteTarget, connection: RemoteConnection
    ) -> tuple[str, ...]:
        if entry := self._status_capabilities.get(route):
            self._status_capabilities.move_to_end(route)
            return entry[1]
        options = _status_options(
            await connection.capture(compose_command(target, "ps", "--help"))
        )
        self._status_capabilities[route] = (connection, options)
        if len(self._status_capabilities) > CAPABILITY_CACHE_LIMIT:
            self._status_capabilities.popitem(last=False)
        return options

    async def _daemon_id(
        self, target: RemoteTarget, connection: RemoteConnection
    ) -> str | None:
        settings = target.compose
        if settings is None or settings.executable != "docker compose":
            # A separate Docker CLI may resolve a different daemon than standalone Compose.
            return None
        probe = shlex.join([settings.binary or "docker", "info", "--format", "{{.ID}}"])
        output = await connection.capture(
            f"cd {shlex.quote(settings.directory)} && {probe}"
        )
        try:
            identifier = output.decode("ascii").strip()
        except UnicodeError:
            return None
        return identifier if DAEMON_ID.fullmatch(identifier) else None

    async def status(
        self, target: RemoteTarget, connection: RemoteConnection
    ) -> Snapshot:
        settings = target.compose
        if settings is None:
            raise RemoteError("Compose is not configured for this environment.")
        route = (id(connection), target.ssh, settings)
        options = await self._capabilities(route, target, connection)
        discovered = await connection.capture(
            compose_command(target, "config", "--services")
        )
        try:
            services = tuple(
                dict.fromkeys(
                    service_name(line)
                    for line in discovered.decode().splitlines()
                    if line
                )
            )
        except UnicodeError:
            raise RemoteError("Compose returned invalid service output.") from None

        structured = "--format" in options
        daemon_id = await self._daemon_id(target, connection) if structured else None
        try:
            if structured:
                raw = await connection.capture(
                    compose_command(target, "ps", *options, expected_daemon=daemon_id)
                )
                instances = parse_instances(raw)
            else:
                instances = await self._legacy_status(target, connection, options)
        except RemoteError as error:
            if daemon_id is not None and error.exit_code == DAEMON_MISMATCH_EXIT:
                self._status_capabilities.pop(route, None)
                raise RemoteError(
                    "Docker daemon changed during the status refresh. Refresh again."
                ) from None
            if error.unsupported_option in options and not error.transient:
                self._status_capabilities.pop(route, None)
                raise RemoteError(
                    "Compose rejected a reported status option. Refresh to detect its options again."
                ) from None
            raise

        return Snapshot(
            services,
            tuple(item for item in instances if item.service in services),
            datetime.now(UTC),
            daemon_id,
        )

    async def _legacy_status(
        self,
        target: RemoteTarget,
        connection: RemoteConnection,
        options: tuple[str, ...],
    ) -> tuple[Instance, ...]:
        for _ in range(2):
            raw_ids = await connection.capture(compose_command(target, "ps", *options))
            try:
                ids = raw_ids.decode("ascii").split()
            except UnicodeError:
                raise RemoteError(
                    "Legacy Compose returned invalid container IDs."
                ) from None
            if (
                len(ids) > 1024
                or len(set(ids)) != len(ids)
                or any(CONTAINER_ID.fullmatch(item) is None for item in ids)
            ):
                raise RemoteError(
                    "Legacy Compose returned invalid or excessive container IDs."
                )

            instances = []
            for container_id in ids:
                try:
                    instances.append(
                        await self._inspect(target, connection, container_id)
                    )
                except RemoteError as error:
                    if (
                        not error.missing_container_id
                        or error.transient
                        or not error.missing_container_id.startswith(container_id)
                    ):
                        raise
                    break
            else:
                return tuple(instances)
        raise RemoteError(
            "Containers disappeared during status refresh. Refresh again."
        )

    async def _inspect(
        self, target: RemoteTarget, connection: RemoteConnection, container_id: str
    ) -> Instance:
        settings = target.compose
        assert settings is not None
        docker = (
            (settings.binary or "docker")
            if settings.executable == "docker compose"
            else "docker"
        )
        prefix = f"cd {shlex.quote(settings.directory)} && "
        inspect = [docker, "inspect", "--type", "container", "--format"]
        try:
            row = json.loads(
                await connection.capture(
                    prefix
                    + shlex.join([*inspect, LEGACY_STATUS_TEMPLATE, container_id])
                )
            )
            if row.get("Project") not in (None, "", settings.project_name):
                raise RemoteError(
                    "Docker reported a container from a different Compose project."
                )
            raw_health = await connection.capture(
                prefix + shlex.join([*inspect, LEGACY_HEALTH_TEMPLATE, container_id])
            )
            return _instance(
                row, health=json.loads(raw_health), container_id=container_id
            )
        except (ValueError, KeyError, TypeError, AttributeError):
            raise RemoteError(
                "Legacy Compose status could not be interpreted."
            ) from None

    async def mutate(
        self,
        target: RemoteTarget,
        connection: RemoteConnection,
        action: ContainerAction,
        service: str | None,
        *,
        expected_daemon: str | None = None,
    ) -> None:
        match action:
            case ContainerAction.START:
                args = ["up", "--detach", "--no-recreate", "--no-build"]
            case ContainerAction.STOP:
                args = ["stop"]
            case ContainerAction.RESTART:
                if service is None:
                    raise RemoteError("Select a service to restart.")
                args = ["restart"]
            case ContainerAction.RESTART_PROJECT:
                if service is not None:
                    raise RemoteError(
                        "Project restart applies to the whole Compose project."
                    )
                args = ["restart"]
            case ContainerAction.REMOVE_VOLUMES:
                if (
                    target.compose is None
                    or not target.compose.allow_volume_removal
                    or service is not None
                ):
                    raise RemoteError("Volume removal is disabled for this target.")
                args = ["down", "--volumes"]
        if service is not None:
            args.append(service_name(service))
        try:
            await connection.capture(
                compose_command(target, *args, expected_daemon=expected_daemon),
                mutation=True,
            )
        except RemoteError as error:
            if expected_daemon is not None and error.exit_code == DAEMON_MISMATCH_EXIT:
                raise RemoteError(
                    "Could not verify the Docker daemon for this action. Refresh status."
                ) from None
            raise

    async def foreign_running_containers(
        self, target: RemoteTarget, connection: RemoteConnection
    ) -> tuple[str, ...]:
        """Names of currently-running containers on this daemon that do
        not reliably belong to `target`'s own Compose project - a fresh,
        system-wide observation (not the target's own cached snapshot,
        which only ever looked at its own project). Used as a pre-flight
        check before a project-level Start, in an environment where only
        one client's containers are expected to run at a time: anything
        foreign found this way means another client's deployment is still
        occupying the shared host.

        Ownership is established the same way Compose itself does - the
        `com.docker.compose.project` and `com.docker.compose.project.
        config_files` labels - not by image or service name, which could
        coincidentally match. A running container with no such labels, or
        with labels that do not clearly match `target`, is reported as
        foreign: ownership could not be reliably established for it, and
        this check fails closed rather than assuming it is safe.
        """
        settings = target.compose
        if settings is None:
            return ()
        own_config_files = ",".join(
            str(PurePosixPath(settings.directory) / file) for file in settings.files
        )
        raw = await connection.capture(
            'docker ps --filter status=running --format "{{.ID}}\t{{.Names}}\t'
            '{{.Label \\"com.docker.compose.project\\"}}\t'
            '{{.Label \\"com.docker.compose.project.config_files\\"}}"'
        )
        try:
            lines = raw.decode("ascii").splitlines()
        except UnicodeError:
            raise RemoteError(
                "Could not interpret the running-container inventory."
            ) from None
        foreign = []
        for line in lines:
            if not line.strip():
                continue
            fields = line.split("\t")
            if len(fields) != 4:
                raise RemoteError(
                    "Could not interpret the running-container inventory."
                )
            _container_id, name, project_label, config_files_label = fields
            owned = (
                project_label == settings.project_name
                and bool(config_files_label)
                and own_config_files in config_files_label
            )
            if not owned:
                foreign.append(name)
        return tuple(foreign)

    async def remaining_project_containers(
        self, target: RemoteTarget, connection: RemoteConnection
    ) -> tuple[str, ...]:
        """Names of any containers - running or stopped - still labelled
        as belonging to `target`'s own project, by the same labels
        `foreign_running_containers` uses to establish ownership. Used
        after a successful volume-removal dispatch to verify the
        resources it was supposed to remove are actually gone, rather
        than trusting a zero exit code alone; a non-empty result means
        cleanup did not fully take effect and must be reported, not
        silently treated as success."""
        settings = target.compose
        if settings is None:
            return ()
        own_config_files = ",".join(
            str(PurePosixPath(settings.directory) / file) for file in settings.files
        )
        raw = await connection.capture(
            'docker ps --all --format "{{.ID}}\t{{.Names}}\t'
            '{{.Label \\"com.docker.compose.project\\"}}\t'
            '{{.Label \\"com.docker.compose.project.config_files\\"}}"'
        )
        try:
            lines = raw.decode("ascii").splitlines()
        except UnicodeError:
            raise RemoteError(
                "Could not interpret the post-removal container inventory."
            ) from None
        remaining = []
        for line in lines:
            if not line.strip():
                continue
            fields = line.split("\t")
            if len(fields) != 4:
                raise RemoteError(
                    "Could not interpret the post-removal container inventory."
                )
            _container_id, name, project_label, config_files_label = fields
            owned = (
                project_label == settings.project_name
                and bool(config_files_label)
                and own_config_files in config_files_label
            )
            if owned:
                remaining.append(name)
        return tuple(remaining)

    async def conflicting_networks(
        self, target: RemoteTarget, connection: RemoteConnection
    ) -> tuple[str, ...]:
        """Names of existing Docker networks that are not reliably owned
        by `target`'s own Compose project yet declare the same subnet
        `target`'s own project would create - a retained resource (not
        necessarily attached to any running or even stopped container)
        that can still cause Start to fail or, worse, silently reuse a
        different project's network if the *name* also happened to
        collide. Checked independently of foreign_running_containers,
        since a network can outlive every container that ever used it.

        This is a read-only, point-in-time check: it cannot see a network
        another tool creates between this call and the actual dispatch,
        and provides no protection against a manual `docker network`
        command run outside DevFlow at all - the same limitation as every
        other fresh-observation check here.
        """
        settings = target.compose
        if settings is None:
            return ()
        declared = await connection.capture(compose_command(target, "config"))
        try:
            own_subnets = set(re.findall(rb"subnet:\s*(\S+)", declared))
        except TypeError:
            own_subnets = set()
        if not own_subnets:
            return ()
        raw = await connection.capture(
            "docker network ls -q | xargs -r -I{} docker network inspect {} "
            '--format "{{.Name}}\t{{.Label \\"com.docker.compose.project\\"}}\t'
            '{{range .IPAM.Config}}{{.Subnet}} {{end}}"'
        )
        try:
            lines = raw.decode("ascii").splitlines()
        except UnicodeError:
            raise RemoteError(
                "Could not interpret the existing network inventory."
            ) from None
        conflicting = []
        for line in lines:
            if not line.strip():
                continue
            fields = line.split("\t")
            if len(fields) != 3:
                raise RemoteError("Could not interpret the existing network inventory.")
            name, project_label, subnets_field = fields
            owned = project_label == settings.project_name
            if owned:
                continue
            subnets = {item.encode() for item in subnets_field.split()}
            if subnets & own_subnets:
                conflicting.append(name)
        return tuple(conflicting)

    async def logs(
        self,
        target: RemoteTarget,
        connection: RemoteConnection,
        service: str | None,
        consume: Callable[[LogRecord], None],
    ) -> None:
        def lines(source: str, chunk: str) -> None:
            for line in chunk.splitlines():
                consume(parse_log(source, line))

        selected = () if service is None else (service_name(service),)
        advertised = _advertised_options(
            await connection.capture(compose_command(target, "logs", "--help"))
        )
        options = ("--follow", "--timestamps", "--no-color", "--tail")
        missing = [option for option in options if option not in advertised]
        if missing:
            raise RemoteError(
                f"Compose logs is missing required options: {', '.join(missing)}."
            )
        command = compose_command(
            target, "logs", *options, str(target.logs.tail), *selected
        )
        await connection.stream(command, lines)
