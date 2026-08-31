from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any

from .config import load_config, load_vault
from .models import parse_datetime, utc_now
from .ingest import ingest_file, ingest_text
from .packets import build_packet, write_packet
from .radar import run_scan
from .ranking import rank_job
from .resume import decide_resume, prepare_resume, render_resume
from .storage import (
    database,
    entity_for_job,
    funnel_metrics,
    get_entity,
    get_job,
    list_jobs,
    merge_entities,
    outcome_metrics,
    posting_from_record,
    rebuild_dedup,
    source_health,
    split_entity_source,
    update_application,
)


def _json(value: Any) -> None:
    print(json.dumps(value, indent=2, ensure_ascii=False, default=str))


def scan_command(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    enabled = [source for source in config.sources if source.enabled]
    if not enabled:
        print("No enabled sources. Edit config.json and enable at least one ATS board.")
        return 0

    result = run_scan(config, enabled)
    _json(result)
    return 1 if result["errors"] and not result["events"] else 0


def _ranked_records(
    config, include_closed: bool, include_duplicates: bool, limit: int
) -> list[dict]:
    vault = load_vault(config.career_vault)
    with database(config.database) as connection:
        records = list_jobs(
            connection,
            include_closed=include_closed,
            include_duplicates=include_duplicates,
            limit=limit,
        )
        entity_ids = {
            record["job_key"]: entity_for_job(connection, record["job_key"])
            for record in records
        }
    ranked = []
    for record in records:
        posting = posting_from_record(record)
        match = rank_job(
            posting,
            config.preferences,
            vault,
            parse_datetime(record["first_seen_at"]) or datetime.now(timezone.utc),
        )
        ranked.append(
            {
                "job_key": record["job_key"],
                "entity_id": entity_ids[record["job_key"]],
                "score": match.score,
                "bucket": match.bucket,
                "eligible": match.eligible,
                "company": record["company"],
                "title": record["title"],
                "location": record["location"],
                "status": record["status"],
                "source_published_at": record["source_published_at"],
                "first_seen_at": record["first_seen_at"],
                "url": record["url"],
                "reasons": match.reasons,
            }
        )
    ranked.sort(key=lambda item: (-item["score"], item["first_seen_at"]))
    return ranked


def list_command(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    ranked = _ranked_records(
        config, args.include_closed, args.include_duplicates, args.limit
    )
    minimum = args.min_score if args.min_score is not None else config.preferences.minimum_score
    ranked = [item for item in ranked if item["score"] >= minimum]
    if args.json:
        _json(ranked)
        return 0
    if not ranked:
        print(f"No jobs at or above score {minimum}.")
        return 0
    print(f"{'SCORE':>5}  {'COMPANY':24}  {'TITLE':42}  LOCATION")
    for item in ranked:
        print(
            f"{item['score']:>5}  {item['company'][:24]:24}  "
            f"{item['title'][:42]:42}  {item['location']}"
        )
        print(f"       {item['job_key']}")
    return 0


def prepare_command(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    vault = load_vault(config.career_vault)
    with database(config.database) as connection:
        record = get_job(connection, args.job_key)
    if record is None:
        print(f"Unknown job key: {args.job_key}", file=sys.stderr)
        return 2
    posting = posting_from_record(record)
    match = rank_job(
        posting,
        config.preferences,
        vault,
        parse_datetime(record["first_seen_at"]) or datetime.now(timezone.utc),
    )
    if not match.eligible and not args.force:
        print(
            f"Job scored {match.score}, below the configured threshold. Use --force to prepare anyway.",
            file=sys.stderr,
        )
        return 2
    content = build_packet(posting, match, vault, record["first_seen_at"])
    path = write_packet(config.output_directory, posting, content)
    _json({"packet": str(path), "job_key": posting.key, "score": match.score})
    return 0


def dedupe_command(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    with database(config.database) as connection:
        result = rebuild_dedup(connection)
    _json(result)
    return 0


def ingest_command(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    result = (
        ingest_file(config, Path(args.path), args.source)
        if args.path else ingest_text(config, args.text, source_name=args.source)
    )
    _json(result)
    return 0


def review_command(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    vault = load_vault(config.career_vault)
    with database(config.database) as connection:
        record = get_entity(connection, args.entity_id)
    if not record:
        print(f"Unknown entity: {args.entity_id}", file=sys.stderr)
        return 2
    posting = posting_from_record(record)
    match = rank_job(
        posting, config.preferences, vault,
        parse_datetime(record["first_seen_at"]) or utc_now(),
    )
    _json({
        "entity_id": args.entity_id,
        "job": posting.to_dict(),
        "match": match.to_dict(),
        "status": record["status"],
    })
    return 0


def source_health_command(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    with database(config.database) as connection:
        _json({"sources": source_health(connection), "funnel": funnel_metrics(connection)})
    return 0


def entity_merge_command(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    with database(config.database) as connection:
        merge_entities(
            connection, args.left_entity_id, args.right_entity_id,
            observed_at=utc_now(), note=args.note,
        )
    _json({"entity_id": args.left_entity_id, "merged": args.right_entity_id})
    return 0


def entity_split_command(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    with database(config.database) as connection:
        new_entity_id = split_entity_source(
            connection, args.entity_id, args.job_key,
            observed_at=utc_now(), note=args.note,
        )
    _json({"entity_id": args.entity_id, "split_job_key": args.job_key, "new_entity_id": new_entity_id})
    return 0


def application_update_command(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    receipt = None
    if args.receipt:
        receipt = json.loads(Path(args.receipt).read_text(encoding="utf-8"))
    with database(config.database) as connection:
        application_id = update_application(
            connection,
            entity_id=args.entity_id,
            state=args.state,
            application_id=args.application_id,
            resume_artifact_id=args.resume_artifact_id,
            apply_url=args.url,
            receipt=receipt,
            observed_at=utc_now(),
            confirmed_submitted=args.confirm_submitted,
        )
    _json({"application_id": application_id, "entity_id": args.entity_id, "state": args.state})
    return 0


def application_report_command(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    with database(config.database) as connection:
        _json(outcome_metrics(connection))
    return 0


def daemon_command(args: argparse.Namespace) -> int:
    from .daemon import run_daemon

    return run_daemon(load_config(args.config), once=args.once)


def ui_command(args: argparse.Namespace) -> int:
    from .runtime import open_ui

    return open_ui(args.config)


def resume_prepare_command(args: argparse.Namespace) -> int:
    _json(prepare_resume(load_config(args.config), args.entity_id, use_llm=not args.no_llm))
    return 0


def resume_render_command(args: argparse.Namespace) -> int:
    _json(
        render_resume(
            load_config(args.config),
            args.artifact_id,
            accept_rewrites=args.accept_rewrites,
        )
    )
    return 0


def resume_decide_command(args: argparse.Namespace) -> int:
    _json(
        decide_resume(
            load_config(args.config),
            args.artifact_id,
            accept_fact_ids=args.accept,
            reject_fact_ids=args.reject,
        )
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="freshapply", description="Freshness-first, local job discovery agent"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    scan = subparsers.add_parser("scan", help="Poll enabled ATS boards")
    scan.add_argument("--config", default="config.json")
    scan.set_defaults(handler=scan_command)

    listing = subparsers.add_parser("list", help="Rank jobs in the local database")
    listing.add_argument("--config", default="config.json")
    listing.add_argument("--min-score", type=int)
    listing.add_argument("--limit", type=int, default=5000)
    listing.add_argument("--include-closed", action="store_true")
    listing.add_argument("--include-duplicates", action="store_true")
    listing.add_argument("--json", action="store_true")
    listing.set_defaults(handler=list_command)

    prepare = subparsers.add_parser("prepare", help="Create a grounded review packet")
    prepare.add_argument("--config", default="config.json")
    prepare.add_argument("--job-key", required=True)
    prepare.add_argument("--force", action="store_true")
    prepare.set_defaults(handler=prepare_command)

    dedupe = subparsers.add_parser("dedupe", help="Rebuild cross-source duplicate clusters")
    dedupe.add_argument("--config", default="config.json")
    dedupe.set_defaults(handler=dedupe_command)

    ingest = subparsers.add_parser("ingest", help="Import a user-supplied job file or message")
    ingest.add_argument("--config", default="config.json")
    inbound = ingest.add_mutually_exclusive_group(required=True)
    inbound.add_argument("--path")
    inbound.add_argument("--text")
    ingest.add_argument("--source", default="manual")
    ingest.set_defaults(handler=ingest_command)

    review = subparsers.add_parser("review", help="Inspect one canonical entity")
    review.add_argument("entity_id")
    review.add_argument("--config", default="config.json")
    review.set_defaults(handler=review_command)

    source = subparsers.add_parser("source", help="Inspect source state")
    source_subparsers = source.add_subparsers(dest="source_command", required=True)
    health = source_subparsers.add_parser("health", help="Show latest adapter run health")
    health.add_argument("--config", default="config.json")
    health.set_defaults(handler=source_health_command)

    entity = subparsers.add_parser("entity", help="Apply manual canonical merge/split overrides")
    entity_subparsers = entity.add_subparsers(dest="entity_command", required=True)
    merge = entity_subparsers.add_parser("merge", help="Merge the right entity into the left entity")
    merge.add_argument("left_entity_id")
    merge.add_argument("right_entity_id")
    merge.add_argument("--config", default="config.json")
    merge.add_argument("--note")
    merge.set_defaults(handler=entity_merge_command)
    split = entity_subparsers.add_parser("split", help="Split one job source into a new entity")
    split.add_argument("entity_id")
    split.add_argument("job_key")
    split.add_argument("--config", default="config.json")
    split.add_argument("--note")
    split.set_defaults(handler=entity_split_command)

    application = subparsers.add_parser("application", help="Manage application outcomes")
    application_subparsers = application.add_subparsers(dest="application_command", required=True)
    update = application_subparsers.add_parser("update", help="Advance application state")
    update.add_argument("--config", default="config.json")
    update.add_argument("--entity-id", required=True)
    update.add_argument("--state", required=True)
    update.add_argument("--application-id")
    update.add_argument("--resume-artifact-id")
    update.add_argument("--url")
    update.add_argument("--receipt", help="Path to a JSON receipt; use only after user confirmation")
    update.add_argument("--confirm-submitted", action="store_true", help="Explicitly confirm that Nam already submitted")
    update.set_defaults(handler=application_update_command)
    report = application_subparsers.add_parser("report", help="Report outcomes by source, role, and resume")
    report.add_argument("--config", default="config.json")
    report.set_defaults(handler=application_report_command)

    resume = subparsers.add_parser("resume", help="Prepare and render evidence-backed resumes")
    resume_subparsers = resume.add_subparsers(dest="resume_command", required=True)
    resume_prepare = resume_subparsers.add_parser("prepare", help="Create a per-change review artifact")
    resume_prepare.add_argument("entity_id")
    resume_prepare.add_argument("--config", default="config.json")
    resume_prepare.add_argument("--no-llm", action="store_true")
    resume_prepare.set_defaults(handler=resume_prepare_command)
    resume_decide = resume_subparsers.add_parser("decide", help="Accept or reject validated rewrites by fact ID")
    resume_decide.add_argument("artifact_id")
    resume_decide.add_argument("--config", default="config.json")
    resume_decide.add_argument("--accept", action="append", default=[])
    resume_decide.add_argument("--reject", action="append", default=[])
    resume_decide.set_defaults(handler=resume_decide_command)
    resume_render = resume_subparsers.add_parser("render", help="Render a reviewed one-page PDF")
    resume_render.add_argument("artifact_id")
    resume_render.add_argument("--config", default="config.json")
    resume_render.add_argument("--accept-rewrites", action="store_true")
    resume_render.set_defaults(handler=resume_render_command)

    daemon = subparsers.add_parser("daemon", help="Run scheduler, Telegram bot, and local API")
    daemon.add_argument("--config", default="config.json")
    daemon.add_argument("--once", action="store_true", help="Run due work once and exit")
    daemon.set_defaults(handler=daemon_command)
    ui = subparsers.add_parser("ui", help="Start FreshApply and open its local command centre")
    ui.add_argument("--config", default="config.json")
    ui.set_defaults(handler=ui_command)
    return parser


def main(argv: list[str] | None = None) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
        sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        code = args.handler(args)
    except (FileNotFoundError, json.JSONDecodeError, ValueError) as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        code = 2
    raise SystemExit(code)
