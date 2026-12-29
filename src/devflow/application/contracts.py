from pathlib import Path
from typing import Protocol

from devflow.domain.configuration import Configuration
from devflow.domain.runs import Run, RunStatus


class ConfigurationError(Exception):
    pass


class HistoryError(Exception):
    pass


class ConfigurationSource(Protocol):
    path: Path

    async def load(self) -> Configuration: ...


class RunHistory(Protocol):
    async def initialize(self) -> None: ...

    async def create(self, run: Run) -> None: ...

    async def update(self, run: Run, *, previous: RunStatus) -> None: ...

    async def recent(self) -> list[Run]: ...

    async def latest_outcomes(self) -> dict[tuple[str, str], RunStatus]: ...
