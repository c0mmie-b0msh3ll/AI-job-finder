from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from typing import Any

from .config import AppConfig, load_vault
from .events import list_tasks
from .fit import explain_fit_batch
from .income import income_payload
from .models import parse_datetime, plain_text, utc_now
from .normalization import hydrate_posting
from .ranking import rank_job
from .resume import (
    choose_profile,
    evidence_matrix,
    extract_job_sections,
    extract_job_requirements,
    select_profile_facts,
)
from .storage import database, entity_for_job, get_entity, list_jobs, posting_from_record


RANKER_VERSION = "magic-ui-1"


def _hash(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return sha256(payload.encode("utf-8")).hexdigest()


def refresh_job_matches(config: AppConfig, *, force: bool = False) -> int:
    vault = load_vault(config.career_vault)
    vault_hash = _hash({"skills": vault.get("skills"), "facts": vault.get("facts")})
    preferences_hash = _hash(asdict(config.preferences))
    with database(config.database) as connection:
        count_entities = connection.execute(
            "SELECT COUNT(*) FROM jobs WHERE status = 'active' AND job_key NOT IN "
            "(SELECT job_key FROM job_duplicates)"
        ).fetchone()[0]
        count_current = connection.execute(
            """
            SELECT COUNT(*) FROM job_matches m
            JOIN job_entities e ON e.entity_id=m.entity_id
            JOIN jobs j ON j.job_key=e.canonical_job_key
            WHERE e.status='active' AND j.status='active'
              AND j.job_key NOT IN (SELECT job_key FROM job_duplicates)
              AND m.ranker_version=? AND m.vault_hash=? AND m.preferences_hash=?
              AND m.job_content_hash=j.content_hash
            """,
            (RANKER_VERSION, vault_hash, preferences_hash),
        ).fetchone()[0]
        if not force and count_current >= count_entities:
            return 0
        records = list_jobs(connection, include_closed=False, include_duplicates=False, limit=10000)
        entity_ids = {record["job_key"]: entity_for_job(connection, record["job_key"]) for record in records}

    rows = []
    now = utc_now()
    for record in records:
        entity_id = entity_ids.get(record["job_key"])
        if not entity_id:
            continue
        posting = hydrate_posting(posting_from_record(record))
        match = rank_job(
            posting, config.preferences, vault,
            parse_datetime(record["first_seen_at"]) or datetime.now(timezone.utc), now,
        )
        rows.append((
            entity_id, record["content_hash"], vault_hash, preferences_hash, RANKER_VERSION,
            match.score, match.bucket, int(match.eligible), posting.city_id, match.role_family,
            match.seniority, json.dumps(match.components, ensure_ascii=False),
            json.dumps(match.reasons, ensure_ascii=False),
            json.dumps(match.matched_skills, ensure_ascii=False),
            json.dumps(match.blockers, ensure_ascii=False), now.isoformat(),
        ))
    with database(config.database) as connection:
        connection.executemany(
            """
            INSERT INTO job_matches(
                entity_id, job_content_hash, vault_hash, preferences_hash, ranker_version,
                score, bucket, eligible, city_id, role_family, seniority, components_json,
                reasons_json, skills_json, blockers_json, computed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(entity_id) DO UPDATE SET
                job_content_hash=excluded.job_content_hash, vault_hash=excluded.vault_hash,
                preferences_hash=excluded.preferences_hash, ranker_version=excluded.ranker_version,
                score=excluded.score, bucket=excluded.bucket, eligible=excluded.eligible,
                city_id=excluded.city_id, role_family=excluded.role_family,
                seniority=excluded.seniority, components_json=excluded.components_json,
                reasons_json=excluded.reasons_json, skills_json=excluded.skills_json,
                blockers_json=excluded.blockers_json, computed_at=excluded.computed_at
            """,
            rows,
        )
        connection.execute(
            "DELETE FROM job_matches WHERE entity_id NOT IN "
            "(SELECT entity_id FROM job_entities WHERE status = 'active')"
        )
        connection.execute("PRAGMA optimize")
    return len(rows)


def _freshness(value: str | None) -> str:
    parsed = parse_datetime(value)
    if not parsed:
        return "chưa rõ"
    hours = max(0, int((utc_now() - parsed).total_seconds() / 3600))
    if hours < 1:
        return "vừa xong"
    if hours < 24:
        return f"{hours} giờ trước"
    days = hours // 24
    return "hôm qua" if days == 1 else f"{days} ngày trước"


def bootstrap_payload(
    config: AppConfig,
    *,
    user_id: str = "local-nam",
    vault_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    refresh_job_matches(config)
    vault = vault_override or load_vault(config.career_vault)
    with database(config.database) as connection:
        rows = connection.execute(
            """
            SELECT e.entity_id, j.*, m.score, m.bucket, m.eligible, m.city_id AS match_city_id,
                   m.role_family AS match_role_family, m.components_json, m.reasons_json,
                   m.skills_json, m.blockers_json
            FROM job_matches m
            JOIN job_entities e ON e.entity_id = m.entity_id
            JOIN jobs j ON j.job_key = e.canonical_job_key
            WHERE e.status = 'active' AND j.status = 'active'
            ORDER BY CASE m.bucket WHEN 'A' THEN 0 WHEN 'B' THEN 1 ELSE 2 END,
                     m.score DESC, j.first_seen_at DESC
            LIMIT 80
            """
        ).fetchall()
        count_rows = connection.execute(
            "SELECT bucket, COUNT(*) AS count FROM job_matches GROUP BY bucket"
        ).fetchall()
        total = connection.execute("SELECT COUNT(*) FROM job_entities WHERE status = 'active'").fetchone()[0]
        applications = connection.execute(
            """
            SELECT a.*, j.company, j.title FROM applications a
            JOIN job_entities e ON e.entity_id = a.entity_id
            JOIN jobs j ON j.job_key = e.canonical_job_key
            ORDER BY a.updated_at DESC
            """
        ).fetchall()
        source_rows = connection.execute(
            """
            SELECT r.* FROM source_runs r JOIN (
                SELECT source, board, MAX(started_at) AS latest FROM source_runs GROUP BY source, board
            ) x ON x.source=r.source AND x.board=r.board AND x.latest=r.started_at
            """
        ).fetchall()
        source_map = {(row["source"], row["board"]): row for row in source_rows}
        extension_ready = bool(connection.execute(
            "SELECT 1 FROM extension_pairings WHERE revoked_at IS NULL LIMIT 1"
        ).fetchone())
        action_rows = connection.execute("SELECT * FROM entity_action_state").fetchall()

    jobs = []
    for row in rows:
        posting = posting_from_record(dict(row) | {"metadata": json.loads(row["metadata_json"])})
        sections = extract_job_sections(posting)
        jobs.append({
            "entity_id": row["entity_id"], "company": row["company"], "title": row["title"],
            "location": row["location"], "city_id": row["match_city_id"],
            "role_family": row["match_role_family"], "source": row["source"],
            "score": int(row["score"]), "bucket": row["bucket"], "eligible": bool(row["eligible"]),
            "freshness": _freshness(row["source_published_at"] or row["first_seen_at"]),
            "first_seen_at": row["first_seen_at"], "url": row["apply_url"] or row["url"],
            "work_mode": row["work_mode"], "employment_type": row["employment_type"],
            "apply_channel": row["apply_channel"], "experience_min": row["experience_min"],
            "experience_max": row["experience_max"], "deadline": row["deadline_at"],
            "reasons": json.loads(row["reasons_json"]), "blockers": json.loads(row["blockers_json"]),
            "matched_skills": json.loads(row["skills_json"]), "components": json.loads(row["components_json"]),
            "description_excerpt": sections["summary"] or plain_text(row["description"])[:520],
            "description_length": sections["description_length"], "jd_sections": sections,
            "status": row["status"],
        })
    counts = {row["bucket"].lower(): int(row["count"]) for row in count_rows}
    sources = []
    for source in config.sources:
        latest = source_map.get((source.kind.lower(), source.board))
        if latest:
            status = "complete" if latest["status"] == "success" else latest["status"]
            fetched, canonical = int(latest["fetched_count"]), int(latest["canonical_count"])
            last_run = latest["finished_at"] or latest["started_at"]
            warning = latest["error"]
        else:
            status, fetched, canonical, last_run, warning = "unscanned", 0, 0, None, None
        mode = source.policy.automation_mode
        tier = "inbox" if "inbox" in mode else "specialist" if "low_rate" in mode or source.kind in {"itviec", "topdev", "feed"} else "official"
        sources.append({
            "id": f"{source.kind}:{source.board}", "name": source.company or source.board,
            "tier": tier, "status": status, "fetched": fetched, "canonical": canonical,
            "complete": bool(latest and latest["complete"]), "last_run": last_run,
            "warning": warning, "enabled": source.enabled,
        })
    action_map = {row["entity_id"]: dict(row) for row in action_rows}
    def actionable(job: dict) -> bool:
        state = action_map.get(job["entity_id"])
        if not state:
            return True
        if state["action"] == "dismiss":
            return False
        return not (state["action"] == "snooze" and state["snoozed_until"] and state["snoozed_until"] > utc_now().isoformat())
    shortlisted = [job for job in jobs if job["eligible"] and job["bucket"] in {"A", "B"} and actionable(job)]
    hero = shortlisted[0] if shortlisted else jobs[0] if jobs else None
    try:
        cached_explanations = explain_fit_batch(
            config, [job["entity_id"] for job in shortlisted[:12]], user_id=user_id,
            vault_override=vault, generate_missing=False,
        )
    except (OSError, ValueError):
        cached_explanations = {}
    for job in jobs:
        if job["entity_id"] in cached_explanations:
            job["fit_explanation"] = cached_explanations[job["entity_id"]]
    next_action = {
        "kind": "review" if hero else "scan",
        "label": "Duyệt hồ sơ" if hero and hero["bucket"] == "A" else "Xem job" if hero else "Quét ngay",
        "reason": (
            f"{hero['company']} đạt {hero['score']} điểm và không có blocker."
            if hero and not hero["blockers"] else
            f"{hero['company']} cần Nam review: {hero['blockers'][0]}" if hero else
            "Radar cần một lần scan để tìm tín hiệu mới."
        ),
        "eta": "~3 phút" if hero else "tự động",
        "entity_id": hero["entity_id"] if hero else None,
    }
    identity = vault.get("identity") or {}
    first_name = str(identity.get("given_name") or identity.get("name") or "Nam").split()[-1]
    tasks = list_tasks(config, limit=15)
    return {
        "user": {"first_name": first_name}, "backend_connected": True,
        "legacy_count": int(total),
        "counts": {"total": int(total), "a": counts.get("a", 0), "b": counts.get("b", 0), "applications": len(applications)},
        "next_action": next_action, "jobs": jobs, "sources": sources,
        "income": income_payload(config, user_id=user_id),
        "tasks": [{
            "task_id": task["task_id"], "kind": task["kind"], "status": task["status"],
            "phase": task["phase"], "progress": task["progress"] or {"mode": "none"},
            "updated_at": task["updated_at"],
        } for task in tasks],
        "applications": [dict(row) for row in applications],
        "vault_facts": [
            {"id": fact.get("id"), "text": fact.get("text"), "tags": fact.get("tags", [])}
            for fact in vault.get("facts", []) if fact.get("id") and fact.get("text")
        ],
        "integrations": {
            "llm": bool(os.environ.get("FRESHAPPLY_LLM_BASE_URL") and os.environ.get("FRESHAPPLY_LLM_MODEL")),
            "telegram": bool(config.telegram.enabled and os.environ.get("FRESHAPPLY_TELEGRAM_BOT_TOKEN")),
            "extension": extension_ready,
        },
    }


def prewarm_entity(
    config: AppConfig, entity_id: str, *, vault_override: dict[str, Any] | None = None
) -> dict[str, Any]:
    vault = vault_override or load_vault(config.career_vault)
    with database(config.database) as connection:
        record = get_entity(connection, entity_id)
    if not record:
        raise ValueError(f"Unknown entity: {entity_id}")
    job = posting_from_record(record)
    profile = choose_profile(job)
    matrix = evidence_matrix(job, vault)
    requirements = extract_job_requirements(job)
    selected = select_profile_facts(job, vault, profile)
    input_hash = _hash({"content": record["content_hash"], "vault": vault.get("facts"), "profile": profile})
    now = utc_now().isoformat()
    with database(config.database) as connection:
        connection.execute(
            """
            INSERT INTO job_prewarm(entity_id, input_hash, profile, requirements_json, matrix_json,
                evidence_json, status, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, 'ready', ?, ?)
            ON CONFLICT(entity_id) DO UPDATE SET input_hash=excluded.input_hash,
                profile=excluded.profile, requirements_json=excluded.requirements_json,
                matrix_json=excluded.matrix_json, evidence_json=excluded.evidence_json,
                status='ready', updated_at=excluded.updated_at
            """,
            (entity_id, input_hash, profile, json.dumps(requirements, ensure_ascii=False),
             json.dumps(matrix, ensure_ascii=False), json.dumps(selected, ensure_ascii=False), now, now),
        )
    return {"entity_id": entity_id, "profile": profile, "requirements": requirements, "matrix": matrix, "selected": selected}
