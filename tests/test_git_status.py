import asyncio
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from devflow.integrations.desktop_contracts import GitError, GitStatus
from devflow.integrations.git_status import LocalGitStatus


def git(directory: Path, *args: str) -> None:
    subprocess.run(
        ("git", "-C", str(directory), *args), check=True, capture_output=True
    )


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    if shutil.which("git") is None:
        pytest.skip("Git executable is required for synthetic repository tests.")
    path = tmp_path / "synthetic repo"
    path.mkdir()
    git(path, "init", "-b", "fixture")
    (path / "tracked").write_text("initial")
    (path / "rename from").write_text("rename fixture")
    git(path, "add", ".")
    git(
        path,
        "-c",
        "user.name=DevFlow Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "-c",
        "core.hooksPath=/dev/null",
        "commit",
        "-m",
        "fixture",
    )
    return path


def test_git_clean_dirty_and_mixed_changes(repository: Path) -> None:
    reader = LocalGitStatus()
    assert asyncio.run(reader.status(repository)) == GitStatus("fixture", 0, 0, 0)
    (repository / "tracked").write_text("staged")
    git(repository, "add", "tracked")
    (repository / "tracked").write_text("modified after staging")
    (repository / "untracked one").touch()
    (repository / "untracked\n two").touch()
    git(repository, "mv", "rename from", "? rename to")
    initial_index = (repository / ".git/index").read_bytes()
    result = asyncio.run(reader.status(repository))
    assert result == GitStatus("fixture", 1, 2, 2)
    assert result.dirty
    assert (repository / ".git/index").read_bytes() == initial_index


def test_git_detached_head(repository: Path) -> None:
    git(repository, "checkout", "--detach")
    assert asyncio.run(LocalGitStatus().status(repository)) == GitStatus(None, 0, 0, 0)


def test_git_invalid_repository_paths(tmp_path: Path) -> None:
    with pytest.raises(GitError, match="does not exist"):
        asyncio.run(LocalGitStatus().status(tmp_path / "no-directory"))
    if shutil.which("git") is None:
        pytest.skip(
            "Git executable is required to exercise invalid working tree status."
        )
    with pytest.raises(GitError, match="not a Git working tree"):
        asyncio.run(LocalGitStatus().status(tmp_path))


def test_git_executable_missing(tmp_path: Path) -> None:
    with pytest.raises(GitError, match="Git is unavailable"):
        asyncio.run(
            LocalGitStatus(executable=str(tmp_path / "no-git")).status(tmp_path)
        )


def test_git_timeout(tmp_path: Path) -> None:
    executable = tmp_path / "slow-git"
    executable.write_text("#!/bin/sh\nsleep 30\n")
    executable.chmod(stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR)
    with pytest.raises(GitError, match="timed out"):
        asyncio.run(
            LocalGitStatus(executable=str(executable), timeout=0.07).status(tmp_path)
        )
