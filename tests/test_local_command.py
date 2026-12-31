import asyncio
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from devflow.application.output import LiveOutput
from devflow.domain.configuration import LocalCommand
from devflow.integrations.contracts import CommandStatus, OutputStream
from devflow.integrations.local_command import ENVIRONMENT_KEYS, AsyncLocalCommand
from devflow.integrations.redaction import MAX_LINE_BYTES, StreamRedactor

EXAMPLE = Path(__file__).parents[1] / "examples" / "sync_fixture.sh"


@pytest.mark.parametrize(
    ("scenario", "timeout", "status", "code", "text"),
    [
        ("success", 5, CommandStatus.EXITED, 0, "Simulated sync complete"),
        ("failure", 5, CommandStatus.EXITED, 7, "[redacted]"),
        ("timeout", 0.3, CommandStatus.TIMED_OUT, None, "simulated transfer"),
    ],
)
def test_fixture_commands(
    scenario: str, timeout: float, status: CommandStatus, code: int | None, text: str
) -> None:
    async def verify() -> None:
        seen: dict[OutputStream, str] = {}

        def output(stream: OutputStream, chunk: str) -> None:
            seen[stream] = seen.get(stream, "") + chunk

        result = await AsyncLocalCommand().execute(
            LocalCommand(
                executable="/bin/sh",
                args=(EXAMPLE.name, scenario),
                timeout_seconds=timeout,
            ),
            directory=EXAMPLE.parent,
            cancel=asyncio.Event(),
            output=output,
        )
        assert result.status == status
        assert result.exit_code == code
        assert text in seen[OutputStream.STDOUT]
        assert "synthetic-value" not in seen[OutputStream.STDOUT]
        if scenario == "failure":
            assert "Simulated transfer failed." in seen[OutputStream.STDERR]
        if scenario == "timeout":
            assert result.diagnostic and "timed out" in result.diagnostic

    asyncio.run(verify())


def test_missing_executable_has_actionable_diagnostic(tmp_path: Path) -> None:
    async def verify() -> None:
        result = await AsyncLocalCommand().execute(
            LocalCommand(executable="/no/devflow-fixture"),
            directory=tmp_path,
            cancel=asyncio.Event(),
            output=LiveOutput().append,
        )
        assert result.status is CommandStatus.FAILED
        assert result.diagnostic and "Check the YAML paths" in result.diagnostic

    asyncio.run(verify())


def test_cancellation_cleans_up_process_group(tmp_path: Path) -> None:
    async def verify() -> None:
        cancel = asyncio.Event()
        child_ready = asyncio.Event()
        marker = tmp_path / "child-escaped"
        child = (
            "import pathlib, signal, sys, time; "
            "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
            "print('child ready', flush=True); "
            "time.sleep(1.5); pathlib.Path(sys.argv[1]).touch()"
        )
        parent = (
            "import subprocess, sys; "
            "subprocess.Popen([sys.executable, '-c', sys.argv[1], sys.argv[2]]).wait()"
        )
        command = LocalCommand(
            executable=sys.executable, args=("-c", parent, child, str(marker))
        )

        def output(stream: OutputStream, chunk: str) -> None:
            if "child ready" in chunk:
                child_ready.set()

        task = asyncio.create_task(
            AsyncLocalCommand().execute(
                command, directory=tmp_path, cancel=cancel, output=output
            )
        )
        try:
            await asyncio.wait_for(child_ready.wait(), timeout=3)
        finally:
            cancel.set()
            result = await asyncio.wait_for(task, timeout=3)
        assert result.status is CommandStatus.CANCELLED
        await asyncio.sleep(1.6)
        assert not marker.exists()

    asyncio.run(verify())


_SSH_AGENT_TOOLS = ("ssh-agent", "ssh-add", "ssh-keygen")


@pytest.mark.skipif(
    not all(shutil.which(tool) for tool in _SSH_AGENT_TOOLS),
    reason="ssh-agent/ssh-add/ssh-keygen not available on this machine",
)
def test_ssh_agent_socket_is_forwarded_to_local_scripts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real sync script that shells out to ssh/rsync/scp and expects
    agent forwarding needs SSH_AUTH_SOCK, which the environment allowlist
    did not forward before this test was written (confirmed directly with
    a disposable local agent: the child reported "Could not open a
    connection to your authentication agent" without it). Uses a disposable
    keypair and a throwaway local agent only - no real credentials, no
    network access."""
    assert "SSH_AUTH_SOCK" in ENVIRONMENT_KEYS

    key_path = tmp_path / "disposable_key"
    subprocess.run(
        [
            "ssh-keygen",
            "-t",
            "ed25519",
            "-N",
            "",
            "-f",
            str(key_path),
            "-C",
            "devflow-synthetic-test",
            "-q",
        ],
        check=True,
    )
    agent = subprocess.run(
        ["ssh-agent", "-s"], capture_output=True, text=True, check=True
    )
    sock = re.search(r"SSH_AUTH_SOCK=([^;]+);", agent.stdout)[1]
    pid = re.search(r"SSH_AGENT_PID=(\d+);", agent.stdout)[1]
    monkeypatch.setenv("SSH_AUTH_SOCK", sock)
    try:
        subprocess.run(
            ["ssh-add", str(key_path)],
            check=True,
            env={**os.environ, "SSH_AUTH_SOCK": sock},
        )

        async def verify() -> None:
            seen: dict[OutputStream, str] = {}

            def output(stream: OutputStream, chunk: str) -> None:
                seen[stream] = seen.get(stream, "") + chunk

            result = await AsyncLocalCommand().execute(
                LocalCommand(executable="ssh-add", args=("-l",), timeout_seconds=5),
                directory=tmp_path,
                cancel=asyncio.Event(),
                output=output,
            )
            assert result.status == CommandStatus.EXITED
            assert result.exit_code == 0
            assert "devflow-synthetic-test" in seen.get(OutputStream.STDOUT, "")

        asyncio.run(verify())
    finally:
        subprocess.run(["kill", pid], check=False)


def test_redaction_across_read_boundaries() -> None:
    redactor = StreamRedactor()
    assert redactor.feed(b"start\npass") == "start\n"
    assert redactor.feed(b"word=synth") == ""
    assert redactor.feed(b"etic-val") == ""
    assert redactor.feed(b"ue\nend") == "[redacted]\n"
    assert redactor.finish() == "end"
    assert redactor.feed(b"DB_PASSWORD=synthetic\n") == "DB_[redacted]\n"


def test_redacts_private_key_blocks_and_urls() -> None:
    redactor = StreamRedactor()
    output = redactor.feed(
        b"https://fake:synthetic@example.test\n-----BEGIN OPENSSH PRI"
    )
    output += redactor.feed(
        b"VATE KEY-----\nmock-key-body\n-----END OPENSSH PRIVATE KEY-----\nnext\n"
    )
    assert (
        output == "https://[redacted]@example.test\n[Private key redacted]\n\n\nnext\n"
    )


def test_raw_line_and_live_buffer_are_bounded() -> None:
    redactor = StreamRedactor()
    assert redactor.feed(b"x" * MAX_LINE_BYTES) == ""
    assert "hidden" in redactor.feed(b"x")
    assert redactor.feed(b"password=synthetic\n") == redactor.finish() == ""

    output = LiveOutput(capacity=10)
    output.append(OutputStream.STDOUT, "1234567")
    output.append(OutputStream.STDOUT, "abcdefg")
    assert output.text() == "567abcdefg"
    assert output.truncated
    output.append(OutputStream.STDOUT, "X" * 100)
    assert output.text() == "X" * 10
