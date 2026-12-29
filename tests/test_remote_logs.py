import asyncio
from pathlib import Path

import pytest

from devflow.application.logs import LogBuffer
from devflow.domain.configuration import Environment
from devflow.domain.remote import LogRecord, management_url
from devflow.integrations.compose import parse_log
from devflow.integrations.redaction import StreamRedactor
from devflow.persistence.remote_audit import SQLiteRemoteAudit


def test_traceback_chunks_redaction_chain_and_replica_isolation() -> None:
    buffer = LogBuffer()
    redactor = StreamRedactor(("synthetic-needle",))
    for chunk in (
        b"api-1 | INFO before\napi-1 | Trace",
        b'back (most recent call last):\napi-1 |   File "/app/a.py", line 98, in run\n',
        b"api-2 | WARNING unrelated replica\napi-1 | ValueError: synthetic-",
        b"needle\napi-1 | During handling of the above exception, another exception occurred:\n",
        b'api-1 | Traceback (most recent call last):\napi-1 |   File "/app/b.py", line 3\n',
        b"api-1 | RuntimeError: fixture failure\napi-1 | INFO after\n",
    ):
        for line in redactor.feed(chunk).splitlines():
            buffer.append(parse_log("stdout", line))
    assert len(buffer.parser.detected) == 1
    trace = buffer.parser.detected[0]
    assert trace.source == "api-1"
    assert [(frame.file, frame.line) for frame in trace.frames] == [
        ("/app/a.py", 98),
        ("/app/b.py", 3),
    ]
    assert trace.exceptions == (
        "ValueError: [redacted]",
        "RuntimeError: fixture failure",
    )
    assert "INFO before" in trace.context and "INFO after" in trace.context
    assert "WARNING unrelated replica" not in trace.context
    assert "synthetic-needle" not in repr(buffer.records)


def test_log_records_and_context_stay_bounded() -> None:
    buffer = LogBuffer(capacity=10, record_limit=20)
    for index in range(500):
        buffer.append(LogRecord(f"replica-{index}", "x" * 100))
    assert len(buffer.records) == 10 and buffer.discarded == 490
    assert all(len(record.text) == 20 for record in buffer.records)
    assert buffer.records[-1].source == "replica-499"
    buffer.clear()
    assert not buffer.records and buffer.discarded == 0 and not buffer.parser.detected


def test_log_timestamp_and_explicit_severity() -> None:
    record = parse_log("stdout", "api | 2026-01-10T09:00:00Z ERROR Fixture")
    assert record.timestamp == "2026-01-10T09:00:00Z"
    assert record.severity == "ERROR" and record.source == "api"
    assert parse_log("stderr", "ordinary message").severity == ""


@pytest.mark.parametrize(
    "unsafe",
    [
        "file:///tmp/fixture",
        "http://user:fixture@example.invalid",
        "https://example.invalid/?access_token=fixture",
        "https://example.invalid:99999/",
        "https://example.invalid/#token=fixture",
        "https://example.invalid/a b",
    ],
)
def test_management_url_validation(unsafe: str) -> None:
    with pytest.raises(ValueError):
        management_url(unsafe)
    assert (
        management_url("http://127.0.0.1:8123/containers")
        == "http://127.0.0.1:8123/containers"
    )


def test_remote_environment_requires_ssh_for_compose_and_keeps_version_one_contract() -> (
    None
):
    base = {"id": "sample", "name": "Sample", "sync_workflow": "sync"}
    assert Environment.model_validate(base).ssh is None
    with pytest.raises(ValueError, match="require an SSH target"):
        Environment.model_validate(
            base
            | {
                "compose": {
                    "directory": "/demo",
                    "files": ["compose.yml"],
                    "project_name": "demo",
                }
            }
        )


def test_audit_marks_interrupted_commands_unknown_and_preserves_audited_outcomes(
    tmp_path: Path,
) -> None:
    import sqlite3

    async def verify() -> None:
        path = tmp_path / "history.sqlite3"
        audit = SQLiteRemoteAudit(path)
        fields = (
            "project",
            "env",
            "fixture@localhost:22",
            "demo",
            "api",
            "Restart",
            "start",
        )
        await audit.record(("interrupted", *fields, None, "Running", ""))
        await audit.record(("finished", *fields, "end", "Completed", ""))
        await audit.recover()
        with sqlite3.connect(path) as database:
            assert dict(
                database.execute("SELECT id, status FROM remote_operations")
            ) == {
                "interrupted": "Outcome unknown",
                "finished": "Completed",
            }

    asyncio.run(verify())
