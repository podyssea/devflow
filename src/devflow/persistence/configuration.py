import asyncio
from collections.abc import Hashable, Iterable
from pathlib import Path

import yaml
from pydantic import ValidationError
from yaml.nodes import MappingNode

from devflow.application.contracts import ConfigurationError
from devflow.domain.configuration import Configuration

MAX_CONFIGURATION_BYTES = 256 * 1024


class UniqueKeyLoader(yaml.SafeLoader):
    def construct_mapping(
        self, node: MappingNode, deep: bool = False
    ) -> dict[Hashable, object]:
        self.flatten_mapping(node)
        mapping = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, Hashable):
                raise ConfigurationError("YAML mapping keys must be scalar values.")
            if key in mapping:
                line = key_node.start_mark.line + 1
                raise ConfigurationError(f"Duplicate YAML key on line {line}.")
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


def require_unique(ids: Iterable[str], scope: str) -> set[str]:
    seen: set[str] = set()
    for identifier in ids:
        if identifier in seen:
            raise ConfigurationError(f"Duplicate ID '{identifier}' in {scope}.")
        seen.add(identifier)
    return seen


class YamlConfiguration:
    def __init__(self, path: Path) -> None:
        self.path = path

    async def load(self) -> Configuration:
        return await asyncio.to_thread(self._load)

    def _load(self) -> Configuration:
        try:
            with self.path.open("rb") as source:
                contents = source.read(MAX_CONFIGURATION_BYTES + 1)
        except FileNotFoundError:
            raise ConfigurationError(
                "Configuration file is missing. Copy the synthetic example to the Settings "
                "directory, then reload configuration."
            ) from None
        except OSError:
            raise ConfigurationError(
                "Could not read the configuration file. Check file permissions."
            ) from None

        if len(contents) > MAX_CONFIGURATION_BYTES:
            raise ConfigurationError("Configuration exceeds 256 KiB.")

        try:
            raw = yaml.load(contents, Loader=UniqueKeyLoader)
        except (yaml.YAMLError, RecursionError) as error:
            mark = getattr(error, "problem_mark", None)
            location = (
                f" on line {mark.line + 1}, column {mark.column + 1}" if mark else ""
            )
            raise ConfigurationError(
                f"Invalid YAML{location}. Check the file syntax."
            ) from None

        if not isinstance(raw, dict):
            raise ConfigurationError("Configuration must be a YAML mapping.")
        version = raw.get("schema_version")
        if type(version) is not int or version != 1:
            raise ConfigurationError(
                "Unsupported or missing schema_version. Use schema_version: 1 and the "
                "structure in the synthetic example."
            )

        try:
            config = Configuration.model_validate(raw)
        except ValidationError as error:
            details = []
            for item in error.errors(
                include_url=False, include_context=False, include_input=False
            ):
                field = ".".join(str(part) for part in item["loc"])
                details.append(f"{field}: {item['msg']}")
            raise ConfigurationError(
                "Invalid configuration. " + "\n".join(details[:8])
            ) from None

        workflow_ids = require_unique(
            (workflow.id for workflow in config.workflows), "workflows"
        )
        require_unique((project.id for project in config.projects), "projects")
        for project in config.projects:
            require_unique(
                (environment.id for environment in project.environments),
                f"environments for project '{project.id}'",
            )
            for environment in project.environments:
                if environment.sync_workflow not in workflow_ids:
                    raise ConfigurationError(
                        f"Project '{project.id}' environment '{environment.id}' references "
                        f"unknown workflow '{environment.sync_workflow}'."
                    )

        return config


def validate_configuration_structure(path: Path) -> bool:
    """Read-only, synchronous structural validation of a candidate DevFlow
    configuration file - reuses the exact schema and cross-reference
    checks `YamlConfiguration.load()` applies (supported schema version,
    full `Configuration` model validation, unique IDs, resolved workflow
    references), so profile registration accepts exactly the
    configurations the app itself would actually accept - never a looser
    or stricter ad hoc rule, and never a Boolean or out-of-range
    `schema_version` silently treated as valid. Never resolves
    credentials, executes workflows, connects remotely, or initialises
    persistence - every check it reuses is pure data validation.
    """
    try:
        YamlConfiguration(path)._load()
    except ConfigurationError:
        return False
    return True
