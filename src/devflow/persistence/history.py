import asyncio
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from devflow.application.contracts import HistoryError
from devflow.domain.runs import Run, RunStatus

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    environment_id TEXT NOT NULL,
    workflow_id TEXT NOT NULL,
    queued_at TEXT NOT NULL,
    started_at TEXT,
    completed_at TEXT,
    status TEXT NOT NULL,
    exit_code INTEGER,
    diagnostic TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_run_per_target
    ON runs (project_id, environment_id) WHERE status IN ('queued', 'running');
CREATE INDEX IF NOT EXISTS recent_runs ON runs (queued_at DESC);
"""


class SQLiteRunHistory:
    def __init__(self, path: Path) -> None:
        self.path = path

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        database = sqlite3.connect(self.path, timeout=3.0)
        database.row_factory = sqlite3.Row
        try:
            with database:
                yield database
        finally:
            database.close()

    async def _run[Result](self, operation: Callable[[], Result]) -> Result:
        try:
            return await asyncio.to_thread(operation)
        except (sqlite3.Error, OSError):
            raise HistoryError(
                "Could not access run history. Check the application data directory "
                "and available disk space."
            ) from None

    async def initialize(self) -> None:
        await self._run(self._initialize)

    def _initialize(self) -> None:
        with self._connect() as database:
            database.executescript(SCHEMA)
            database.execute(
                """UPDATE runs SET status = ?, completed_at = ?, diagnostic = ?
                   WHERE status IN (?, ?)""",
                (
                    RunStatus.INTERRUPTED,
                    datetime.now(UTC).isoformat(),
                    "DevFlow stopped before recording the outcome. Check whether work is still active.",
                    RunStatus.QUEUED,
                    RunStatus.RUNNING,
                ),
            )

    async def create(self, run: Run) -> None:
        def insert() -> None:
            with self._connect() as database:
                database.execute(
                    """INSERT INTO runs
                       (id, project_id, environment_id, workflow_id, queued_at, status)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (
                        run.id,
                        run.project_id,
                        run.environment_id,
                        run.workflow_id,
                        run.queued_at.isoformat(),
                        run.status,
                    ),
                )

        await self._run(insert)

    async def update(self, run: Run, *, previous: RunStatus) -> None:
        def save() -> None:
            with self._connect() as database:
                cursor = database.execute(
                    """UPDATE runs SET status = ?, started_at = ?, completed_at = ?,
                       exit_code = ?, diagnostic = ? WHERE id = ? AND status = ?""",
                    (
                        run.status,
                        run.started_at.isoformat() if run.started_at else None,
                        run.completed_at.isoformat() if run.completed_at else None,
                        run.exit_code,
                        run.diagnostic,
                        run.id,
                        previous,
                    ),
                )
                if cursor.rowcount != 1:
                    raise HistoryError(
                        "Run history changed unexpectedly. Restart DevFlow to recover."
                    )

        await self._run(save)

    async def recent(self) -> list[Run]:
        return await self._run(self._recent)

    def _recent(self) -> list[Run]:
        with self._connect() as database:
            rows = database.execute(
                "SELECT * FROM runs ORDER BY queued_at DESC LIMIT 200"
            ).fetchall()

        return [
            Run(
                id=row["id"],
                project_id=row["project_id"],
                environment_id=row["environment_id"],
                workflow_id=row["workflow_id"],
                queued_at=datetime.fromisoformat(row["queued_at"]),
                started_at=datetime.fromisoformat(row["started_at"])
                if row["started_at"]
                else None,
                completed_at=(
                    datetime.fromisoformat(row["completed_at"])
                    if row["completed_at"]
                    else None
                ),
                status=RunStatus(row["status"]),
                exit_code=row["exit_code"],
                diagnostic=row["diagnostic"],
            )
            for row in rows
        ]
