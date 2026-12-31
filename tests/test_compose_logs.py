import asyncio
import shlex

import pytest

from devflow.application.logs import LogBuffer
from devflow.domain.remote import (
    ComposeSettings,
    LogRecord,
    LogSettings,
    RemoteTarget,
    SSHSettings,
)
from devflow.integrations.compose import DockerCompose
from devflow.integrations.redaction import StreamRedactor
from devflow.integrations.remote_contracts import RemoteError

# Synthetic options patterned after the standalone 1.23.1 discovery.
LEGACY = b"""Usage: logs [options] [SERVICE...]
Options:
   --no-color          Produce monochrome output.
   -f, --follow        Follow log output.
   -t, --timestamps    Show timestamps.
   --tail="all"        Number of lines to show.
"""
MODERN = b"""Options:
   -f, --follow       Follow log output
       --no-color     Produce monochrome output
       --no-log-prefix  Do not print the prefix
       --since string   Show logs since timestamp
       --tail string    Number of lines to show
   -t, --timestamps     Show timestamps
"""


def log_target(executable: str) -> RemoteTarget:
    return RemoteTarget(
        "project",
        "fixture",
        "Fixture",
        SSHSettings(
            hostname="127.0.0.1", username="fixture", known_hosts="known_hosts"
        ),
        ComposeSettings(
            executable=executable,
            directory="/fixture",
            files=("compose.yaml",),
            project_name="demo",
            mutations_active=True,
        ),
        LogSettings(tail=12),
    )


class LogsConnection:
    identity = "fixture-host"

    def __init__(self, help_output: bytes) -> None:
        self.help_output = help_output
        self.commands: list[list[str]] = []

    async def capture(self, command: str, *, mutation: bool = False) -> bytes:
        assert not mutation
        self.commands.append(shlex.split(command))
        assert self.commands[-1][-2:] == ["logs", "--help"]
        return self.help_output

    async def stream(self, command, consume) -> None:
        self.commands.append(shlex.split(command))
        redactor = StreamRedactor(("fixture-secret",))
        for chunk in (
            b"api-1 | 2026-01-10T09:00:00Z Trace",
            b"back (most recent call last):\napi-2 | Traceback (most recent call last):\n",
            b'api-1 |   File "/fixture/one.py", line 8\napi-2 |   File "/fixture/two.py", line 9\n',
            b"ValueError: unknown source\napi-1 | ValueError: fixture-",
            b"secret\napi-2 | RuntimeError: replica two\napi-1 | INFO recovered\napi-2 | INFO recovered\n",
        ):
            consume("stdout", redactor.feed(chunk))


@pytest.mark.parametrize(
    ("executable", "help_output"),
    [("docker-compose", LEGACY), ("docker compose", MODERN)],
)
@pytest.mark.parametrize("service", [None, "api"])
def test_compose_log_flags_scope_and_replica_output(
    executable, help_output, service
) -> None:
    connection = LogsConnection(help_output)
    buffer = LogBuffer(capacity=8)
    asyncio.run(
        DockerCompose().logs(log_target(executable), connection, service, buffer.append)
    )
    assert connection.commands[-1][3:] == [
        *executable.split(),
        "--project-name",
        "demo",
        "--file",
        "/fixture/compose.yaml",
        "logs",
        "--follow",
        "--timestamps",
        "--no-color",
        "--tail",
        "12",
        *([service] if service else []),
    ]
    assert len(buffer.records) == 8 and buffer.discarded == 1
    traces = {trace.source: trace for trace in buffer.parser.detected}
    assert [frame.file for frame in traces["api-1"].frames] == ["/fixture/one.py"]
    assert [frame.file for frame in traces["api-2"].frames] == ["/fixture/two.py"]
    assert traces["api-1"].exceptions == ("ValueError: [redacted]",)
    assert traces["api-2"].exceptions == ("RuntimeError: replica two",)
    assert not any("unknown source" in trace.context for trace in traces.values())
    unidentified = next(item for item in buffer.records if not item.identified)
    assert (
        unidentified.source == "Unidentified (stdout)"
        and unidentified.text == "ValueError: unknown source"
    )
    assert "fixture-secret" not in repr(buffer.records)


@pytest.mark.parametrize(
    "missing", [b"--tail", b"--timestamps", b"--follow", b"--no-color"]
)
def test_missing_log_option_fails_before_stream_open(missing: bytes) -> None:
    help_output = b"\n".join(
        line for line in LEGACY.splitlines() if missing not in line
    )
    connection = LogsConnection(help_output)
    with pytest.raises(RemoteError, match=missing.decode()):
        asyncio.run(
            DockerCompose().logs(
                log_target("docker-compose"), connection, None, lambda _: None
            )
        )
    assert len(connection.commands) == 1


def test_unidentified_tracebacks_never_assemble_even_when_truncated() -> None:
    buffer = LogBuffer(record_limit=32)
    for line in (
        "Traceback (most recent call last):",
        '  File "/fixture/unidentified.py", line 8',
        "ValueError: cannot attribute to a replica",
    ):
        buffer.append(LogRecord("Unidentified (stdout)", line, identified=False))
    buffer.parser.flush(end=True)
    assert all(not record.identified for record in buffer.records)
    assert not buffer.parser.detected
