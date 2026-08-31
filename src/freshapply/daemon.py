from __future__ import annotations

from datetime import datetime
import os
import secrets
import time

from .config import AppConfig
from .dashboard import refresh_job_matches
from .events import active_task, create_task, emit_task
from .income import DEFAULT_INCOME_SOURCES, run_income_scan
from .models import utc_now
from .radar import run_scan
from .storage import database
from .telegram import (
    TelegramBot,
    flush_notifications,
    handle_inbound,
    queue_deadline_notifications,
    queue_scan_notifications,
)


def run_daemon(config: AppConfig, *, once: bool = False) -> int:
    enabled = [source for source in config.sources if source.enabled]
    bot = TelegramBot(config) if config.telegram.enabled else None

    if once:
        if not enabled:
            return 0
        result = run_scan(config, enabled)
        if bot:
            queue_scan_notifications(config, result)
            queue_deadline_notifications(config)
            flush_notifications(config, bot, "A")
            flush_notifications(config, bot, "deadline_3d")
        return 1 if result["sources_failed"] and not result["events"] else 0

    from .local_api import start_local_api
    from .runtime import start_ui_process

    worker_only = os.environ.get("FRESHAPPLY_WORKER_ONLY", "").casefold() in {"1", "true", "yes"}
    session_token = os.environ.setdefault("FRESHAPPLY_SESSION_TOKEN", secrets.token_urlsafe(32))
    server = None if worker_only else start_local_api(config)
    ui_process = None if worker_only else start_ui_process(session_token)
    next_due = {id(source): 0.0 for source in enabled}
    next_income_due = 0.0
    digests_sent: set[str] = set()
    try:
        while True:
            if not worker_only and ui_process is not None and ui_process.poll() is not None:
                ui_process = start_ui_process(session_token)
            monotonic_now = time.monotonic()
            if monotonic_now >= next_income_due and not active_task(
                config, "income_scan", user_id="local-nam"
            ):
                income_task_id = create_task(
                    config, "income_scan", phase="queued", user_id="local-nam"
                )
                emit_task(
                    config, income_task_id, "task.started", {"radar": "income", "scheduled": True},
                    phase="contacting_income_sources", status="running",
                    progress={
                        "mode": "determinate", "completed": 0,
                        "total": len(DEFAULT_INCOME_SOURCES), "unit": "sources",
                    },
                )
                try:
                    income_result = run_income_scan(config, task_id=income_task_id)
                    terminal = "succeeded_with_warnings" if income_result["warnings"] else "succeeded"
                    emit_task(
                        config, income_task_id, "income.scan.completed",
                        {"observed": len(income_result["observed"]), "scheduled": True},
                        phase="income_shortlist_ready", status=terminal,
                        progress={
                            "mode": "determinate", "completed": len(DEFAULT_INCOME_SOURCES),
                            "total": len(DEFAULT_INCOME_SOURCES), "unit": "sources",
                        },
                        result=income_result, warnings=income_result["warnings"],
                    )
                except Exception as exc:
                    emit_task(
                        config, income_task_id, "task.failed", {"message": str(exc)},
                        phase="failed", status="failed", error={"message": str(exc)},
                    )
                next_income_due = monotonic_now + 2 * 60 * 60
            due = [source for source in enabled if monotonic_now >= next_due[id(source)]]
            if due:
                task_id = create_task(config, "scan", phase="queued")
                emit_task(
                    config, task_id, "task.started", {"source_count": len(due), "scheduled": True},
                    phase="contacting_sources", status="running",
                    progress={"mode": "determinate", "completed": 0, "total": len(due), "unit": "sources"},
                )
                try:
                    result = run_scan(config, due, task_id=task_id)
                    emit_task(config, task_id, "scan.canonicalized", result.get("dedup", {}), phase="ranking")
                    refresh_job_matches(config, force=True)
                    emit_task(
                        config, task_id, "scan.matches.found",
                        {"a": sum(1 for item in result.get("notable", []) if item.get("bucket") == "A"),
                         "b": sum(1 for item in result.get("notable", []) if item.get("bucket") == "B")},
                        phase="publishing",
                    )
                    emit_task(
                        config, task_id, "scan.completed", result, phase="complete",
                        status="partial" if result.get("sources_failed") else "succeeded", result=result,
                    )
                except Exception as exc:
                    emit_task(
                        config, task_id, "task.failed", {"message": str(exc)}, phase="failed",
                        status="failed", error={"message": str(exc)},
                    )
                    result = {"sources_failed": len(due), "events": {}, "notable": [], "errors": [{"error": str(exc)}]}
                for source in due:
                    next_due[id(source)] = monotonic_now + _effective_cadence(config, source)
                if bot:
                    queue_scan_notifications(config, result)
                    queue_deadline_notifications(config)
                    flush_notifications(config, bot, "A")
                    flush_notifications(config, bot, "deadline_3d")

            if bot:
                local_now = datetime.now().astimezone()
                digest_key = f"{local_now.date().isoformat()}-{local_now.hour}"
                if local_now.hour in config.telegram.digest_hours and digest_key not in digests_sent:
                    flush_notifications(config, bot, "B")
                    digests_sent.add(digest_key)
                handle_inbound(config, bot)
            elif enabled:
                time.sleep(min(30.0, max(1.0, min(next_due.values()) - time.monotonic())))
            else:
                time.sleep(2.0)
    except KeyboardInterrupt:
        return 0
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
        if ui_process and ui_process.poll() is None:
            ui_process.terminate()


def _effective_cadence(config: AppConfig, source) -> int:
    base = max(60, source.policy.cadence_seconds)
    with database(config.database) as connection:
        mature = connection.execute(
            "SELECT 1 FROM source_runs WHERE source = ? AND board = ? "
            "GROUP BY source, board HAVING julianday('now') - julianday(MIN(started_at)) >= 30",
            (source.kind.lower(), source.board),
        ).fetchone()
        produced = connection.execute(
            """
            SELECT 1 FROM notifications n
            JOIN job_entities e ON e.entity_id = n.entity_id
            JOIN jobs j ON j.job_key = e.canonical_job_key
            WHERE j.source = ? LIMIT 1
            """,
            (source.kind.lower(),),
        ).fetchone()
    return min(86400, base * 4) if mature and not produced else base
