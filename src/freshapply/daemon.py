from __future__ import annotations

from datetime import datetime
import time

from .config import AppConfig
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
    if not enabled:
        return 0
    bot = TelegramBot(config) if config.telegram.enabled else None

    if once:
        result = run_scan(config, enabled)
        if bot:
            queue_scan_notifications(config, result)
            queue_deadline_notifications(config)
            flush_notifications(config, bot, "A")
            flush_notifications(config, bot, "deadline_3d")
        return 1 if result["sources_failed"] and not result["events"] else 0

    from .local_api import start_local_api

    server = start_local_api(config)
    next_due = {id(source): 0.0 for source in enabled}
    digests_sent: set[str] = set()
    try:
        while True:
            monotonic_now = time.monotonic()
            due = [source for source in enabled if monotonic_now >= next_due[id(source)]]
            if due:
                result = run_scan(config, due)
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
            else:
                time.sleep(min(30.0, max(1.0, min(next_due.values()) - time.monotonic())))
    except KeyboardInterrupt:
        return 0
    finally:
        server.shutdown()
        server.server_close()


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
