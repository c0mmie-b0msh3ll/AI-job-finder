from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
from difflib import SequenceMatcher
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from typing import Iterator
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .models import JobPosting, isoformat, parse_datetime, plain_text
from .normalization import hydrate_posting, match_text


SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    job_key TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    board TEXT NOT NULL,
    external_id TEXT NOT NULL,
    company TEXT NOT NULL,
    title TEXT NOT NULL,
    location TEXT NOT NULL,
    description TEXT NOT NULL,
    url TEXT NOT NULL,
    apply_url TEXT,
    source_published_at TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    last_changed_at TEXT NOT NULL,
    closed_at TEXT,
    status TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    salary_min REAL,
    salary_max REAL,
    salary_currency TEXT,
    metadata_json TEXT NOT NULL,
    last_scan_id TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_jobs_active_score_input
ON jobs(status, first_seen_at DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_source_board
ON jobs(source, board, status);
CREATE TABLE IF NOT EXISTS job_duplicates (
    job_key TEXT PRIMARY KEY,
    canonical_job_key TEXT NOT NULL,
    match_method TEXT NOT NULL,
    confidence REAL NOT NULL,
    FOREIGN KEY(job_key) REFERENCES jobs(job_key),
    FOREIGN KEY(canonical_job_key) REFERENCES jobs(job_key)
);
CREATE INDEX IF NOT EXISTS idx_job_duplicates_canonical
ON job_duplicates(canonical_job_key);
"""


V2_TABLES = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    applied_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS source_runs (
    run_id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    board TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    complete INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    fetched_count INTEGER NOT NULL DEFAULT 0,
    canonical_count INTEGER NOT NULL DEFAULT 0,
    warnings_json TEXT NOT NULL DEFAULT '[]',
    stats_json TEXT NOT NULL DEFAULT '{}',
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_source_runs_health
ON source_runs(source, board, started_at DESC);
CREATE TABLE IF NOT EXISTS job_versions (
    version_id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_key TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    UNIQUE(job_key, content_hash),
    FOREIGN KEY(job_key) REFERENCES jobs(job_key)
);
CREATE TABLE IF NOT EXISTS job_entities (
    entity_id TEXT PRIMARY KEY,
    canonical_job_key TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    suspected_duplicate_of TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(canonical_job_key) REFERENCES jobs(job_key)
);
CREATE TABLE IF NOT EXISTS job_entity_sources (
    entity_id TEXT NOT NULL,
    job_key TEXT NOT NULL UNIQUE,
    is_canonical INTEGER NOT NULL DEFAULT 0,
    attached_at TEXT NOT NULL,
    PRIMARY KEY(entity_id, job_key),
    FOREIGN KEY(entity_id) REFERENCES job_entities(entity_id),
    FOREIGN KEY(job_key) REFERENCES jobs(job_key)
);
CREATE TABLE IF NOT EXISTS entity_overrides (
    override_id INTEGER PRIMARY KEY AUTOINCREMENT,
    action TEXT NOT NULL CHECK(action IN ('merge', 'split')),
    left_entity_id TEXT NOT NULL,
    right_entity_id TEXT,
    created_at TEXT NOT NULL,
    note TEXT
);
CREATE TABLE IF NOT EXISTS resume_artifacts (
    artifact_id TEXT PRIMARY KEY,
    entity_id TEXT NOT NULL,
    profile TEXT NOT NULL,
    status TEXT NOT NULL,
    pdf_path TEXT,
    html_path TEXT,
    manifest_path TEXT,
    content_hash TEXT,
    evidence_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(entity_id) REFERENCES job_entities(entity_id)
);
CREATE TABLE IF NOT EXISTS applications (
    application_id TEXT PRIMARY KEY,
    entity_id TEXT NOT NULL,
    resume_artifact_id TEXT,
    state TEXT NOT NULL,
    apply_url TEXT,
    submitted_at TEXT,
    receipt_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(entity_id) REFERENCES job_entities(entity_id),
    FOREIGN KEY(resume_artifact_id) REFERENCES resume_artifacts(artifact_id)
);
CREATE TABLE IF NOT EXISTS application_answers (
    answer_id INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id TEXT NOT NULL,
    field_key TEXT NOT NULL,
    value_json TEXT NOT NULL,
    approved INTEGER NOT NULL DEFAULT 0,
    sensitive INTEGER NOT NULL DEFAULT 0,
    evidence_id TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(application_id, field_key),
    FOREIGN KEY(application_id) REFERENCES applications(application_id)
);
CREATE TABLE IF NOT EXISTS notifications (
    notification_id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_id TEXT NOT NULL,
    version_hash TEXT NOT NULL,
    channel TEXT NOT NULL,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    sent_at TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE(entity_id, version_hash, channel, kind),
    FOREIGN KEY(entity_id) REFERENCES job_entities(entity_id)
);
CREATE TABLE IF NOT EXISTS dispositions (
    disposition_id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_id TEXT NOT NULL,
    value TEXT NOT NULL,
    reason TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY(entity_id) REFERENCES job_entities(entity_id)
);
CREATE TABLE IF NOT EXISTS outcome_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id TEXT NOT NULL,
    state TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY(application_id) REFERENCES applications(application_id)
);
"""


UI_TABLES = """
CREATE TABLE IF NOT EXISTS job_matches (
    entity_id TEXT PRIMARY KEY,
    job_content_hash TEXT NOT NULL,
    vault_hash TEXT NOT NULL,
    preferences_hash TEXT NOT NULL,
    ranker_version TEXT NOT NULL,
    score INTEGER NOT NULL,
    bucket TEXT NOT NULL,
    eligible INTEGER NOT NULL,
    city_id TEXT,
    role_family TEXT,
    seniority TEXT,
    components_json TEXT NOT NULL DEFAULT '{}',
    reasons_json TEXT NOT NULL DEFAULT '[]',
    skills_json TEXT NOT NULL DEFAULT '[]',
    blockers_json TEXT NOT NULL DEFAULT '[]',
    computed_at TEXT NOT NULL,
    FOREIGN KEY(entity_id) REFERENCES job_entities(entity_id)
);
CREATE INDEX IF NOT EXISTS idx_job_matches_shortlist
ON job_matches(eligible, bucket, score DESC);
CREATE INDEX IF NOT EXISTS idx_job_matches_facets
ON job_matches(role_family, city_id, bucket, score DESC);
CREATE TABLE IF NOT EXISTS entity_action_state (
    entity_id TEXT PRIMARY KEY,
    action TEXT NOT NULL,
    reason TEXT,
    note TEXT,
    snoozed_until TEXT,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(entity_id) REFERENCES job_entities(entity_id)
);
CREATE TABLE IF NOT EXISTS job_prewarm (
    entity_id TEXT PRIMARY KEY,
    input_hash TEXT NOT NULL,
    profile TEXT NOT NULL,
    requirements_json TEXT NOT NULL,
    matrix_json TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(entity_id) REFERENCES job_entities(entity_id)
);
CREATE TABLE IF NOT EXISTS background_tasks (
    task_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    entity_id TEXT,
    parent_task_id TEXT,
    status TEXT NOT NULL,
    phase TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 0,
    progress_json TEXT NOT NULL DEFAULT '{}',
    snapshot_json TEXT NOT NULL DEFAULT '{}',
    result_json TEXT,
    warnings_json TEXT NOT NULL DEFAULT '[]',
    error_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(entity_id) REFERENCES job_entities(entity_id)
);
CREATE INDEX IF NOT EXISTS idx_background_tasks_active
ON background_tasks(status, kind, updated_at DESC);
CREATE TABLE IF NOT EXISTS task_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    UNIQUE(task_id, sequence),
    FOREIGN KEY(task_id) REFERENCES background_tasks(task_id)
);
CREATE INDEX IF NOT EXISTS idx_task_events_task_sequence
ON task_events(task_id, sequence);
CREATE INDEX IF NOT EXISTS idx_task_events_time
ON task_events(occurred_at);
CREATE TABLE IF NOT EXISTS inbox_items (
    inbox_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    source TEXT NOT NULL,
    raw_text TEXT,
    local_path TEXT,
    status TEXT NOT NULL,
    entity_id TEXT,
    task_id TEXT,
    extraction_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(entity_id) REFERENCES job_entities(entity_id)
);
CREATE TABLE IF NOT EXISTS extension_pairings (
    pairing_id TEXT PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,
    extension_origin TEXT NOT NULL,
    scopes_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_used_at TEXT,
    revoked_at TEXT
);
CREATE TABLE IF NOT EXISTS apply_contexts (
    context_id TEXT PRIMARY KEY,
    entity_id TEXT NOT NULL,
    resume_artifact_id TEXT,
    normalized_url TEXT NOT NULL,
    pairing_id TEXT,
    expires_at TEXT NOT NULL,
    consumed_at TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY(entity_id) REFERENCES job_entities(entity_id),
    FOREIGN KEY(resume_artifact_id) REFERENCES resume_artifacts(artifact_id),
    FOREIGN KEY(pairing_id) REFERENCES extension_pairings(pairing_id)
);
CREATE INDEX IF NOT EXISTS idx_apply_contexts_url_expiry
ON apply_contexts(normalized_url, expires_at DESC);
CREATE TABLE IF NOT EXISTS app_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


ONBOARDING_TABLES = """
CREATE TABLE IF NOT EXISTS member_profiles (
    user_id TEXT PRIMARY KEY,
    display_name TEXT,
    onboarding_status TEXT NOT NULL DEFAULT 'not_started',
    locale TEXT NOT NULL DEFAULT 'vi',
    profile_version INTEGER NOT NULL DEFAULT 0,
    target_json TEXT NOT NULL DEFAULT '{}',
    vault_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS onboarding_sessions (
    session_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    input_kind TEXT NOT NULL CHECK(input_kind IN ('prompt','cv')),
    status TEXT NOT NULL,
    source_name TEXT,
    source_path TEXT,
    input_text TEXT NOT NULL DEFAULT '',
    extracted_json TEXT NOT NULL DEFAULT '{}',
    missing_json TEXT NOT NULL DEFAULT '[]',
    questions_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(user_id) REFERENCES member_profiles(user_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_onboarding_sessions_user_updated
ON onboarding_sessions(user_id, updated_at DESC);
CREATE TABLE IF NOT EXISTS onboarding_messages (
    message_id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('user','assistant','system')),
    content TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY(session_id) REFERENCES onboarding_sessions(session_id) ON DELETE CASCADE,
    FOREIGN KEY(user_id) REFERENCES member_profiles(user_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_onboarding_messages_session
ON onboarding_messages(session_id, message_id);
CREATE TABLE IF NOT EXISTS career_facts (
    fact_id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    evidence_id TEXT NOT NULL,
    section TEXT NOT NULL,
    heading TEXT,
    fact_text TEXT NOT NULL,
    tags_json TEXT NOT NULL DEFAULT '[]',
    provenance_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(user_id, evidence_id),
    FOREIGN KEY(user_id) REFERENCES member_profiles(user_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_career_facts_user_section
ON career_facts(user_id, section);
CREATE TABLE IF NOT EXISTS profile_uploads (
    upload_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    session_id TEXT,
    original_name TEXT NOT NULL,
    content_type TEXT NOT NULL,
    byte_size INTEGER NOT NULL,
    storage_path TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY(user_id) REFERENCES member_profiles(user_id) ON DELETE CASCADE,
    FOREIGN KEY(session_id) REFERENCES onboarding_sessions(session_id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS idx_profile_uploads_user_created
ON profile_uploads(user_id, created_at DESC);
CREATE TABLE IF NOT EXISTS user_job_matches (
    user_id TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    profile_version INTEGER NOT NULL,
    score INTEGER NOT NULL,
    bucket TEXT NOT NULL,
    reasons_json TEXT NOT NULL DEFAULT '[]',
    computed_at TEXT NOT NULL,
    PRIMARY KEY(user_id, entity_id),
    FOREIGN KEY(user_id) REFERENCES member_profiles(user_id) ON DELETE CASCADE,
    FOREIGN KEY(entity_id) REFERENCES job_entities(entity_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_user_job_matches_shortlist
ON user_job_matches(user_id, bucket, score DESC);
"""


FIT_EXPLANATION_TABLES = """
CREATE TABLE IF NOT EXISTS fit_explanations (
    user_id TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    input_hash TEXT NOT NULL,
    job_content_hash TEXT NOT NULL,
    vault_hash TEXT NOT NULL,
    model TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL,
    explanation_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(user_id, entity_id),
    FOREIGN KEY(entity_id) REFERENCES job_entities(entity_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_fit_explanations_cache
ON fit_explanations(user_id, input_hash);
"""


INCOME_TABLES = """
CREATE TABLE IF NOT EXISTS income_opportunities (
    opportunity_id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    external_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    opportunity_type TEXT NOT NULL,
    title TEXT NOT NULL,
    location TEXT NOT NULL DEFAULT 'Remote',
    description TEXT NOT NULL,
    url TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    compensation_text TEXT,
    payout_days_min INTEGER,
    payout_days_max INTEGER,
    payment_methods_json TEXT NOT NULL DEFAULT '[]',
    kyc_required INTEGER NOT NULL DEFAULT 0,
    qualification_required INTEGER NOT NULL DEFAULT 0,
    region_eligible TEXT NOT NULL DEFAULT 'needs_verification',
    trust_level TEXT NOT NULL DEFAULT 'unknown',
    risk_flags_json TEXT NOT NULL DEFAULT '[]',
    matched_skills_json TEXT NOT NULL DEFAULT '[]',
    reasons_json TEXT NOT NULL DEFAULT '[]',
    score INTEGER NOT NULL DEFAULT 0,
    bucket TEXT NOT NULL DEFAULT 'C',
    content_hash TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    last_changed_at TEXT NOT NULL,
    UNIQUE(source, external_id)
);
CREATE INDEX IF NOT EXISTS idx_income_opportunities_shortlist
ON income_opportunities(status, bucket, score DESC);
CREATE INDEX IF NOT EXISTS idx_income_opportunities_payout
ON income_opportunities(status, payout_days_max, score DESC);
CREATE TABLE IF NOT EXISTS income_source_runs (
    run_id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    fetched_count INTEGER NOT NULL DEFAULT 0,
    warnings_json TEXT NOT NULL DEFAULT '[]',
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_income_source_runs_latest
ON income_source_runs(source, started_at DESC);
CREATE TABLE IF NOT EXISTS income_opportunity_actions (
    user_id TEXT NOT NULL,
    opportunity_id TEXT NOT NULL,
    state TEXT NOT NULL,
    note TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(user_id, opportunity_id),
    FOREIGN KEY(opportunity_id) REFERENCES income_opportunities(opportunity_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_income_actions_user_state
ON income_opportunity_actions(user_id, state, updated_at DESC);
"""


JOB_V2_COLUMNS = {
    "deadline_at": "TEXT",
    "city_id": "TEXT",
    "role_family": "TEXT",
    "seniority": "TEXT",
    "experience_min": "REAL",
    "experience_max": "REAL",
    "work_mode": "TEXT",
    "employment_type": "TEXT",
    "apply_channel": "TEXT NOT NULL DEFAULT 'web'",
    "requisition_id": "TEXT",
    "published_at_confidence": "TEXT NOT NULL DEFAULT 'unknown'",
    "raw_published_at": "TEXT",
    "raw_updated_at": "TEXT",
    "missing_complete_scans": "INTEGER NOT NULL DEFAULT 0",
    "needs_verification_at": "TEXT",
}


TRACKING_PARAMETERS = {
    "fbclid", "gclid", "li_fat_id", "ref", "refid", "source", "trk",
    "trackingid", "utm_campaign", "utm_content", "utm_medium", "utm_source", "utm_term",
}


def canonicalize_url(value: str | None) -> str:
    if not value:
        return ""
    try:
        parts = urlsplit(value.strip())
    except ValueError:
        return value.strip().casefold()
    host = (parts.hostname or "").casefold()
    if parts.port and parts.port not in (80, 443):
        host = f"{host}:{parts.port}"
    path = re.sub(r"/+", "/", parts.path).rstrip("/")
    if path.casefold().endswith("/apply"):
        path = path[:-6].rstrip("/")
    query = urlencode(
        sorted(
            (key, item)
            for key, item in parse_qsl(parts.query, keep_blank_values=True)
            if key.casefold() not in TRACKING_PARAMETERS and not key.casefold().startswith("utm_")
        )
    )
    return urlunsplit((parts.scheme.casefold() or "https", host, path, query, ""))


def _normalized(value: str) -> str:
    value = match_text(plain_text(value))
    value = re.sub(r"\b(company|co|corporation|corp|inc|limited|ltd|llc|jsc|vietnam|viet nam)\b", " ", value)
    return re.sub(r"[^a-z0-9]+", " ", value).strip()


def _identity(record: sqlite3.Row) -> tuple[str, str, str, str, str]:
    company = _normalized(record["company"])
    title = _normalized(record["title"])
    location = _normalized(record["location"])
    description = _normalized(record["description"])
    url = canonicalize_url(record["apply_url"] or record["url"])
    signature = sha256("\n".join((company, title, location, description)).encode("utf-8")).hexdigest()
    soft_key = "\n".join((company, title, location))
    return url, signature, soft_key, description, record["source"]


def rebuild_dedup(connection: sqlite3.Connection) -> dict[str, int]:
    """Rebuild conservative cross-source duplicate clusters for active jobs."""
    rows = connection.execute(
        "SELECT * FROM jobs WHERE status = 'active' ORDER BY first_seen_at, job_key"
    ).fetchall()
    connection.execute("DELETE FROM job_duplicates")
    if not rows:
        return {"clusters": 0, "duplicates": 0, "canonical_url": 0, "exact_content": 0, "fuzzy_content": 0}

    by_key = {row["job_key"]: row for row in rows}
    identities = {row["job_key"]: _identity(row) for row in rows}
    entity_by_key = {
        row["job_key"]: row["entity_id"]
        for row in connection.execute("SELECT job_key, entity_id FROM job_entity_sources").fetchall()
    }
    split_entity_pairs = {
        frozenset((row["left_entity_id"], row["right_entity_id"]))
        for row in connection.execute(
            "SELECT left_entity_id, right_entity_id FROM entity_overrides "
            "WHERE action = 'split' AND right_entity_id IS NOT NULL"
        ).fetchall()
    }
    parent = {key: key for key in by_key}
    methods: dict[tuple[str, str], tuple[str, float]] = {}
    suspected_pairs: list[tuple[str, str, float]] = []

    def find(key: str) -> str:
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    def union(left: str, right: str, method: str, confidence: float) -> None:
        entity_pair = frozenset((entity_by_key.get(left), entity_by_key.get(right)))
        if entity_pair in split_entity_pairs:
            return
        left_root, right_root = find(left), find(right)
        if left_root != right_root:
            parent[right_root] = left_root
        methods[tuple(sorted((left, right)))] = (method, confidence)

    def merge_groups(
        index: int, method: str, confidence: float, *, cross_source_only: bool = True
    ) -> None:
        groups: dict[str, list[str]] = {}
        for key, identity in identities.items():
            token = identity[index]
            if token:
                groups.setdefault(token, []).append(key)
        for keys in groups.values():
            sources = {identities[key][4] for key in keys}
            if len(keys) > 1 and (not cross_source_only or len(sources) > 1):
                for key in keys[1:]:
                    union(keys[0], key, method, confidence)

    merge_groups(0, "canonical_url", 1.0, cross_source_only=False)
    merge_groups(1, "exact_content", 0.99)

    soft_groups: dict[str, list[str]] = {}
    for key, identity in identities.items():
        if all(identity[position] for position in (2, 3)):
            soft_groups.setdefault(identity[2], []).append(key)
    for keys in soft_groups.values():
        if len(keys) < 2:
            continue
        for index, left in enumerate(keys):
            for right in keys[index + 1:]:
                if identities[left][4] == identities[right][4]:
                    continue
                left_description, right_description = identities[left][3], identities[right][3]
                if min(len(left_description), len(right_description)) < 300:
                    continue
                ratio = SequenceMatcher(None, left_description, right_description, autojunk=False).ratio()
                if ratio >= 0.92:
                    suspected_pairs.append((left, right, round(ratio, 4)))

    clusters: dict[str, list[str]] = {}
    for key in by_key:
        clusters.setdefault(find(key), []).append(key)
    source_priority = {
        "greenhouse": 0, "lever": 0, "ashby": 0, "workday": 0,
        "career_page": 0, "university": 1, "itviec": 2, "topdev": 2,
        "manual_import": 3, "linkedin_import": 3, "facebook_import": 3,
    }
    method_counts = {"canonical_url": 0, "exact_content": 0, "fuzzy_content": 0}
    duplicate_rows = []
    duplicate_clusters = 0

    def url_id_quality(row: sqlite3.Row) -> int:
        path_token = urlsplit(row["apply_url"] or row["url"]).path.rstrip("/").rsplit("/", 1)[-1]
        numeric = re.search(r"(\d+)(?:\D*)$", path_token)
        valid_tokens = {path_token, numeric.group(1) if numeric else ""}
        return 0 if row["external_id"] in valid_tokens else 1

    def configured_priority(row: sqlite3.Row) -> int:
        try:
            metadata_priority = json.loads(row["metadata_json"]).get("canonical_priority")
            if metadata_priority is not None:
                return int(metadata_priority)
        except (TypeError, ValueError, json.JSONDecodeError):
            pass
        return source_priority.get(row["source"], 2)

    for keys in clusters.values():
        if len(keys) < 2:
            continue
        duplicate_clusters += 1
        canonical = min(
            keys,
            key=lambda key: (
                configured_priority(by_key[key]),
                url_id_quality(by_key[key]),
                by_key[key]["first_seen_at"],
                key,
            ),
        )
        for key in keys:
            if key == canonical:
                continue
            direct = methods.get(tuple(sorted((canonical, key))))
            if direct is None:
                same_url = identities[canonical][0] == identities[key][0]
                same_content = identities[canonical][1] == identities[key][1]
                direct = ("canonical_url", 1.0) if same_url else ("exact_content", 0.99) if same_content else ("fuzzy_content", 0.92)
            method, confidence = direct
            method_counts[method] += 1
            duplicate_rows.append((key, canonical, method, confidence))
    if duplicate_rows:
        connection.executemany(
            "INSERT INTO job_duplicates (job_key, canonical_job_key, match_method, confidence) VALUES (?, ?, ?, ?)",
            duplicate_rows,
        )
    now = isoformat(datetime.now().astimezone())
    for keys in clusters.values():
        if not keys:
            continue
        canonical = min(
            keys,
            key=lambda key: (
                configured_priority(by_key[key]),
                url_id_quality(by_key[key]), by_key[key]["first_seen_at"], key,
            ),
        )
        canonical_entity = _ensure_entity(connection, canonical, now)
        connection.execute(
            "UPDATE job_entities SET canonical_job_key = ?, updated_at = ? WHERE entity_id = ?",
            (canonical, now, canonical_entity),
        )
        for key in keys:
            if key != canonical:
                connection.execute(
                    "UPDATE job_entity_sources SET entity_id = ?, is_canonical = 0 WHERE job_key = ?",
                    (canonical_entity, key),
                )
        connection.execute(
            "UPDATE job_entity_sources SET is_canonical = 1 WHERE job_key = ?",
            (canonical,),
        )
    for left, right, _confidence in suspected_pairs:
        left_entity = _ensure_entity(connection, left, now)
        right_entity = _ensure_entity(connection, right, now)
        if left_entity != right_entity:
            connection.execute(
                "UPDATE job_entities SET suspected_duplicate_of = ?, updated_at = ? WHERE entity_id = ?",
                (left_entity, now, right_entity),
            )
    return {
        "clusters": duplicate_clusters,
        "duplicates": len(duplicate_rows),
        "suspected_duplicates": len(suspected_pairs),
        **method_counts,
    }


@contextmanager
def database(path: Path) -> Iterator[sqlite3.Connection]:
    path.parent.mkdir(parents=True, exist_ok=True)
    _backup_before_pending_migration(path)
    connection = sqlite3.connect(path, timeout=5)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA synchronous = NORMAL")
    connection.execute("PRAGMA busy_timeout = 5000")
    connection.executescript(SCHEMA)
    _apply_migrations(connection)
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _backup_before_pending_migration(path: Path) -> None:
    if not path.exists() or path.stat().st_size == 0:
        return
    probe = sqlite3.connect(path)
    try:
        migration_table = probe.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
        ).fetchone()
        if migration_table and probe.execute(
            "SELECT 1 FROM schema_migrations WHERE version = 7"
        ).fetchone():
            return
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        target = path.with_name(f"{path.name}.{timestamp}.bak")
        suffix = 1
        while target.exists():
            target = path.with_name(f"{path.name}.{timestamp}-{suffix}.bak")
            suffix += 1
        destination = sqlite3.connect(target)
        try:
            probe.backup(destination)
        finally:
            destination.close()
    finally:
        probe.close()


def _apply_migrations(connection: sqlite3.Connection) -> None:
    connection.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations "
        "(version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)"
    )
    applied = connection.execute(
        "SELECT 1 FROM schema_migrations WHERE version = 1"
    ).fetchone()
    if not applied:
        try:
            connection.execute("BEGIN IMMEDIATE")
            for statement in V2_TABLES.split(";"):
                if statement.strip():
                    connection.execute(statement)
            existing_columns = {
                row[1] for row in connection.execute("PRAGMA table_info(jobs)").fetchall()
            }
            for name, declaration in JOB_V2_COLUMNS.items():
                if name not in existing_columns:
                    connection.execute(f"ALTER TABLE jobs ADD COLUMN {name} {declaration}")
            connection.execute(
                "INSERT INTO schema_migrations(version, name, applied_at) VALUES (1, ?, ?)",
                ("freshapply_v2", isoformat(datetime.now().astimezone())),
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
    ui_applied = connection.execute(
        "SELECT 1 FROM schema_migrations WHERE version = 2"
    ).fetchone()
    if not ui_applied:
        try:
            connection.execute("BEGIN IMMEDIATE")
            for statement in UI_TABLES.split(";"):
                if statement.strip():
                    connection.execute(statement)
            connection.execute(
                "INSERT INTO schema_migrations(version, name, applied_at) VALUES (2, ?, ?)",
                ("magic_motion_ui", isoformat(datetime.now().astimezone())),
            )
            connection.commit()
            connection.execute("PRAGMA optimize")
        except Exception:
            connection.rollback()
            raise
    onboarding_applied = connection.execute(
        "SELECT 1 FROM schema_migrations WHERE version = 3"
    ).fetchone()
    if not onboarding_applied:
        try:
            connection.execute("BEGIN IMMEDIATE")
            for statement in ONBOARDING_TABLES.split(";"):
                if statement.strip():
                    connection.execute(statement)
            for table in ("background_tasks", "resume_artifacts", "applications"):
                columns = {row[1] for row in connection.execute(f"PRAGMA table_info({table})").fetchall()}
                if "user_id" not in columns:
                    connection.execute(f"ALTER TABLE {table} ADD COLUMN user_id TEXT")
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_background_tasks_user_active "
                "ON background_tasks(user_id, status, kind, updated_at DESC)"
            )
            connection.execute(
                "INSERT INTO schema_migrations(version, name, applied_at) VALUES (3, ?, ?)",
                ("multi_user_onboarding", isoformat(datetime.now().astimezone())),
            )
            connection.commit()
            connection.execute("PRAGMA optimize")
        except Exception:
            connection.rollback()
            raise
    ownership_applied = connection.execute(
        "SELECT 1 FROM schema_migrations WHERE version = 4"
    ).fetchone()
    if not ownership_applied:
        try:
            connection.execute("BEGIN IMMEDIATE")
            for table in ("outcome_events", "notifications", "dispositions"):
                columns = {row[1] for row in connection.execute(f"PRAGMA table_info({table})").fetchall()}
                if "user_id" not in columns:
                    connection.execute(f"ALTER TABLE {table} ADD COLUMN user_id TEXT")
            connection.execute("UPDATE resume_artifacts SET user_id='local-nam' WHERE user_id IS NULL")
            connection.execute("UPDATE applications SET user_id='local-nam' WHERE user_id IS NULL")
            connection.execute(
                "UPDATE outcome_events SET user_id=(SELECT user_id FROM applications "
                "WHERE applications.application_id=outcome_events.application_id) WHERE user_id IS NULL"
            )
            connection.execute("UPDATE notifications SET user_id='local-nam' WHERE user_id IS NULL")
            connection.execute("UPDATE dispositions SET user_id='local-nam' WHERE user_id IS NULL")
            connection.execute(
                "INSERT INTO schema_migrations(version, name, applied_at) VALUES (4, ?, ?)",
                ("artifact_user_ownership", isoformat(datetime.now().astimezone())),
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
    task_context_applied = connection.execute(
        "SELECT 1 FROM schema_migrations WHERE version = 5"
    ).fetchone()
    if not task_context_applied:
        try:
            connection.execute("BEGIN IMMEDIATE")
            columns = {row[1] for row in connection.execute("PRAGMA table_info(background_tasks)").fetchall()}
            if "context_id" not in columns:
                connection.execute("ALTER TABLE background_tasks ADD COLUMN context_id TEXT")
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_background_tasks_user_context "
                "ON background_tasks(user_id, kind, context_id, updated_at DESC)"
            )
            connection.execute(
                "INSERT INTO schema_migrations(version, name, applied_at) VALUES (5, ?, ?)",
                ("task_context_ownership", isoformat(datetime.now().astimezone())),
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
    fit_cache_applied = connection.execute(
        "SELECT 1 FROM schema_migrations WHERE version = 6"
    ).fetchone()
    if not fit_cache_applied:
        try:
            connection.execute("BEGIN IMMEDIATE")
            for statement in FIT_EXPLANATION_TABLES.split(";"):
                if statement.strip():
                    connection.execute(statement)
            connection.execute(
                "INSERT INTO schema_migrations(version, name, applied_at) VALUES (6, ?, ?)",
                ("grounded_fit_batch_cache", isoformat(datetime.now().astimezone())),
            )
            connection.commit()
            connection.execute("PRAGMA optimize")
        except Exception:
            connection.rollback()
            raise
    income_applied = connection.execute(
        "SELECT 1 FROM schema_migrations WHERE version = 7"
    ).fetchone()
    if not income_applied:
        try:
            connection.execute("BEGIN IMMEDIATE")
            for statement in INCOME_TABLES.split(";"):
                if statement.strip():
                    connection.execute(statement)
            connection.execute(
                "INSERT INTO schema_migrations(version, name, applied_at) VALUES (7, ?, ?)",
                ("income_opportunity_radar", isoformat(datetime.now().astimezone())),
            )
            connection.commit()
            connection.execute("PRAGMA optimize")
        except Exception:
            connection.rollback()
            raise
    now = isoformat(datetime.now().astimezone())
    missing = connection.execute(
        "SELECT j.job_key FROM jobs j LEFT JOIN job_entity_sources s ON s.job_key = j.job_key "
        "WHERE s.job_key IS NULL"
    ).fetchall()
    for row in missing:
        _ensure_entity(connection, row["job_key"], now)


def upsert_job(
    connection: sqlite3.Connection,
    job: JobPosting,
    scan_id: str,
    observed_at: datetime,
) -> str:
    job = hydrate_posting(job)
    now = isoformat(observed_at)
    existing = connection.execute(
        "SELECT status, content_hash FROM jobs WHERE job_key = ?", (job.key,)
    ).fetchone()
    if existing is None:
        event = "new"
        first_seen = now
        last_changed = now
    else:
        first_seen = None
        reopened = existing["status"] == "closed"
        changed = existing["content_hash"] != job.content_hash
        event = "reopened" if reopened else "changed" if changed else "unchanged"
        last_changed = now if changed or reopened else None

    values = (
        job.key,
        job.source,
        job.board,
        job.external_id,
        job.company,
        job.title,
        job.location,
        job.description,
        job.url,
        job.apply_url,
        isoformat(job.source_published_at),
        first_seen or now,
        now,
        last_changed or now,
        "active",
        job.content_hash,
        job.salary_min,
        job.salary_max,
        job.salary_currency,
        json.dumps(job.metadata, ensure_ascii=False),
        scan_id,
    )
    connection.execute(
        """
        INSERT INTO jobs (
            job_key, source, board, external_id, company, title, location,
            description, url, apply_url, source_published_at, first_seen_at,
            last_seen_at, last_changed_at, status, content_hash, salary_min,
            salary_max, salary_currency, metadata_json, last_scan_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(job_key) DO UPDATE SET
            company = excluded.company,
            title = excluded.title,
            location = excluded.location,
            description = excluded.description,
            url = excluded.url,
            apply_url = excluded.apply_url,
            source_published_at = excluded.source_published_at,
            last_seen_at = excluded.last_seen_at,
            last_changed_at = CASE
                WHEN jobs.content_hash != excluded.content_hash OR jobs.status = 'closed'
                THEN excluded.last_changed_at ELSE jobs.last_changed_at END,
            closed_at = NULL,
            status = 'active',
            content_hash = excluded.content_hash,
            salary_min = excluded.salary_min,
            salary_max = excluded.salary_max,
            salary_currency = excluded.salary_currency,
            metadata_json = excluded.metadata_json,
            last_scan_id = excluded.last_scan_id
        """,
        values,
    )
    connection.execute(
        """
        UPDATE jobs SET deadline_at = ?, city_id = ?, role_family = ?, seniority = ?,
            experience_min = ?, experience_max = ?, work_mode = ?, employment_type = ?,
            apply_channel = ?, requisition_id = ?, published_at_confidence = ?,
            raw_published_at = ?, raw_updated_at = ?, missing_complete_scans = 0,
            needs_verification_at = NULL
        WHERE job_key = ?
        """,
        (
            isoformat(job.deadline_at), job.city_id, job.role_family, job.seniority,
            job.experience_min, job.experience_max, job.work_mode, job.employment_type,
            job.apply_channel, job.requisition_id, job.published_at_confidence,
            job.raw_published_at, job.raw_updated_at, job.key,
        ),
    )
    if event in {"new", "changed", "reopened"}:
        connection.execute(
            "INSERT OR IGNORE INTO job_versions(job_key, content_hash, observed_at, payload_json) "
            "VALUES (?, ?, ?, ?)",
            (job.key, job.content_hash, now, json.dumps(job.to_dict(), ensure_ascii=False)),
        )
    _ensure_entity(connection, job.key, now)
    return event


def _entity_id(job_key: str) -> str:
    return f"ent_{sha256(job_key.encode('utf-8')).hexdigest()[:20]}"


def _ensure_entity(connection: sqlite3.Connection, job_key: str, now: str) -> str:
    row = connection.execute(
        "SELECT entity_id FROM job_entity_sources WHERE job_key = ?", (job_key,)
    ).fetchone()
    if row:
        return str(row["entity_id"])
    entity_id = _entity_id(job_key)
    connection.execute(
        "INSERT OR IGNORE INTO job_entities "
        "(entity_id, canonical_job_key, status, created_at, updated_at) "
        "VALUES (?, ?, 'active', ?, ?)",
        (entity_id, job_key, now, now),
    )
    connection.execute(
        "INSERT OR IGNORE INTO job_entity_sources "
        "(entity_id, job_key, is_canonical, attached_at) VALUES (?, ?, 1, ?)",
        (entity_id, job_key, now),
    )
    return entity_id


def close_missing(
    connection: sqlite3.Connection,
    source: str,
    board: str,
    scan_id: str,
    observed_at: datetime,
    *,
    complete: bool = True,
    required_complete_scans: int = 1,
) -> list[str]:
    if not complete:
        return []
    rows = connection.execute(
        """
        SELECT job_key, missing_complete_scans FROM jobs
        WHERE source = ? AND board = ? AND status = 'active' AND last_scan_id != ?
        """,
        (source, board, scan_id),
    ).fetchall()
    for row in rows:
        connection.execute(
            "UPDATE jobs SET missing_complete_scans = missing_complete_scans + 1 WHERE job_key = ?",
            (row["job_key"],),
        )
    keys = [
        row["job_key"] for row in rows
        if int(row["missing_complete_scans"]) + 1 >= max(1, required_complete_scans)
    ]
    if keys:
        connection.executemany(
            "UPDATE jobs SET status = 'closed', closed_at = ? WHERE job_key = ?",
            [(isoformat(observed_at), key) for key in keys],
        )
    return keys


def record_source_run(
    connection: sqlite3.Connection,
    *,
    run_id: str,
    source: str,
    board: str,
    started_at: datetime,
    finished_at: datetime,
    complete: bool,
    status: str,
    fetched_count: int = 0,
    canonical_count: int = 0,
    warnings: list[str] | None = None,
    stats: dict | None = None,
    error: str | None = None,
) -> None:
    connection.execute(
        """
        INSERT OR REPLACE INTO source_runs(
            run_id, source, board, started_at, finished_at, complete, status,
            fetched_count, canonical_count, warnings_json, stats_json, error
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            run_id, source, board, isoformat(started_at), isoformat(finished_at),
            int(complete), status, fetched_count, canonical_count,
            json.dumps(warnings or [], ensure_ascii=False),
            json.dumps(stats or {}, ensure_ascii=False), error,
        ),
    )


def source_health(connection: sqlite3.Connection) -> list[dict]:
    rows = connection.execute(
        """
        SELECT r.* FROM source_runs r
        JOIN (
            SELECT source, board, MAX(started_at) AS latest
            FROM source_runs GROUP BY source, board
        ) x ON x.source = r.source AND x.board = r.board AND x.latest = r.started_at
        ORDER BY r.source, r.board
        """
    ).fetchall()
    output = []
    for row in rows:
        item = dict(row)
        item["complete"] = bool(item["complete"])
        item["warnings"] = json.loads(item.pop("warnings_json"))
        item["stats"] = json.loads(item.pop("stats_json"))
        output.append(item)
    return output


def funnel_metrics(connection: sqlite3.Connection) -> dict:
    fetched = connection.execute("SELECT COALESCE(SUM(fetched_count), 0) FROM source_runs").fetchone()[0]
    canonical = connection.execute("SELECT COUNT(*) FROM job_entities WHERE status = 'active'").fetchone()[0]
    shortlisted = connection.execute(
        "SELECT COUNT(DISTINCT entity_id) FROM notifications WHERE kind IN ('A','B')"
    ).fetchone()[0]
    applied = connection.execute("SELECT COUNT(*) FROM applications").fetchone()[0]
    replies = connection.execute(
        "SELECT COUNT(*) FROM applications WHERE state IN ('replied','interview','offer')"
    ).fetchone()[0]
    interviews = connection.execute(
        "SELECT COUNT(*) FROM applications WHERE state IN ('interview','offer')"
    ).fetchone()[0]
    lag_rows = connection.execute(
        """
        SELECT (julianday(first_seen_at) - julianday(source_published_at)) * 1440.0 AS lag
        FROM jobs WHERE source IN ('greenhouse','lever','ashby','workday','career_page','public_pages')
          AND source_published_at IS NOT NULL AND published_at_confidence IN ('high','medium')
          AND julianday(first_seen_at) >= julianday(source_published_at)
        ORDER BY lag
        """
    ).fetchall()
    lags = [float(row["lag"]) for row in lag_rows]
    median = None
    if lags:
        middle = len(lags) // 2
        median = lags[middle] if len(lags) % 2 else (lags[middle - 1] + lags[middle]) / 2
    return {
        "fetched": int(fetched), "canonical": int(canonical),
        "shortlisted": int(shortlisted), "applied": int(applied),
        "reply": int(replies), "interview": int(interviews),
        "median_detection_lag_minutes": round(median, 2) if median is not None else None,
    }


def queue_notification(
    connection: sqlite3.Connection,
    *,
    entity_id: str,
    version_hash: str,
    channel: str,
    kind: str,
    payload: dict,
) -> bool:
    cursor = connection.execute(
        """
        INSERT OR IGNORE INTO notifications(
            entity_id, version_hash, channel, kind, status, payload_json
        ) VALUES (?, ?, ?, ?, 'queued', ?)
        """,
        (entity_id, version_hash, channel, kind, json.dumps(payload, ensure_ascii=False)),
    )
    return cursor.rowcount == 1


def pending_notifications(
    connection: sqlite3.Connection, *, channel: str, kind: str, limit: int = 50
) -> list[dict]:
    rows = connection.execute(
        "SELECT * FROM notifications WHERE channel = ? AND kind = ? AND status = 'queued' "
        "ORDER BY notification_id LIMIT ?",
        (channel, kind, limit),
    ).fetchall()
    output = []
    for row in rows:
        item = dict(row)
        item["payload"] = json.loads(item.pop("payload_json"))
        output.append(item)
    return output


def mark_notification(
    connection: sqlite3.Connection, notification_ids: list[int], *, status: str, sent_at: datetime | None = None
) -> None:
    if not notification_ids:
        return
    connection.executemany(
        "UPDATE notifications SET status = ?, sent_at = ? WHERE notification_id = ?",
        [(status, isoformat(sent_at), notification_id) for notification_id in notification_ids],
    )


def age_manual_imports(connection: sqlite3.Connection, observed_at: datetime) -> dict[str, int]:
    now = isoformat(observed_at)
    verify = connection.execute(
        """
        UPDATE jobs SET needs_verification_at = COALESCE(needs_verification_at, ?)
        WHERE source LIKE '%_import' AND deadline_at IS NULL AND status = 'active'
          AND julianday(?) - julianday(first_seen_at) >= 14
        """,
        (now, now),
    ).rowcount
    hidden = connection.execute(
        """
        UPDATE jobs SET status = 'hidden'
        WHERE source LIKE '%_import' AND deadline_at IS NULL AND status = 'active'
          AND julianday(?) - julianday(first_seen_at) >= 30
        """,
        (now,),
    ).rowcount
    return {"needs_verification": verify, "hidden": hidden}


def close_expired(connection: sqlite3.Connection, observed_at: datetime) -> list[str]:
    now = isoformat(observed_at)
    rows = connection.execute(
        "SELECT job_key FROM jobs WHERE status = 'active' AND deadline_at IS NOT NULL "
        "AND deadline_at <= ?",
        (now,),
    ).fetchall()
    keys = [row["job_key"] for row in rows]
    connection.executemany(
        "UPDATE jobs SET status = 'closed', closed_at = ? WHERE job_key = ?",
        [(now, key) for key in keys],
    )
    return keys


def _record(row: sqlite3.Row) -> dict:
    result = dict(row)
    result["metadata"] = json.loads(result.pop("metadata_json"))
    return result


def list_jobs(
    connection: sqlite3.Connection,
    *,
    include_closed: bool = False,
    include_duplicates: bool = False,
    limit: int = 100,
) -> list[dict]:
    conditions = []
    if not include_closed:
        conditions.append("status = 'active'")
    if not include_duplicates:
        conditions.append("job_key NOT IN (SELECT job_key FROM job_duplicates)")
    where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    rows = connection.execute(
        f"SELECT * FROM jobs {where} ORDER BY first_seen_at DESC LIMIT ?", (limit,)
    ).fetchall()
    return [_record(row) for row in rows]


def get_job(connection: sqlite3.Connection, job_key: str) -> dict | None:
    row = connection.execute(
        "SELECT * FROM jobs WHERE job_key = ?", (job_key,)
    ).fetchone()
    return _record(row) if row else None


def get_entity(connection: sqlite3.Connection, entity_id: str) -> dict | None:
    row = connection.execute(
        """
        SELECT e.*, j.* FROM job_entities e
        JOIN jobs j ON j.job_key = e.canonical_job_key
        WHERE e.entity_id = ?
        """,
        (entity_id,),
    ).fetchone()
    return _record(row) if row else None


def entity_for_job(connection: sqlite3.Connection, job_key: str) -> str | None:
    row = connection.execute(
        "SELECT entity_id FROM job_entity_sources WHERE job_key = ?", (job_key,)
    ).fetchone()
    return str(row["entity_id"]) if row else None


def merge_entities(
    connection: sqlite3.Connection,
    left_entity_id: str,
    right_entity_id: str,
    *,
    observed_at: datetime,
    note: str | None = None,
) -> None:
    if left_entity_id == right_entity_id:
        raise ValueError("Cannot merge an entity into itself")
    entities = {
        row["entity_id"]: row for row in connection.execute(
            "SELECT * FROM job_entities WHERE entity_id IN (?, ?)",
            (left_entity_id, right_entity_id),
        ).fetchall()
    }
    if set(entities) != {left_entity_id, right_entity_id}:
        raise ValueError("Both merge entities must exist")
    connection.execute(
        """
        DELETE FROM notifications WHERE entity_id = ? AND EXISTS (
          SELECT 1 FROM notifications keep
          WHERE keep.entity_id = ?
            AND keep.version_hash = notifications.version_hash
            AND keep.channel = notifications.channel AND keep.kind = notifications.kind
        )
        """,
        (right_entity_id, left_entity_id),
    )
    for table in ("job_entity_sources", "applications", "resume_artifacts", "notifications", "dispositions"):
        connection.execute(
            f"UPDATE {table} SET entity_id = ? WHERE entity_id = ?",
            (left_entity_id, right_entity_id),
        )
    connection.execute(
        "UPDATE job_entities SET status = 'merged', suspected_duplicate_of = ?, updated_at = ? "
        "WHERE entity_id = ?",
        (left_entity_id, isoformat(observed_at), right_entity_id),
    )
    connection.execute(
        "UPDATE job_entities SET updated_at = ? WHERE entity_id = ?",
        (isoformat(observed_at), left_entity_id),
    )
    connection.execute(
        "UPDATE job_entity_sources SET is_canonical = CASE WHEN job_key = ? THEN 1 ELSE 0 END "
        "WHERE entity_id = ?",
        (entities[left_entity_id]["canonical_job_key"], left_entity_id),
    )
    connection.execute(
        "INSERT INTO entity_overrides(action, left_entity_id, right_entity_id, created_at, note) "
        "VALUES ('merge', ?, ?, ?, ?)",
        (left_entity_id, right_entity_id, isoformat(observed_at), note),
    )


def split_entity_source(
    connection: sqlite3.Connection,
    entity_id: str,
    job_key: str,
    *,
    observed_at: datetime,
    note: str | None = None,
) -> str:
    row = connection.execute(
        "SELECT 1 FROM job_entity_sources WHERE entity_id = ? AND job_key = ?",
        (entity_id, job_key),
    ).fetchone()
    if not row:
        raise ValueError("Job source is not attached to that entity")
    count = connection.execute(
        "SELECT COUNT(*) FROM job_entity_sources WHERE entity_id = ?", (entity_id,)
    ).fetchone()[0]
    if count < 2:
        raise ValueError("Cannot split the only source from an entity")
    new_entity_id = f"ent_split_{sha256(f'{entity_id}:{job_key}'.encode()).hexdigest()[:16]}"
    now = isoformat(observed_at)
    connection.execute(
        """
        INSERT INTO job_entities(entity_id, canonical_job_key, status, created_at, updated_at)
        VALUES (?, ?, 'active', ?, ?)
        ON CONFLICT(entity_id) DO UPDATE SET canonical_job_key = excluded.canonical_job_key,
            status = 'active', suspected_duplicate_of = NULL, updated_at = excluded.updated_at
        """,
        (new_entity_id, job_key, now, now),
    )
    connection.execute(
        "UPDATE job_entity_sources SET entity_id = ?, is_canonical = 1 WHERE job_key = ?",
        (new_entity_id, job_key),
    )
    old = connection.execute(
        "SELECT job_key FROM job_entity_sources WHERE entity_id = ? ORDER BY is_canonical DESC, attached_at LIMIT 1",
        (entity_id,),
    ).fetchone()
    connection.execute(
        "UPDATE job_entities SET canonical_job_key = ?, updated_at = ?, suspected_duplicate_of = NULL "
        "WHERE entity_id = ?",
        (old["job_key"], now, entity_id),
    )
    connection.execute(
        "UPDATE job_entity_sources SET is_canonical = CASE WHEN job_key = ? THEN 1 ELSE 0 END "
        "WHERE entity_id = ?",
        (old["job_key"], entity_id),
    )
    connection.execute(
        "INSERT INTO entity_overrides(action, left_entity_id, right_entity_id, created_at, note) "
        "VALUES ('split', ?, ?, ?, ?)",
        (entity_id, new_entity_id, now, note),
    )
    return new_entity_id


def significant_version_change(connection: sqlite3.Connection, job_key: str) -> bool:
    rows = connection.execute(
        "SELECT payload_json FROM job_versions WHERE job_key = ? ORDER BY version_id DESC LIMIT 2",
        (job_key,),
    ).fetchall()
    if len(rows) < 2:
        return True
    current, previous = (json.loads(row["payload_json"]) for row in rows)
    if current.get("title") != previous.get("title") or current.get("location") != previous.get("location"):
        return True
    left = _normalized(str(current.get("description") or ""))
    right = _normalized(str(previous.get("description") or ""))
    return SequenceMatcher(None, left, right, autojunk=False).ratio() < 0.92


APPLICATION_STATES = (
    "shortlisted", "preparing", "ready_for_review", "applying", "submitted",
    "replied", "interview", "offer", "rejected", "withdrawn",
)


def update_application(
    connection: sqlite3.Connection,
    *,
    entity_id: str,
    state: str,
    application_id: str | None = None,
    resume_artifact_id: str | None = None,
    apply_url: str | None = None,
    receipt: dict | None = None,
    observed_at: datetime,
    confirmed_submitted: bool = False,
    user_id: str | None = None,
) -> str:
    if state not in APPLICATION_STATES:
        raise ValueError(f"Invalid application state: {state}")
    if state == "submitted":
        if not confirmed_submitted:
            raise ValueError("Submitted state requires explicit user confirmation")
        required_receipt = {"url", "timestamp", "resume_hash", "answer_snapshot"}
        missing_receipt = required_receipt - set(receipt or {})
        missing_receipt |= {
            key for key in {"url", "timestamp", "resume_hash"}
            if not (receipt or {}).get(key)
        }
        if missing_receipt:
            raise ValueError(f"Submitted receipt is missing: {', '.join(sorted(missing_receipt))}")
    now = isoformat(observed_at)
    identity = f"{user_id or 'local'}:{entity_id}"
    application_id = application_id or f"app_{sha256(identity.encode()).hexdigest()[:20]}"
    existing = connection.execute(
        "SELECT state, user_id FROM applications WHERE application_id = ?", (application_id,)
    ).fetchone()
    if existing:
        if user_id is not None and existing["user_id"] != user_id:
            raise ValueError("Application does not belong to this user")
        old_index = APPLICATION_STATES.index(existing["state"])
        new_index = APPLICATION_STATES.index(state)
        terminal = {"offer", "rejected", "withdrawn"}
        if new_index < old_index and existing["state"] not in terminal:
            raise ValueError(f"Application state cannot move backward: {existing['state']} -> {state}")
    submitted_at = now if state == "submitted" else None
    connection.execute(
        """
        INSERT INTO applications(
            application_id, entity_id, resume_artifact_id, state, apply_url,
            submitted_at, receipt_json, created_at, updated_at, user_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(application_id) DO UPDATE SET
            resume_artifact_id = COALESCE(excluded.resume_artifact_id, applications.resume_artifact_id),
            state = excluded.state,
            apply_url = COALESCE(excluded.apply_url, applications.apply_url),
            submitted_at = COALESCE(excluded.submitted_at, applications.submitted_at),
            receipt_json = COALESCE(excluded.receipt_json, applications.receipt_json),
            user_id = COALESCE(excluded.user_id, applications.user_id),
            updated_at = excluded.updated_at
        """,
        (
            application_id, entity_id, resume_artifact_id, state, apply_url,
            submitted_at, json.dumps(receipt, ensure_ascii=False) if receipt else None,
            now, now, user_id,
        ),
    )
    connection.execute(
        "INSERT INTO outcome_events(application_id, state, occurred_at, metadata_json, user_id) "
        "VALUES (?, ?, ?, ?, ?)",
        (application_id, state, now, json.dumps(receipt or {}, ensure_ascii=False), user_id),
    )
    return application_id


def save_resume_artifact(
    connection: sqlite3.Connection,
    *,
    artifact_id: str,
    entity_id: str,
    profile: str,
    status: str,
    evidence_ids: list[str],
    observed_at: datetime,
    pdf_path: str | None = None,
    html_path: str | None = None,
    manifest_path: str | None = None,
    content_hash: str | None = None,
    user_id: str | None = None,
) -> None:
    now = isoformat(observed_at)
    connection.execute(
        """
        INSERT INTO resume_artifacts(
            artifact_id, entity_id, profile, status, pdf_path, html_path,
            manifest_path, content_hash, evidence_json, created_at, updated_at, user_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(artifact_id) DO UPDATE SET
            status = excluded.status,
            pdf_path = COALESCE(excluded.pdf_path, resume_artifacts.pdf_path),
            html_path = COALESCE(excluded.html_path, resume_artifacts.html_path),
            manifest_path = COALESCE(excluded.manifest_path, resume_artifacts.manifest_path),
            content_hash = COALESCE(excluded.content_hash, resume_artifacts.content_hash),
            evidence_json = excluded.evidence_json,
            user_id = COALESCE(excluded.user_id, resume_artifacts.user_id),
            updated_at = excluded.updated_at
        """,
        (
            artifact_id, entity_id, profile, status, pdf_path, html_path,
            manifest_path, content_hash, json.dumps(evidence_ids), now, now, user_id,
        ),
    )


def get_resume_artifact(
    connection: sqlite3.Connection, artifact_id: str, *, user_id: str | None = None
) -> dict | None:
    row = connection.execute(
        "SELECT * FROM resume_artifacts WHERE artifact_id = ?"
        + (" AND user_id = ?" if user_id is not None else ""),
        (artifact_id, user_id) if user_id is not None else (artifact_id,),
    ).fetchone()
    if not row:
        return None
    item = dict(row)
    item["evidence_ids"] = json.loads(item.pop("evidence_json"))
    return item


def outcome_metrics(connection: sqlite3.Connection) -> list[dict]:
    rows = connection.execute(
        """
        SELECT j.source, COALESCE(j.role_family, 'unknown') AS role_family,
               COALESCE(r.profile, 'none') AS resume_profile,
               COUNT(*) AS applications,
               SUM(CASE WHEN a.state IN ('replied','interview','offer') THEN 1 ELSE 0 END) AS replies,
               SUM(CASE WHEN a.state IN ('interview','offer') THEN 1 ELSE 0 END) AS interviews,
               SUM(CASE WHEN a.state = 'offer' THEN 1 ELSE 0 END) AS offers
        FROM applications a
        JOIN job_entities e ON e.entity_id = a.entity_id
        JOIN jobs j ON j.job_key = e.canonical_job_key
        LEFT JOIN resume_artifacts r ON r.artifact_id = a.resume_artifact_id
        GROUP BY j.source, j.role_family, r.profile
        ORDER BY applications DESC, j.source, role_family
        """
    ).fetchall()
    return [dict(row) for row in rows]


def posting_from_record(record: dict) -> JobPosting:
    return JobPosting(
        source=record["source"],
        board=record["board"],
        external_id=record["external_id"],
        company=record["company"],
        title=record["title"],
        location=record["location"],
        description=record["description"],
        url=record["url"],
        apply_url=record["apply_url"],
        source_published_at=parse_datetime(record["source_published_at"]),
        salary_min=record["salary_min"],
        salary_max=record["salary_max"],
        salary_currency=record["salary_currency"],
        raw_published_at=record.get("raw_published_at"),
        raw_updated_at=record.get("raw_updated_at"),
        deadline_at=parse_datetime(record.get("deadline_at")),
        city_id=record.get("city_id"),
        role_family=record.get("role_family"),
        seniority=record.get("seniority"),
        experience_min=record.get("experience_min"),
        experience_max=record.get("experience_max"),
        work_mode=record.get("work_mode"),
        employment_type=record.get("employment_type"),
        apply_channel=record.get("apply_channel") or "web",
        requisition_id=record.get("requisition_id"),
        published_at_confidence=record.get("published_at_confidence") or "unknown",
        metadata=record["metadata"],
    )
