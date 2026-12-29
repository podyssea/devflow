import asyncio
import os
from collections.abc import Iterator
from pathlib import Path

from devflow.integrations.desktop_contracts import GitError, GitStatus
from devflow.integrations.desktop_process import OutputLimitExceeded, capture

GIT_TIMEOUT_SECONDS = 5.0


def _records(output: bytes) -> Iterator[bytes]:
    offset = 0
    while offset < len(output):
        end = output.find(b"\0", offset)
        if end == -1:
            raise GitError("Git returned incomplete status data. Refresh to try again.")
        yield output[offset:end]
        offset = end + 1


def parse_status(output: bytes) -> GitStatus:
    branch: str | None = None
    branch_seen = False
    modified = staged = untracked = 0
    records = iter(_records(output))
    for record in records:
        if record.startswith(b"# branch.head "):
            name = record.removeprefix(b"# branch.head ")
            branch = None if name == b"(detached)" else name.decode("utf-8", "replace")
            branch_seen = True
        elif record.startswith((b"1 ", b"2 ", b"u ")):
            if len(record) < 5 or record[4:5] != b" ":
                raise GitError("Git returned unexpected status data.")
            staged += record[2:3] != b"."
            modified += record[3:4] != b"."
            if record.startswith(b"2 ") and next(records, None) is None:
                raise GitError("Git returned incomplete rename data.")
        elif record.startswith(b"? "):
            untracked += 1
    if not branch_seen:
        raise GitError(
            "Git returned no branch information. Check the installed Git version."
        )
    return GitStatus(branch, modified, staged, untracked)


class LocalGitStatus:
    def __init__(
        self, executable: str = "git", timeout: float = GIT_TIMEOUT_SECONDS
    ) -> None:
        self._executable = executable
        self._timeout = timeout

    async def status(self, directory: Path) -> GitStatus:
        try:
            exists = await asyncio.to_thread(directory.is_dir)
        except OSError:
            raise GitError(
                "Could not access the configured Git directory. Check its permissions."
            ) from None
        if not exists:
            raise GitError(
                "Git directory does not exist. Check the project's path in config.yaml."
            )
        env = {
            key: os.environ[key]
            for key in ("PATH", "HOME", "TMPDIR")
            if key in os.environ
        }
        env.update(LC_ALL="C", GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0")
        try:
            result = await capture(
                self._executable,
                "--no-optional-locks",
                "-c",
                "core.fsmonitor=false",
                "-C",
                str(directory),
                "status",
                "--porcelain=v2",
                "--branch",
                "--untracked-files=all",
                "--ignore-submodules=none",
                "-z",
                timeout=self._timeout,
                env=env,
            )
        except FileNotFoundError:
            raise GitError(
                "Git is unavailable. Install Git and check the app's PATH."
            ) from None
        except TimeoutError:
            raise GitError("Git status timed out. Use Refresh to try again.") from None
        except OutputLimitExceeded:
            raise GitError(
                "Git status is too large to display. Check this repository in PyCharm."
            ) from None
        except OSError:
            raise GitError(
                "Could not run Git. Check the installation and file permissions."
            ) from None

        if result.code:
            if (
                b"not a git repository" in result.stderr
                or b"must be run in a work tree" in result.stderr
            ):
                raise GitError("The configured directory is not a Git working tree.")
            if b"dubious ownership" in result.stderr:
                raise GitError(
                    "Git rejected the repository ownership. Review it in PyCharm or Terminal."
                )
            raise GitError(
                "Git could not read this working tree. Check its path and permissions."
            )

        return parse_status(result.stdout)
