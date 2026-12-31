import asyncio
import os
import signal
from collections.abc import Coroutine
from pathlib import Path
from typing import Any

from devflow.domain.configuration import LocalCommand
from devflow.integrations.contracts import (
    CommandResult,
    CommandStatus,
    OutputSink,
    OutputStream,
)
from devflow.integrations.redaction import StreamRedactor

READ_SIZE = 4096
STOP_GRACE_SECONDS = 0.4
PIPE_CLEANUP_SECONDS = 1.0
# SSH_AUTH_SOCK: a local script that shells out to ssh/rsync/scp and relies
# on agent forwarding cannot reach the agent without it (confirmed directly
# with a disposable local ssh-agent: the child reports "Could not open a
# connection to your authentication agent" without this entry). The socket
# path alone grants no capability beyond what the already-running agent
# already allows this user's processes to do - forwarding it is narrower
# than forwarding the whole parent environment, not a new credential.
ENVIRONMENT_KEYS = (
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TMPDIR",
    "SSH_AUTH_SOCK",
)


class AsyncLocalCommand:
    async def execute(
        self,
        command: LocalCommand,
        *,
        directory: Path,
        cancel: asyncio.Event,
        output: OutputSink,
    ) -> CommandResult:
        if cancel.is_set():
            return CommandResult(CommandStatus.CANCELLED)
        spawn = asyncio.create_task(self._spawn(command, directory))
        try:
            process = await asyncio.shield(spawn)
        except asyncio.CancelledError:
            try:
                process = await spawn
            except OSError:
                raise asyncio.CancelledError from None
            await self._stop_group(process.pid)
            await process.communicate()
            raise
        except FileNotFoundError:
            return CommandResult(
                CommandStatus.FAILED,
                diagnostic="Executable or working directory was not found. Check the YAML paths.",
            )
        except PermissionError:
            return CommandResult(
                CommandStatus.FAILED,
                diagnostic="Cannot launch the command. Check executable and directory permissions.",
            )
        except OSError:
            return CommandResult(
                CommandStatus.FAILED,
                diagnostic="Could not launch the command. Check the executable and arguments.",
            )

        assert process.stdout is not None and process.stderr is not None
        completion = asyncio.create_task(
            self._complete(process, process.stdout, process.stderr, output)
        )
        cancellation = asyncio.create_task(cancel.wait())
        try:
            done, _ = await asyncio.wait(
                (completion, cancellation),
                timeout=command.timeout_seconds,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if completion in done:
                return CommandResult(CommandStatus.EXITED, completion.result())
            if cancellation in done:
                return CommandResult(CommandStatus.CANCELLED)
            return CommandResult(
                CommandStatus.TIMED_OUT,
                diagnostic=f"Command timed out after {command.timeout_seconds:g} seconds.",
            )
        finally:
            cancellation.cancel()
            await self._stop_group(process.pid)
            await self._drain(completion)

    @staticmethod
    def _spawn(
        command: LocalCommand, directory: Path
    ) -> Coroutine[Any, Any, asyncio.subprocess.Process]:
        executable = os.path.expanduser(command.executable)
        return asyncio.create_subprocess_exec(
            executable,
            *command.args,
            cwd=directory,
            start_new_session=True,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=READ_SIZE * 4,
            env={key: os.environ[key] for key in ENVIRONMENT_KEYS if key in os.environ},
        )

    @staticmethod
    async def _complete(
        process: asyncio.subprocess.Process,
        stdout: asyncio.StreamReader,
        stderr: asyncio.StreamReader,
        output: OutputSink,
    ) -> int:
        async with asyncio.TaskGroup() as group:
            group.create_task(
                AsyncLocalCommand._read(stdout, OutputStream.STDOUT, output)
            )
            group.create_task(
                AsyncLocalCommand._read(stderr, OutputStream.STDERR, output)
            )
            exit_code = await process.wait()
        return exit_code

    @staticmethod
    async def _read(
        reader: asyncio.StreamReader, stream: OutputStream, output: OutputSink
    ) -> None:
        redactor = StreamRedactor()
        while chunk := await reader.read(READ_SIZE):
            if text := redactor.feed(chunk):
                output(stream, text)
            # A ready reader may complete synchronously under sustained output.
            await asyncio.sleep(0)
        if text := redactor.finish():
            output(stream, text)

    @staticmethod
    async def _stop_group(pid: int) -> None:
        try:
            os.killpg(pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        await asyncio.sleep(STOP_GRACE_SECONDS)
        try:
            os.killpg(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    @staticmethod
    async def _drain(completion: asyncio.Task[int]) -> None:
        try:
            async with asyncio.timeout(PIPE_CLEANUP_SECONDS):
                await completion
        except TimeoutError:
            # Descendants that explicitly leave the process group can retain pipes.
            pass
