import asyncio
import os
import signal
from dataclasses import dataclass

READ_SIZE = 16384
MAX_OUTPUT = 2 * 1024 * 1024


class OutputLimitExceeded(Exception):
    pass


@dataclass(frozen=True)
class ProcessResult:
    code: int
    stdout: bytes
    stderr: bytes


async def _read_limited(stream: asyncio.StreamReader) -> bytes:
    output = bytearray()
    while chunk := await stream.read(READ_SIZE):
        output.extend(chunk)
        if len(output) > MAX_OUTPUT:
            raise OutputLimitExceeded
        await asyncio.sleep(0)
    return bytes(output)


async def _kill_and_reap(process: asyncio.subprocess.Process) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    await process.communicate()


async def capture(
    *argv: str, timeout: float, env: dict[str, str] | None = None
) -> ProcessResult:
    """Capture a bounded response from a short-lived desktop integration command."""
    spawn = asyncio.create_task(
        asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
            start_new_session=True,
        )
    )
    try:
        process = await asyncio.shield(spawn)
    except asyncio.CancelledError:
        try:
            process = await spawn
        except OSError:
            pass
        else:
            await _kill_and_reap(process)
        raise

    assert process.stdout is not None and process.stderr is not None
    readers = (
        asyncio.create_task(_read_limited(process.stdout)),
        asyncio.create_task(_read_limited(process.stderr)),
    )
    try:
        async with asyncio.timeout(timeout):
            stdout, stderr = await asyncio.gather(*readers)
            return ProcessResult(await process.wait(), stdout, stderr)
    except (TimeoutError, OutputLimitExceeded, asyncio.CancelledError, OSError):
        for task in readers:
            task.cancel()
        await asyncio.gather(*readers, return_exceptions=True)
        await _kill_and_reap(process)
        raise
