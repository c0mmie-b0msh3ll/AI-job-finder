from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from typing import Iterable
from uuid import uuid4

from .config import AppConfig, SourceConfig, load_vault
from .models import parse_datetime, utc_now
from .ranking import rank_job
from .sources import SourceError, fetch_source
from .storage import (
    age_manual_imports,
    close_expired,
    close_missing,
    database,
    entity_for_job,
    get_job,
    posting_from_record,
    rebuild_dedup,
    record_source_run,
    significant_version_change,
    upsert_job,
)


def run_scan(
    config: AppConfig,
    sources: Iterable[SourceConfig] | None = None,
    *,
    observed_at: datetime | None = None,
    task_id: str | None = None,
) -> dict:
    selected = list(sources) if sources is not None else [source for source in config.sources if source.enabled]
    scan_id = str(uuid4())
    observed_at = observed_at or utc_now()
    events: list[dict[str, str]] = []
    errors: list[dict[str, str]] = []
    warnings: list[dict] = []
    successful_runs: list[tuple[str, str]] = []

    for source_index, source in enumerate(selected):
        run_id = str(uuid4())
        started_at = utc_now()
        if task_id:
            from .events import emit_task
            emit_task(
                config,
                task_id,
                "scan.source.started",
                {"source": source.kind, "board": source.board},
                phase="fetching",
                progress={
                    "mode": "determinate", "completed": source_index,
                    "total": len(selected), "unit": "sources",
                },
            )
        try:
            fetched = fetch_source(source, config.request_timeout_seconds, config.user_agent)
        except SourceError as exc:
            with database(config.database) as connection:
                record_source_run(
                    connection,
                    run_id=run_id,
                    source=source.kind.lower(),
                    board=source.board,
                    started_at=started_at,
                    finished_at=utc_now(),
                    complete=False,
                    status="failed",
                    error=str(exc),
                )
            errors.append({"source": source.kind, "board": source.board, "error": str(exc)})
            if task_id:
                emit_task(
                    config,
                    task_id,
                    "scan.source.failed",
                    {"source": source.kind, "board": source.board, "error": str(exc)},
                    progress={
                        "mode": "determinate", "completed": source_index + 1,
                        "total": len(selected), "unit": "sources",
                    },
                )
            continue

        with database(config.database) as connection:
            for job in fetched.jobs:
                event = upsert_job(connection, job, scan_id, observed_at)
                events.append({"job_key": job.key, "event": event})
            if source.policy.authoritative:
                storage_sources = {job.source for job in fetched.jobs} or {source.kind.lower()}
                for storage_source in storage_sources:
                    for key in close_missing(
                        connection,
                        storage_source,
                        source.board,
                        scan_id,
                        observed_at,
                        complete=fetched.complete,
                        required_complete_scans=2,
                    ):
                        events.append({"job_key": key, "event": "closed"})
            record_source_run(
                connection,
                run_id=run_id,
                source=source.kind.lower(),
                board=source.board,
                started_at=started_at,
                finished_at=utc_now(),
                complete=fetched.complete,
                status="success" if fetched.complete else "partial",
                fetched_count=len(fetched.jobs),
                canonical_count=len(fetched.jobs),
                warnings=fetched.warnings,
                stats=fetched.stats,
            )
            successful_runs.append((run_id, source.board))
        if fetched.warnings:
            warnings.append({"source": source.kind, "board": source.board, "warnings": fetched.warnings})
        if task_id:
            emit_task(
                config,
                task_id,
                "scan.source.completed",
                {
                    "source": source.kind, "board": source.board,
                    "fetched": len(fetched.jobs), "complete": fetched.complete,
                    "warnings": fetched.warnings,
                },
                progress={
                    "mode": "determinate", "completed": source_index + 1,
                    "total": len(selected), "unit": "sources",
                },
            )

    with database(config.database) as connection:
        dedup = rebuild_dedup(connection)
        for run_id, board in successful_runs:
            canonical_count = connection.execute(
                "SELECT COUNT(*) FROM jobs WHERE board = ? AND last_scan_id = ? "
                "AND job_key NOT IN (SELECT job_key FROM job_duplicates)",
                (board, scan_id),
            ).fetchone()[0]
            connection.execute(
                "UPDATE source_runs SET canonical_count = ? WHERE run_id = ?",
                (canonical_count, run_id),
            )
        import_aging = age_manual_imports(connection, observed_at)
        expired = close_expired(connection, observed_at)
        events.extend({"job_key": key, "event": "closed"} for key in expired)
        vault = load_vault(config.career_vault)
        notable: list[dict] = []
        for event in events:
            if event["event"] == "unchanged":
                continue
            record = get_job(connection, event["job_key"])
            if not record:
                continue
            posting = posting_from_record(record)
            match = rank_job(
                posting,
                config.preferences,
                vault,
                parse_datetime(record["first_seen_at"]) or observed_at,
                observed_at,
            )
            notable.append(
                {
                    **event,
                    "entity_id": entity_for_job(connection, event["job_key"]),
                    "version_hash": record["content_hash"],
                    "company": record["company"],
                    "title": record["title"],
                    "location": record["location"],
                    "url": record["url"],
                    "score": match.score,
                    "bucket": match.bucket,
                    "eligible": match.eligible,
                    "blockers": match.blockers,
                    "significant_change": (
                        event["event"] != "changed"
                        or significant_version_change(connection, event["job_key"])
                    ),
                }
            )

    counts = Counter(event["event"] for event in events)
    return {
        "scan_id": scan_id,
        "observed_at": observed_at.isoformat(),
        "sources_succeeded": len(selected) - len(errors),
        "sources_failed": len(errors),
        "events": dict(counts),
        "dedup": dedup,
        "import_aging": import_aging,
        "notable_count": len(notable),
        "notable": notable[:50],
        "notable_truncated": len(notable) > 50,
        "warnings": warnings,
        "errors": errors,
    }
