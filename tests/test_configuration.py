import asyncio
from pathlib import Path

import pytest

from devflow.application.contracts import ConfigurationError
from devflow.domain.configuration import Configuration
from devflow.persistence.configuration import YamlConfiguration

EXAMPLE = Path(__file__).parents[1] / "examples" / "config.example.yaml"


def load(tmp_path: Path, contents: str) -> Configuration:
    config = tmp_path / "config.yaml"
    config.write_text(contents)
    return asyncio.run(YamlConfiguration(config).load())


def test_loads_synthetic_projects_and_commands(tmp_path: Path) -> None:
    config = load(tmp_path, EXAMPLE.read_text())
    project = config.projects[0]
    assert project.id == "studio"
    assert project.environments[0].sync_workflow == config.workflows[0].id
    assert config.workflows[0].step.command.args == ("./sync_fixture.sh", "success")


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("schema_version: 1", "schema_version: 2", "schema_version: 1"),
        ("schema_version: 1", "schema_version: true", "schema_version: 1"),
        (
            "sync_workflow: sync-demo",
            "sync_workflow: missing",
            "unknown workflow 'missing'",
        ),
        ("id: failure", "id: sandbox", "Duplicate ID 'sandbox'"),
        ("id: sync-failure", "id: sync-demo", "Duplicate ID 'sync-demo'"),
        ("id: studio", "id: Invalid ID", r"projects\.0\.id"),
        ("timeout_seconds: 10", "timeout_seconds: -1", "timeout_seconds"),
        ("type: local_command", "type: ssh", r"step\.type"),
        ("name: Sample Studio", "name: [", "Invalid YAML"),
        ("name: Sample Studio", "id: duplicate", "Duplicate YAML key"),
        (
            "name: Sample Studio",
            "name: Sample Studio\n    password: fake-value",
            "Extra inputs",
        ),
    ],
)
def test_invalid_configurations(
    tmp_path: Path, old: str, new: str, message: str
) -> None:
    with pytest.raises(ConfigurationError, match=message) as error:
        load(tmp_path, EXAMPLE.read_text().replace(old, new, 1))
    assert "fake-value" not in str(error.value)


def test_application_launch_enabled_defaults_true_and_rejects_non_bool(
    tmp_path: Path,
) -> None:
    content = EXAMPLE.read_text().replace(
        "      tableplus:\n        bundle_id: com.tinyapp.TablePlus\n",
        "      tableplus:\n        bundle_id: com.tinyapp.TablePlus\n"
        "        enabled: false\n",
        1,
    )
    config = load(tmp_path, content)
    assert config.projects[0].launchers.tableplus.enabled is False
    assert config.projects[0].launchers.pycharm.enabled is True
    with pytest.raises(ConfigurationError, match="enabled"):
        load(tmp_path, content.replace("enabled: false", "enabled: not-a-bool"))


def test_workflow_active_defaults_false_and_rejects_non_bool(tmp_path: Path) -> None:
    content = EXAMPLE.read_text().replace("    active: true\n", "", 1)
    config = load(tmp_path, content)
    # The first workflow had its `active: true` line stripped above; a
    # configuration written before this field existed loads the same way.
    assert config.workflows[0].active is False
    assert config.workflows[1].active is True
    with pytest.raises(ConfigurationError, match="active"):
        load(
            tmp_path,
            content.replace("    active: true\n", "    active: not-a-bool\n", 1),
        )


def test_phase_one_configuration_needs_no_new_fields(tmp_path: Path) -> None:
    content = EXAMPLE.read_text()
    start = content.index("    directory:")
    end = content.index("    environments:", start)
    config = load(tmp_path, content[:start] + content[end:])
    assert config.schema_version == 1
    assert config.projects[0].directory is None
    assert config.projects[0].git_directory is None
    assert config.projects[0].launchers.pycharm is None
    assert config.projects[0].environments[0].sync_workflow == "sync-demo"
