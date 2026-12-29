import asyncio
from pathlib import Path

import pytest
from pydantic import ValidationError

from devflow.application.developer_tools import DeveloperTools
from devflow.domain.configuration import (
    ApplicationLaunch,
    LaunchKind,
    Project,
    ProjectLaunchers,
)
from devflow.integrations.desktop_contracts import GitStatus, LaunchError, LaunchRequest
from devflow.integrations.macos_launch import MacOSLauncher


class GitFixture:
    async def status(self, directory: Path) -> GitStatus:
        return GitStatus(directory.name, 0, 0, 0)


class RecordingLauncher:
    def __init__(self) -> None:
        self.requests: list[LaunchRequest] = []

    async def request_open(self, request: LaunchRequest) -> None:
        self.requests.append(request)


def test_passes_resolved_local_paths_and_application_arguments(tmp_path: Path) -> None:
    launcher = RecordingLauncher()
    tools = DeveloperTools(GitFixture(), launcher, tmp_path)
    project = Project(
        id="fixture",
        name="Fixture",
        directory="project path",
        git_directory="./repo",
        environments=({"id": "test", "name": "Test", "sync_workflow": "sync"},),
        launchers=ProjectLaunchers(
            pycharm=ApplicationLaunch(
                bundle_id="example.TestEditor", args=("--line", "10")
            ),
            tableplus=ApplicationLaunch(
                application_path="./Fixture.app", target_path="./fixture-document"
            ),
        ),
    )
    for kind in LaunchKind:
        asyncio.run(tools.request_open(project, kind))
    assert launcher.requests == [
        LaunchRequest(
            "example.TestEditor", None, tmp_path / "project path", ("--line", "10")
        ),
        LaunchRequest(
            None, tmp_path / "Fixture.app", tmp_path / "fixture-document", ()
        ),
        LaunchRequest("com.apple.finder", None, tmp_path / "project path", (), True),
        LaunchRequest("com.apple.Terminal", None, tmp_path / "project path", (), True),
    ]
    assert asyncio.run(tools.git_status(project)) == GitStatus("repo", 0, 0, 0)


def test_tableplus_launches_generically_without_a_configured_connection(
    tmp_path: Path,
) -> None:
    launcher = RecordingLauncher()
    tools = DeveloperTools(GitFixture(), launcher, tmp_path)
    project = Project(
        id="fixture",
        name="Fixture",
        environments=({"id": "test", "name": "Test", "sync_workflow": "sync"},),
    )
    assert tools.launch_available(project, LaunchKind.TABLEPLUS) is True
    assert "TablePlus only" in tools.launch_reason(project, LaunchKind.TABLEPLUS)
    asyncio.run(tools.request_open(project, LaunchKind.TABLEPLUS))
    assert launcher.requests == [
        LaunchRequest("com.tinyapp.TablePlus", None, None, (), False)
    ]


def test_tableplus_reports_configured_connection_without_a_reason(
    tmp_path: Path,
) -> None:
    tools = DeveloperTools(GitFixture(), RecordingLauncher(), tmp_path)
    project = Project(
        id="fixture",
        name="Fixture",
        environments=({"id": "test", "name": "Test", "sync_workflow": "sync"},),
        launchers=ProjectLaunchers(
            tableplus=ApplicationLaunch(target_path="./fixture-document")
        ),
    )
    assert tools.launch_available(project, LaunchKind.TABLEPLUS) is True
    assert tools.launch_reason(project, LaunchKind.TABLEPLUS) == ""


def test_explicitly_disabled_launcher_stays_unavailable(tmp_path: Path) -> None:
    tools = DeveloperTools(GitFixture(), RecordingLauncher(), tmp_path)
    project = Project(
        id="fixture",
        name="Fixture",
        environments=({"id": "test", "name": "Test", "sync_workflow": "sync"},),
        launchers=ProjectLaunchers(tableplus=ApplicationLaunch(enabled=False)),
    )
    assert tools.launch_available(project, LaunchKind.TABLEPLUS) is False
    assert "Disabled" in tools.launch_reason(project, LaunchKind.TABLEPLUS)
    with pytest.raises(LaunchError, match="not configured"):
        asyncio.run(tools.request_open(project, LaunchKind.TABLEPLUS))


@pytest.mark.parametrize(
    "values",
    [
        {"bundle_id": "bad id"},
        {"bundle_id": "example.Test", "application_path": "Fixture.app"},
        {"application_path": "/bin/echo"},
        {"target_path": "mysql://local.invalid"},
        {"args": ["--password", "synthetic"]},
        {"args": ["mysql:local-profile"]},
        {"args": ["--url", "mysql://user:fixture@local.invalid"]},
    ],
)
def test_invalid_launch_configuration(values: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ApplicationLaunch.model_validate(values)


def test_macos_launcher_missing_app_and_invalid_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from devflow.integrations import macos_launch
    from devflow.integrations.desktop_process import ProcessResult

    captured: list[tuple[str, ...]] = []

    async def reject_open(*argv: str, timeout: float) -> ProcessResult:
        captured.append(argv)
        return ProcessResult(1, b"", b"fixture application missing")

    monkeypatch.setattr(macos_launch, "capture", reject_open)
    launcher = MacOSLauncher()
    with pytest.raises(LaunchError, match="application bundle was not found"):
        asyncio.run(
            launcher.request_open(
                LaunchRequest(None, tmp_path / "Absent.app", None, ())
            )
        )
    with pytest.raises(LaunchError, match="target does not exist"):
        asyncio.run(
            launcher.request_open(
                LaunchRequest("example.Fixture", None, tmp_path / "absent", ())
            )
        )
    assert captured == []
    file = tmp_path / "fixture.txt"
    file.touch()
    with pytest.raises(LaunchError, match="requires a project directory"):
        asyncio.run(
            launcher.request_open(
                LaunchRequest("com.apple.Terminal", None, file, (), True)
            )
        )
    assert captured == []
    with pytest.raises(LaunchError, match="Check that the selected app is installed"):
        asyncio.run(
            launcher.request_open(LaunchRequest("example.Absent", None, None, ()))
        )
    assert captured == [("/usr/bin/open", "-b", "example.Absent")]


def test_macos_launch_uses_distinct_arguments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from devflow.integrations import macos_launch
    from devflow.integrations.desktop_process import ProcessResult

    application = tmp_path / "Fixture App.app"
    application.mkdir()
    file = tmp_path / "Fixture Document.txt"
    file.touch()

    async def accept_open(*argv: str, timeout: float) -> ProcessResult:
        assert argv == (
            "/usr/bin/open",
            "-a",
            str(application),
            str(file),
            "--args",
            "--line",
            "7",
        )
        return ProcessResult(0, b"", b"")

    monkeypatch.setattr(macos_launch, "capture", accept_open)
    asyncio.run(
        MacOSLauncher().request_open(
            LaunchRequest(None, application, file, ("--line", "7"))
        )
    )
