from __future__ import annotations

from datetime import timedelta
import json
import secrets
from typing import Any
from uuid import uuid4

from .config import AppConfig
from .models import isoformat, utc_now
from .storage import database


ACTIVE_TASK_STATES = {"queued", "running", "cancel_requested"}
TERMINAL_TASK_STATES = {
    "succeeded", "succeeded_with_warnings", "partial", "failed", "cancelled"
}


def _stream_epoch(connection) -> str:
    row = connection.execute("SELECT value FROM app_meta WHERE key = 'stream_epoch'").fetchone()
    if row:
        return str(row["value"])
    value = f"db_{secrets.token_urlsafe(12)}"
    connection.execute("INSERT INTO app_meta(key, value) VALUES ('stream_epoch', ?)", (value,))
    return value


def create_task(
    config: AppConfig,
    kind: str,
    *,
    entity_id: str | None = None,
    parent_task_id: str | None = None,
    phase: str = "queued",
    user_id: str | None = None,
    context_id: str | None = None,
) -> str:
    task_id = f"tsk_{uuid4().hex[:20]}"
    now = isoformat(utc_now())
    with database(config.database) as connection:
        connection.execute(
            """
            INSERT INTO background_tasks(
                task_id, kind, entity_id, parent_task_id, status, phase, user_id, context_id,
                progress_json, snapshot_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, 'queued', ?, ?, ?, '{}', '{}', ?, ?)
            """,
            (task_id, kind, entity_id, parent_task_id, phase, user_id, context_id, now, now),
        )
    emit_task(config, task_id, "task.created", {"kind": kind, "entity_id": entity_id})
    return task_id


def active_task(
    config: AppConfig,
    kind: str,
    entity_id: str | None = None,
    *,
    user_id: str | None = None,
) -> dict | None:
    with database(config.database) as connection:
        owner_clause = " AND user_id = ?" if user_id is not None else ""
        if entity_id is None:
            row = connection.execute(
                "SELECT * FROM background_tasks WHERE kind = ? AND status IN ('queued','running','cancel_requested') "
                + owner_clause + " ORDER BY created_at DESC LIMIT 1",
                (kind, user_id) if user_id is not None else (kind,),
            ).fetchone()
        else:
            row = connection.execute(
                "SELECT * FROM background_tasks WHERE kind = ? AND entity_id = ? "
                "AND status IN ('queued','running','cancel_requested')" + owner_clause
                + " ORDER BY created_at DESC LIMIT 1",
                (kind, entity_id, user_id) if user_id is not None else (kind, entity_id),
            ).fetchone()
        return task_record(row) if row else None


def emit_task(
    config: AppConfig,
    task_id: str,
    event_type: str,
    payload: dict[str, Any] | None = None,
    *,
    phase: str | None = None,
    status: str | None = None,
    progress: dict[str, Any] | None = None,
    result: dict[str, Any] | None = None,
    warnings: list[dict[str, Any]] | None = None,
    error: dict[str, Any] | None = None,
) -> dict[str, Any]:
    now = isoformat(utc_now())
    safe_payload = payload or {}
    with database(config.database) as connection:
        row = connection.execute(
            "SELECT revision, status, phase FROM background_tasks WHERE task_id = ?", (task_id,)
        ).fetchone()
        if not row:
            raise ValueError(f"Unknown task: {task_id}")
        if row["status"] in TERMINAL_TASK_STATES and status not in (None, row["status"]):
            raise ValueError(f"Terminal task cannot transition: {task_id}")
        sequence = connection.execute(
            "SELECT COALESCE(MAX(sequence), 0) + 1 FROM task_events WHERE task_id = ?", (task_id,)
        ).fetchone()[0]
        revision = int(row["revision"]) + 1
        next_phase = phase or row["phase"]
        next_status = status or row["status"]
        snapshot = {
            "task_id": task_id,
            "status": next_status,
            "phase": next_phase,
            "progress": progress or {"mode": "none"},
            "updated_at": now,
        }
        connection.execute(
            """
            UPDATE background_tasks SET status = ?, phase = ?, revision = ?,
                progress_json = COALESCE(?, progress_json), snapshot_json = ?,
                result_json = COALESCE(?, result_json), warnings_json = COALESCE(?, warnings_json),
                error_json = COALESCE(?, error_json), updated_at = ?
            WHERE task_id = ?
            """,
            (
                next_status, next_phase, revision,
                json.dumps(progress, ensure_ascii=False) if progress is not None else None,
                json.dumps(snapshot, ensure_ascii=False),
                json.dumps(result, ensure_ascii=False) if result is not None else None,
                json.dumps(warnings, ensure_ascii=False) if warnings is not None else None,
                json.dumps(error, ensure_ascii=False) if error is not None else None,
                now, task_id,
            ),
        )
        cursor = connection.execute(
            "INSERT INTO task_events(task_id, sequence, event_type, payload_json, occurred_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (task_id, sequence, event_type, json.dumps(safe_payload, ensure_ascii=False), now),
        )
        event_id = int(cursor.lastrowid)
        epoch = _stream_epoch(connection)
        cutoff = isoformat(utc_now() - timedelta(days=30))
        connection.execute(
            "DELETE FROM task_events WHERE occurred_at < ? AND task_id NOT IN "
            "(SELECT task_id FROM background_tasks WHERE status IN ('queued','running','cancel_requested'))",
            (cutoff,),
        )
    return {
        "schema_version": 1,
        "stream_epoch": epoch,
        "event_id": event_id,
        "task_id": task_id,
        "sequence": sequence,
        "revision": revision,
        "event_type": event_type,
        "occurred_at": now,
        "payload": safe_payload,
    }


def task_record(row) -> dict[str, Any]:
    result = dict(row)
    for source, target in (
        ("progress_json", "progress"), ("snapshot_json", "snapshot"),
        ("result_json", "result"), ("warnings_json", "warnings"), ("error_json", "error"),
    ):
        value = result.pop(source, None)
        result[target] = json.loads(value) if value else None
    return result


def list_tasks(config: AppConfig, *, limit: int = 25, user_id: str | None = None) -> list[dict[str, Any]]:
    with database(config.database) as connection:
        if user_id is None:
            rows = connection.execute(
                "SELECT * FROM background_tasks ORDER BY updated_at DESC LIMIT ?", (limit,)
            ).fetchall()
        else:
            rows = connection.execute(
                "SELECT * FROM background_tasks WHERE user_id = ? ORDER BY updated_at DESC LIMIT ?",
                (user_id, limit),
            ).fetchall()
        return [task_record(row) for row in rows]


def get_task(config: AppConfig, task_id: str, *, user_id: str | None = None) -> dict[str, Any] | None:
    with database(config.database) as connection:
        if user_id is None:
            row = connection.execute(
                "SELECT * FROM background_tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
        else:
            row = connection.execute(
                "SELECT * FROM background_tasks WHERE task_id = ? AND user_id = ?", (task_id, user_id)
            ).fetchone()
        return task_record(row) if row else None


def events_after(
    config: AppConfig,
    event_id: int,
    *,
    limit: int = 1000,
    user_id: str | None = None,
) -> tuple[str, list[dict]]:
    with database(config.database) as connection:
        epoch = _stream_epoch(connection)
        if user_id is None:
            rows = connection.execute(
                "SELECT task_events.* FROM task_events WHERE event_id > ? ORDER BY event_id LIMIT ?",
                (event_id, limit),
            ).fetchall()
        else:
            rows = connection.execute(
                """
                SELECT task_events.* FROM task_events
                JOIN background_tasks USING (task_id)
                WHERE task_events.event_id > ? AND background_tasks.user_id = ?
                ORDER BY task_events.event_id LIMIT ?
                """,
                (event_id, user_id, limit),
            ).fetchall()
        events = [
            {
                "schema_version": 1,
                "stream_epoch": epoch,
                "event_id": int(row["event_id"]),
                "task_id": row["task_id"],
                "sequence": int(row["sequence"]),
                "event_type": row["event_type"],
                "occurred_at": row["occurred_at"],
                "payload": json.loads(row["payload_json"]),
            }
            for row in rows
        ]
    return epoch, events


def interrupt_running_tasks(config: AppConfig) -> None:
    with database(config.database) as connection:
        rows = connection.execute(
            "SELECT task_id FROM background_tasks WHERE status IN ('queued','running','cancel_requested')"
        ).fetchall()
    for row in rows:
        emit_task(
            config, row["task_id"], "task.failed", {"code": "interrupted"},
            phase="interrupted", status="failed", error={"code": "interrupted"},
        )
