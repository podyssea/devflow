import asyncio
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from devflow.domain.remote import Acknowledgement, UnresolvedOperation
from devflow.integrations.remote_contracts import RemoteError

SCHEMA = """
CREATE TABLE IF NOT EXISTS remote_operations (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    environment_id TEXT NOT NULL,
    endpoint TEXT NOT NULL,
    compose_project TEXT NOT NULL,
    service TEXT,
    action TEXT NOT NULL,
    started_at TEXT NOT NULL,
    completed_at TEXT,
    status TEXT NOT NULL,
    diagnostic TEXT NOT NULL,
    target_route TEXT,
    daemon_id TEXT,
    host_key TEXT
)
"""

ACKNOWLEDGEMENTS = """
CREATE TABLE IF NOT EXISTS remote_operation_acknowledgements (
    operation_id TEXT PRIMARY KEY REFERENCES remote_operations(id),
    acknowledged_at TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    endpoint TEXT NOT NULL,
    target_route TEXT NOT NULL,
    daemon_id TEXT NOT NULL,
    host_key TEXT NOT NULL
)
"""


class SQLiteRemoteAudit:
    def __init__(self, path: Path) -> None:
        self.path = path

    async def recover(self) -> list[UnresolvedOperation]:
        def repair(db: sqlite3.Connection) -> list[UnresolvedOperation]:
            db.execute(
                """UPDATE remote_operations SET status = 'Outcome unknown', completed_at = ?,
                   diagnostic = 'DevFlow closed before confirming the remote outcome.'
                   WHERE status = 'Running'""",
                (datetime.now(UTC).isoformat(),),
            )
            rows = db.execute(
                """SELECT operation.* FROM remote_operations AS operation
                   LEFT JOIN remote_operation_acknowledgements AS receipt
                       ON receipt.operation_id = operation.id
                   WHERE operation.status = 'Outcome unknown' AND receipt.operation_id IS NULL
                   ORDER BY operation.started_at, operation.id"""
            )
            return [
                UnresolvedOperation(
                    row["id"],
                    row["project_id"],
                    row["environment_id"],
                    row["endpoint"],
                    row["compose_project"],
                    row["service"],
                    row["action"],
                    datetime.fromisoformat(row["completed_at"])
                    if row["completed_at"]
                    else None,
                    row["target_route"],
                    row["daemon_id"],
                )
                for row in rows
            ]

        return await self._transaction(repair)

    async def record(
        self,
        values: tuple[str | None, ...],
        *,
        route: str | None = None,
        daemon_id: str | None = None,
        host_key: str | None = None,
    ) -> None:
        def save(db: sqlite3.Connection) -> None:
            result = db.execute(
                """INSERT INTO remote_operations (
                       id, project_id, environment_id, endpoint, compose_project, service,
                       action, started_at, completed_at, status, diagnostic, target_route,
                       daemon_id, host_key
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET completed_at = excluded.completed_at,
                   status = excluded.status, diagnostic = excluded.diagnostic
                   WHERE remote_operations.status = 'Running'""",
                (*values, route, daemon_id, host_key),
            )
            if result.rowcount != 1:
                raise RemoteError("The remote audit record is already final.")

        await self._transaction(save)

    async def acknowledge(self, receipt: Acknowledgement) -> None:
        def save(db: sqlite3.Connection) -> None:
            target = receipt.target
            compose = target.compose
            if compose is None:
                raise RemoteError("Compose is not configured for this acknowledgement.")
            observed = receipt.observed_at.isoformat()
            result = db.execute(
                """INSERT INTO remote_operation_acknowledgements
                       (operation_id, acknowledged_at, observed_at, endpoint, target_route, daemon_id, host_key)
                   SELECT id, ?, ?, endpoint, target_route, daemon_id, ?
                   FROM remote_operations
                   WHERE id = ? AND status = 'Outcome unknown' AND completed_at <= ?
                     AND endpoint = ? AND compose_project = ? AND target_route = ? AND daemon_id = ?""",
                (
                    datetime.now(UTC).isoformat(),
                    observed,
                    receipt.host_key,
                    receipt.operation_id,
                    observed,
                    target.endpoint,
                    compose.project_name,
                    target.compose_route,
                    receipt.daemon_id,
                ),
            )
            if result.rowcount != 1:
                raise RemoteError(
                    "The audit no longer matches this observation. The mutation guard remains active."
                )

        await self._transaction(save)

    async def _transaction[T](self, action: Callable[[sqlite3.Connection], T]) -> T:
        def execute() -> T:
            with closing(sqlite3.connect(self.path, timeout=3)) as db, db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA foreign_keys = ON")
                db.execute("BEGIN IMMEDIATE")
                db.execute(SCHEMA)
                columns = {
                    row["name"]
                    for row in db.execute("PRAGMA table_info(remote_operations)")
                }
                for name in ("target_route", "daemon_id", "host_key"):
                    if name not in columns:
                        db.execute(
                            f"ALTER TABLE remote_operations ADD COLUMN {name} TEXT"
                        )
                db.execute(ACKNOWLEDGEMENTS)
                return action(db)

        try:
            return await asyncio.to_thread(execute)
        except (OSError, sqlite3.Error, ValueError):
            raise RemoteError(
                "Could not read or save remote operation history. Check the application data directory."
            ) from None
