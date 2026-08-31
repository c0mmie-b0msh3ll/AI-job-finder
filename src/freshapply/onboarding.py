from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import timezone
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
from typing import Any
from urllib.request import Request as UrlRequest, urlopen
from uuid import uuid4

from docx import Document
from pypdf import PdfReader

from .config import AppConfig, SourceConfig, load_vault
from .models import parse_datetime, plain_text, utc_now
from .normalization import hydrate_posting, match_text, normalize_city
from .resume import extract_job_sections
from .storage import database, entity_for_job, list_jobs, posting_from_record


MAX_CV_BYTES = 10 * 1024 * 1024
ALLOWED_MIME = {
    "application/pdf": ".pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
}
REQUIRED_TARGET_FIELDS = ("roles", "locations", "level")
QUESTION_COPY = {
    "roles": "Bạn muốn FreshApply ưu tiên những vai trò nào? Ví dụ: Cybersecurity/SOC, AI/ML, MLOps hoặc Python Backend.",
    "locations": "Bạn muốn làm ở đâu? Có thể trả lời thành phố và có chấp nhận remote tại Việt Nam hay không.",
    "level": "Bạn đang nhắm tới internship, fresher hay junior?",
}

# These are search expansions, not a list of allowed careers. Unknown roles fall
# back to their own meaningful words, so one user's profile cannot bias another's.
ROLE_SEARCH_ALIASES: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("cybersecurity", "cyber security", "information security", "soc", "application security", "appsec", "pentest"),
     ("cybersecurity", "information-security", "application-security", "security")),
    (("machine learning", "ai/ml", "artificial intelligence", "computer vision"),
     ("ai-engineer", "machine-learning", "computer-vision")),
    (("mlops", "aiops", "devops", "cloud", "platform"),
     ("mlops", "devops", "cloud", "platform-engineer")),
    (("python", "backend", "software engineering", "software developer"),
     ("python", "backend", "software-engineer")),
)
GENERIC_ROLE_WORDS = {"and", "engineer", "engineering", "intern", "internship", "fresher", "junior", "entry", "level", "role", "developer"}


@dataclass(frozen=True)
class OnboardingInput:
    kind: str
    text: str = ""
    filename: str | None = None
    content_type: str | None = None
    content: bytes | None = None
    storage_path: str | None = None


def _now() -> str:
    return utc_now().isoformat()


def ensure_member_profile(config: AppConfig, user_id: str, *, seed_existing: bool = False) -> dict[str, Any]:
    now = _now()
    with database(config.database) as connection:
        row = connection.execute("SELECT * FROM member_profiles WHERE user_id = ?", (user_id,)).fetchone()
        if row:
            if seed_existing and row["onboarding_status"] != "complete" and int(row["profile_version"] or 0) == 0:
                vault = load_vault(config.career_vault)
                target = vault.get("target_profile") or {}
                normalized_target = {
                    "roles": list(target.get("primary_roles") or []),
                    "locations": list(target.get("preferred_locations") or []),
                    "level": "intern/fresher/junior" if target else "",
                }
                if all(normalized_target.values()):
                    identity = vault.get("identity") or {}
                    connection.execute(
                        "UPDATE member_profiles SET display_name=?, onboarding_status='complete', "
                        "profile_version=1, target_json=?, vault_json=?, updated_at=? WHERE user_id=?",
                        (identity.get("name"), json.dumps(normalized_target, ensure_ascii=False),
                         json.dumps(vault, ensure_ascii=False), now, user_id),
                    )
                    _replace_facts(connection, user_id, vault.get("facts") or [], now)
                    row = connection.execute(
                        "SELECT * FROM member_profiles WHERE user_id = ?", (user_id,)
                    ).fetchone()
            return _profile_row(row)
        vault = load_vault(config.career_vault) if seed_existing else {}
        target = vault.get("target_profile") or {}
        normalized_target = {
            "roles": list(target.get("primary_roles") or []),
            "locations": list(target.get("preferred_locations") or []),
            "level": "intern/fresher/junior" if target else "",
        }
        status = "complete" if all(normalized_target.values()) else "not_started"
        identity = vault.get("identity") or {}
        connection.execute(
            "INSERT INTO member_profiles(user_id, display_name, onboarding_status, profile_version, "
            "target_json, vault_json, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                user_id, identity.get("name"), status, 1 if status == "complete" else 0,
                json.dumps(normalized_target, ensure_ascii=False),
                json.dumps(vault, ensure_ascii=False), now, now,
            ),
        )
        if vault.get("facts"):
            _replace_facts(connection, user_id, vault["facts"], now)
        row = connection.execute("SELECT * FROM member_profiles WHERE user_id = ?", (user_id,)).fetchone()
        return _profile_row(row)


def get_member_profile(config: AppConfig, user_id: str) -> dict[str, Any]:
    with database(config.database) as connection:
        row = connection.execute("SELECT * FROM member_profiles WHERE user_id = ?", (user_id,)).fetchone()
        sessions = connection.execute(
            "SELECT session_id, status, input_kind, missing_json, updated_at FROM onboarding_sessions "
            "WHERE user_id = ? ORDER BY updated_at DESC LIMIT 1", (user_id,),
        ).fetchone()
        latest_task = None
        if sessions:
            latest_task = connection.execute(
                "SELECT task_id, status, phase, updated_at FROM background_tasks "
                "WHERE user_id = ? AND kind = 'onboarding_match' AND context_id = ? "
                "ORDER BY updated_at DESC LIMIT 1",
                (user_id, sessions["session_id"]),
            ).fetchone()
    if not row:
        return {"user_id": user_id, "onboarding_status": "not_started", "profile_version": 0, "target": {}, "latest_session": None}
    result = _profile_row(row)
    result["latest_session"] = {
        **dict(sessions), "missing_fields": json.loads(sessions["missing_json"] or "[]")
    } if sessions else None
    result["latest_task"] = dict(latest_task) if latest_task else None
    return result


def start_onboarding(config: AppConfig, user_id: str, source: OnboardingInput) -> dict[str, Any]:
    if source.kind not in {"prompt", "cv"}:
        raise ValueError("input_kind must be prompt or cv")
    ensure_member_profile(config, user_id, seed_existing=user_id == "local-nam")
    session_id = f"onb_{uuid4().hex[:20]}"
    source_path: str | None = source.storage_path
    text = source.text.strip()
    if source.kind == "cv":
        if source.content is None:
            raise ValueError("CV bytes are required for local upload")
        _validate_upload(source.filename or "cv", source.content_type or "", source.content)
        upload_id = f"upl_{uuid4().hex[:20]}"
        extension = ALLOWED_MIME[source.content_type or ""]
        upload_dir = config.database.parent / "member_uploads" / _safe_segment(user_id) / session_id
        upload_dir.mkdir(parents=True, exist_ok=True)
        target = upload_dir / f"{upload_id}{extension}"
        target.write_bytes(source.content)
        source_path = str(target)
        text = _extract_document_text(source.content, extension)
        if len(text.strip()) < 80:
            raise ValueError("CV không có đủ text để đọc. Hãy dùng PDF/DOCX text-based hoặc kể về bản thân bằng prompt.")
    extracted = _extract_profile(text, source_name=source.filename or "natural-language prompt")
    missing = _missing_fields(extracted["target"])
    questions = [QUESTION_COPY[field] for field in missing[:3]]
    status = "needs_clarification" if missing else "review_ready"
    now = _now()
    with database(config.database) as connection:
        connection.execute(
            "INSERT INTO onboarding_sessions(session_id, user_id, input_kind, status, source_name, source_path, "
            "input_text, extracted_json, missing_json, questions_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (session_id, user_id, source.kind, status, source.filename, source_path, text,
             json.dumps(extracted, ensure_ascii=False), json.dumps(missing),
             json.dumps(questions, ensure_ascii=False), now, now),
        )
        connection.execute(
            "INSERT INTO onboarding_messages(session_id, user_id, role, content, created_at) VALUES (?, ?, 'user', ?, ?)",
            (session_id, user_id, text[:12000], now),
        )
        if questions:
            connection.execute(
                "INSERT INTO onboarding_messages(session_id, user_id, role, content, created_at) VALUES (?, ?, 'assistant', ?, ?)",
                (session_id, user_id, "\n".join(questions), now),
            )
        if source.kind == "cv" and source_path:
            connection.execute(
                "INSERT INTO profile_uploads(upload_id, user_id, session_id, original_name, content_type, byte_size, "
                "storage_path, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'parsed', ?)",
                (Path(source_path).stem, user_id, session_id, source.filename or "CV", source.content_type,
                 len(source.content or b""), source_path, now),
            )
    return get_onboarding_session(config, user_id, session_id)


def answer_onboarding(config: AppConfig, user_id: str, session_id: str, answer: str) -> dict[str, Any]:
    answer = answer.strip()
    if not answer:
        raise ValueError("Answer is required")
    with database(config.database) as connection:
        row = connection.execute(
            "SELECT * FROM onboarding_sessions WHERE session_id = ? AND user_id = ?", (session_id, user_id)
        ).fetchone()
        if not row:
            raise ValueError("Unknown onboarding session")
        extracted = json.loads(row["extracted_json"] or "{}")
        supplement = _extract_profile(answer, source_name="clarification")
        target = extracted.setdefault("target", {})
        for key in REQUIRED_TARGET_FIELDS:
            value = supplement["target"].get(key)
            if value:
                target[key] = value
        extracted.setdefault("facts", []).extend(supplement.get("facts", []))
        extracted["facts"] = _dedupe_facts(extracted["facts"])
        missing = _missing_fields(target)
        questions = [QUESTION_COPY[field] for field in missing[:3]]
        status = "needs_clarification" if missing else "review_ready"
        now = _now()
        connection.execute(
            "UPDATE onboarding_sessions SET status=?, input_text=input_text || ?, extracted_json=?, missing_json=?, "
            "questions_json=?, updated_at=? WHERE session_id=? AND user_id=?",
            (status, "\n" + answer, json.dumps(extracted, ensure_ascii=False), json.dumps(missing),
             json.dumps(questions, ensure_ascii=False), now, session_id, user_id),
        )
        connection.execute(
            "INSERT INTO onboarding_messages(session_id, user_id, role, content, created_at) VALUES (?, ?, 'user', ?, ?)",
            (session_id, user_id, answer, now),
        )
        if questions:
            connection.execute(
                "INSERT INTO onboarding_messages(session_id, user_id, role, content, created_at) VALUES (?, ?, 'assistant', ?, ?)",
                (session_id, user_id, "\n".join(questions), now),
            )
    return get_onboarding_session(config, user_id, session_id)


def confirm_onboarding(config: AppConfig, user_id: str, session_id: str, target: dict[str, Any]) -> dict[str, Any]:
    clean_target = {
        "roles": _as_list(target.get("roles")),
        "locations": _as_list(target.get("locations")),
        "level": str(target.get("level") or "").strip(),
    }
    missing = _missing_fields(clean_target)
    if missing:
        raise ValueError(f"Missing required profile fields: {', '.join(missing)}")
    now = _now()
    with database(config.database) as connection:
        row = connection.execute(
            "SELECT extracted_json FROM onboarding_sessions WHERE session_id=? AND user_id=?", (session_id, user_id)
        ).fetchone()
        if not row:
            raise ValueError("Unknown onboarding session")
        extracted = json.loads(row["extracted_json"] or "{}")
        extracted["target"] = clean_target
        profile = connection.execute("SELECT profile_version FROM member_profiles WHERE user_id=?", (user_id,)).fetchone()
        version = int(profile["profile_version"] or 0) + 1
        vault = {
            "version": 2,
            "identity": extracted.get("identity", {}),
            "target_profile": {
                "primary_roles": clean_target["roles"], "preferred_locations": clean_target["locations"],
                "target_level": clean_target["level"],
            },
            "summary": extracted.get("summary", ""), "facts": extracted.get("facts", []),
            "skills": extracted.get("skills", []), "source_document": extracted.get("source_name"),
        }
        connection.execute(
            "UPDATE member_profiles SET display_name=?, onboarding_status='complete', profile_version=?, target_json=?, "
            "vault_json=?, updated_at=? WHERE user_id=?",
            (extracted.get("identity", {}).get("name"), version, json.dumps(clean_target, ensure_ascii=False),
             json.dumps(vault, ensure_ascii=False), now, user_id),
        )
        connection.execute(
            "UPDATE onboarding_sessions SET status='confirmed', extracted_json=?, missing_json='[]', "
            "questions_json='[]', updated_at=? WHERE session_id=? AND user_id=?",
            (json.dumps(extracted, ensure_ascii=False), now, session_id, user_id),
        )
        _replace_facts(connection, user_id, extracted.get("facts", []), now)
        connection.execute("DELETE FROM user_job_matches WHERE user_id=?", (user_id,))
    return get_member_profile(config, user_id)


def get_onboarding_session(config: AppConfig, user_id: str, session_id: str) -> dict[str, Any]:
    with database(config.database) as connection:
        row = connection.execute(
            "SELECT * FROM onboarding_sessions WHERE session_id=? AND user_id=?", (session_id, user_id)
        ).fetchone()
        messages = connection.execute(
            "SELECT role, content, created_at FROM onboarding_messages WHERE session_id=? AND user_id=? ORDER BY message_id",
            (session_id, user_id),
        ).fetchall()
    if not row:
        raise ValueError("Unknown onboarding session")
    result = dict(row)
    result["extracted"] = json.loads(result.pop("extracted_json") or "{}")
    result["missing_fields"] = json.loads(result.pop("missing_json") or "[]")
    result["questions"] = json.loads(result.pop("questions_json") or "[]")
    result["messages"] = [dict(message) for message in messages]
    result.pop("input_text", None)
    return result


def location_matches_target(job: dict[str, Any], target_locations: list[str]) -> bool:
    """Match source display locations through canonical city IDs."""
    if not target_locations:
        return True
    job_location = str(job.get("location") or "")
    job_text = match_text(job_location)
    job_city = str(job.get("city_id") or normalize_city(job_location) or "")
    job_mode = match_text(str(job.get("work_mode") or ""))
    target_texts = [match_text(location) for location in target_locations if str(location).strip()]
    target_cities = {
        city for location in target_locations if (city := normalize_city(location)) not in {None, "vietnam_other"}
    }
    wants_remote = any("remote" in text or "tu xa" in text for text in target_texts)
    wants_vietnam_wide = any(
        text in {"vietnam", "viet nam", "toan quoc", "toan vietnam", "toan viet nam"}
        for text in target_texts
    )
    if job_city and job_city in target_cities:
        return True
    if wants_remote and ("remote" in job_text or "remote" in job_mode):
        return True
    if wants_vietnam_wide and job_city in {"ho_chi_minh", "da_nang", "vietnam_other"}:
        return True
    return any(text and text in job_text for text in target_texts if "remote" not in text)


def _profile_role_signals(roles: list[str]) -> list[str]:
    target_text = match_text(" ".join(roles))
    signals: list[str] = []
    for triggers, aliases in ROLE_SEARCH_ALIASES:
        if any(match_text(trigger) in target_text for trigger in triggers):
            signals.extend(aliases)
    for role in roles:
        normalized = match_text(role)
        if normalized:
            signals.append(normalized)
        signals.extend(
            token for token in re.findall(r"[a-z0-9+#.]{3,}", normalized)
            if token not in GENERIC_ROLE_WORDS
        )
    return list(dict.fromkeys(signal for signal in signals if len(signal) >= 3))[:16]


def _term_present(term: str, text: str) -> bool:
    normalized = match_text(term)
    return bool(normalized) and f" {normalized} " in f" {text} "


def _profile_skill_matches(vault: dict[str, Any], text: str) -> list[str]:
    matched: list[str] = []
    for skill in vault.get("skills", []):
        skill_text = match_text(str(skill))
        if skill_text and _term_present(skill_text, text):
            matched.append(str(skill))
    return list(dict.fromkeys(matched))[:8]


def _profile_rank_job(
    record: dict[str, Any], entity_id: str, profile: dict[str, Any], config: AppConfig,
) -> dict[str, Any] | None:
    """Rank from the candidate's own vault, never from the seeded local user's match cache."""
    posting = hydrate_posting(posting_from_record(record))
    if posting.seniority == "reject":
        return None
    target = profile.get("target") or {}
    vault = profile.get("vault") or {}
    role_signals = _profile_role_signals(_as_list(target.get("roles")))
    title_text = match_text(posting.title)
    body_text = match_text(f"{posting.title} {posting.description} {posting.role_family or ''}")
    title_hits = [signal for signal in role_signals if _term_present(signal, title_text)]
    body_hits = [signal for signal in role_signals if _term_present(signal, body_text)]
    if not body_hits:
        return None

    role_score = 25 if len(title_hits) >= 2 else 21 if title_hits else min(18, 10 + len(body_hits) * 3)
    matched_skills = _profile_skill_matches(vault, body_text)
    skill_score = min(30, len(matched_skills) * 6)
    target_locations = _as_list(target.get("locations"))
    if not location_matches_target({
        "location": posting.location, "city_id": posting.city_id, "work_mode": posting.work_mode,
    }, target_locations):
        return None
    location_score = 10 if target_locations else 0
    seniority_score = {"entry": 20, "stretch": 10, "unknown": 6}.get(posting.seniority or "unknown", 6)
    reference = posting.source_published_at or parse_datetime(record.get("first_seen_at")) or utc_now()
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=timezone.utc)
    age_hours = max(0.0, (utc_now() - reference).total_seconds() / 3600)
    freshness_score = 8 if age_hours <= config.preferences.fresh_hours else 4 if age_hours <= config.preferences.fresh_hours * 3 else 0
    trust_score = 2 if posting.source in {"greenhouse", "lever", "ashby", "workday", "career_page", "public_pages"} else 1
    friction_score = 5 if posting.apply_channel in {"web", "email", "message"} and bool(posting.url) else 0
    score = min(100, role_score + skill_score + seniority_score + location_score + freshness_score + trust_score + friction_score)
    blockers = ["Stretch experience requirement; human review required"] if posting.seniority == "stretch" else []
    bucket = "A" if score >= 80 and not blockers else "B" if score >= 65 else "C"
    if score < 55:
        return None
    sections = extract_job_sections(posting)
    role_reason = ", ".join(title_hits or body_hits[:3])
    return {
        "entity_id": entity_id, "company": posting.company, "title": posting.title,
        "location": posting.location, "city_id": posting.city_id, "role_family": posting.role_family,
        "source": posting.source, "score": score, "bucket": bucket, "eligible": True,
        "freshness": "vừa xong" if age_hours < 1 else f"{int(age_hours)} giờ trước",
        "first_seen_at": record.get("first_seen_at"), "url": posting.apply_url or posting.url,
        "work_mode": posting.work_mode, "employment_type": posting.employment_type,
        "apply_channel": posting.apply_channel, "experience_min": posting.experience_min,
        "experience_max": posting.experience_max, "deadline": posting.deadline_at.isoformat() if posting.deadline_at else None,
        "reasons": [f"Role signals: {role_reason} (+{role_score})", *(
            [f"Evidence skills: {', '.join(matched_skills)} (+{skill_score})"] if matched_skills else []
        ), f"Seniority: {posting.seniority or 'unknown'} (+{seniority_score})"],
        "blockers": blockers, "matched_skills": matched_skills,
        "components": {"skills": skill_score, "role": role_score, "seniority": seniority_score,
                       "location": location_score, "freshness": freshness_score + trust_score, "friction": friction_score},
        "description_excerpt": sections["summary"] or plain_text(posting.description)[:520],
        "description_length": sections["description_length"], "jd_sections": sections,
        "status": record.get("status") or "active",
    }


def compute_user_match_scan(config: AppConfig, user_id: str, *, limit: int = 18) -> dict[str, list[dict[str, Any]]]:
    profile = get_member_profile(config, user_id)
    if profile.get("onboarding_status") != "complete":
        raise ValueError("Onboarding must be confirmed before matching")
    candidates: list[dict[str, Any]] = []
    observed: list[dict[str, Any]] = []
    with database(config.database) as connection:
        records = list_jobs(connection, include_closed=False, include_duplicates=False, limit=5000)
        entity_ids = {record["job_key"]: entity_for_job(connection, record["job_key"]) for record in records}
    for record in records:
        entity_id = entity_ids.get(record["job_key"])
        if not entity_id:
            continue
        item = _profile_rank_job(record, entity_id, profile, config)
        if not item:
            continue
        if len(observed) < 12:
            observed.append({**item, "scan_signal": "shortlisted" if item["bucket"] in {"A", "B"} else "low_confidence"})
        if item["bucket"] in {"A", "B"}:
            candidates.append(item)
    candidates.sort(key=lambda item: (-int(item.get("score") or 0), str(item.get("company") or "")))
    candidates = candidates[:limit]
    now = _now()
    with database(config.database) as connection:
        connection.execute("DELETE FROM user_job_matches WHERE user_id=?", (user_id,))
        for job in candidates:
            connection.execute(
                "INSERT INTO user_job_matches(user_id, entity_id, profile_version, score, bucket, reasons_json, computed_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (user_id, job["entity_id"], int(profile.get("profile_version") or 1), job["score"], job["bucket"],
                 json.dumps(job.get("reasons") or [], ensure_ascii=False), now),
            )
    return {"matches": candidates, "observed": observed}


def compute_user_matches(config: AppConfig, user_id: str, *, limit: int = 18) -> list[dict[str, Any]]:
    return compute_user_match_scan(config, user_id, limit=limit)["matches"]


def profile_discovery_sources(config: AppConfig, user_id: str) -> list[SourceConfig]:
    """Create low-rate public searches from a confirmed profile without mutating global config."""
    profile = get_member_profile(config, user_id)
    target = profile.get("target") or {}
    roles = _as_list(target.get("roles"))
    slugs = _profile_role_signals(roles)
    if not slugs:
        return []
    fingerprint = sha256(json.dumps({"roles": roles, "locations": target.get("locations") or []}, sort_keys=True).encode()).hexdigest()[:10]
    target_text = match_text(" ".join(_as_list(target.get("locations"))))
    itviec_locations: list[str] = []
    if any(value in target_text for value in ("ho chi minh", "hcm", "saigon")):
        itviec_locations.append("ho-chi-minh-hcm")
    if any(value in target_text for value in ("da nang", "danang")):
        itviec_locations.append("da-nang-dng")
    if not itviec_locations or "remote" in target_text or "viet nam" in target_text or "vietnam" in target_text:
        itviec_locations.append("")
    generated: list[SourceConfig] = []
    for source in config.sources:
        if not source.enabled or source.kind not in {"itviec", "topdev"}:
            continue
        derived = deepcopy(source)
        derived.board = f"{source.board}-profile-{fingerprint}"
        # A profile-specific discovery run is additive. It must never decide
        # that jobs from the shared board have disappeared.
        derived.policy.authoritative = False
        derived.settings = dict(source.settings)
        if source.kind == "itviec":
            derived.settings["search_urls"] = [
                f"https://itviec.com/it-jobs/{slug}" + (f"/{location}" if location else "")
                for slug in slugs[:6] for location in itviec_locations
            ]
            derived.settings["max_jobs_per_search"] = 20
            derived.settings["max_jobs"] = min(120, max(30, len(derived.settings["search_urls"]) * 12))
        else:
            derived.settings["url_keywords"] = slugs[:12]
            derived.settings["max_jobs"] = 120
        generated.append(derived)
    return generated


def _extract_profile(text: str, *, source_name: str) -> dict[str, Any]:
    compact = re.sub(r"\s+", " ", text).strip()
    target = {"roles": _detect_roles(compact), "locations": _detect_locations(compact), "level": _detect_level(compact)}
    cloud_hints = _llm_profile_hints(_redact_contact(text))
    if cloud_hints:
        for key in REQUIRED_TARGET_FIELDS:
            value = cloud_hints.get(key)
            if key == "roles" and value and not _has_explicit_role_signal(compact):
                continue
            if value and not target.get(key):
                target[key] = value
    identity = _extract_identity(text)
    facts = _facts_from_text(text, source_name)
    skills = sorted({tag for fact in facts for tag in fact.get("tags", [])})[:40]
    summary = compact[:700]
    return {"identity": identity, "target": target, "summary": summary, "skills": skills, "facts": facts, "source_name": source_name}


def _llm_profile_hints(redacted_text: str) -> dict[str, Any] | None:
    """Extract only target preferences; evidence remains verbatim and locally grounded."""
    base_url = os.environ.get("FRESHAPPLY_LLM_BASE_URL", "").rstrip("/")
    api_key = os.environ.get("FRESHAPPLY_LLM_API_KEY", "")
    model = os.environ.get("FRESHAPPLY_LLM_MODEL", "")
    if not (base_url and api_key and model and redacted_text.strip()):
        return None
    schema = {
        "name": "onboarding_target_preferences",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "roles": {"type": "array", "items": {"type": "string"}, "maxItems": 6},
                "locations": {"type": "array", "items": {"type": "string"}, "maxItems": 6},
                "level": {"type": "string"},
            },
            "required": ["roles", "locations", "level"],
            "additionalProperties": False,
        },
    }
    body = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": (
                    "Extract only job-search preferences explicitly stated by the candidate, in Vietnamese or English. "
                    "Never infer a target role from a skill alone. Roles are desired role families; locations include "
                    "remote preference; level is only internship, fresher, junior, or a slash-separated combination. "
                    "Return empty values when absent or ambiguous. Do not rewrite or add facts."
                ),
            },
            {"role": "user", "content": redacted_text[:10000]},
        ],
        "response_format": {"type": "json_schema", "json_schema": schema},
        "temperature": 0,
    }
    for _attempt in range(2):
        try:
            request = UrlRequest(
                f"{base_url}/chat/completions",
                data=json.dumps(body).encode("utf-8"),
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                    "User-Agent": "FreshApply/0.3",
                },
            )
            with urlopen(request, timeout=35) as response:
                payload = json.loads(response.read().decode("utf-8"))
            raw = json.loads(payload["choices"][0]["message"]["content"])
            roles = [item.strip() for item in raw.get("roles", []) if 1 < len(item.strip()) <= 80][:6]
            locations = [item.strip() for item in raw.get("locations", []) if 1 < len(item.strip()) <= 80][:6]
            level = str(raw.get("level") or "").strip().casefold()
            accepted_level = "/".join(
                label for label in ("internship", "fresher", "junior") if label in level
            )
            return {"roles": roles, "locations": locations, "level": accepted_level}
        except (KeyError, TypeError, ValueError, OSError, json.JSONDecodeError):
            continue
    return None


def _extract_identity(text: str) -> dict[str, Any]:
    email = re.search(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", text)
    phone = re.search(r"(?:\+?84|0)[\d\s.-]{8,14}", text)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    name = next((line for line in lines[:5] if 1 < len(line.split()) <= 6 and not re.search(r"[@\d]", line)), "")
    return {key: value for key, value in {"name": name, "email": email.group(0) if email else None, "phone": phone.group(0).strip() if phone else None}.items() if value}


def _detect_roles(text: str) -> list[str]:
    folded = text.casefold()
    rules = [
        (("cybersecurity", "cyber security", "information security", "security operations", "soc", "application security", "appsec", "pentest", "vulnerability research"), "Cybersecurity / SOC / Application Security"),
        (("ai", "machine learning", "ml", "computer vision"), "AI / Machine Learning"),
        (("mlops", "aiops", "devops", "cloud"), "MLOps / AIOps / Cloud"),
        (("python", "backend", "software engineer", "developer"), "Python / Software Engineering"),
    ]
    known = [label for markers, label in rules if any(re.search(rf"\b{re.escape(marker)}\b", folded) for marker in markers)]
    if known:
        return known

    # Onboarding must not be a closed catalogue of careers. When a person
    # explicitly names an unfamiliar discipline, preserve those words as the
    # profile's own discovery and matching signals.
    pattern = re.compile(
        r"(?:seeking|looking\s+for|targeting|applying\s+for|want(?:\s+to)?|"
        r"muốn\s+tìm|muon\s+tim|tìm\s+việc(?:\s+làm)?|tim\s+viec(?:\s+lam)?|"
        r"ứng\s+tuyển|ung\s+tuyen)\s+(?:a|an|the|vị\s+trí|vi\s+tri)?\s*"
        r"([a-zà-ỹ0-9/&+ .-]{3,80}?)(?=\s+(?:internship|intern|fresher|junior|"
        r"entry[- ]level|role|position|job|ở|tại|in|at)\b|[.,;\n]|$)",
        re.I,
    )
    roles: list[str] = []
    for match in pattern.finditer(text):
        phrase = re.sub(r"\s+", " ", match.group(1)).strip(" -.,/")
        if phrase and match_text(phrase) not in {
            "work", "a job", "job", "viec", "viec lam", "intern", "internship",
            "fresher", "junior", "entry level",
        }:
            roles.append(phrase)
    return list(dict.fromkeys(roles))[:3]


def _has_explicit_role_signal(text: str) -> bool:
    """Prevent a cloud hint from turning a generic project into a desired role."""
    folded = match_text(text)
    return bool(re.search(
        r"\b(?:ai|ml|machine learning|computer vision|data|software|python|backend|frontend|"
        r"developer|engineer|devops|mlops|aiops|cloud|qa|tester|designer|analyst|"
        r"cybersecurity|security|soc|appsec|pentest|accountant|marketing|sales|hr)\b",
        folded,
    ))


def _detect_locations(text: str) -> list[str]:
    folded = text.casefold()
    target_sentences = [
        sentence for sentence in re.split(r"(?<=[.!?])\s+|[\r\n]+", folded)
        if re.search(
            r"\b(?:seeking|looking for|prefer(?:red)?|target(?:ing)?|open to|based in|"
            r"muốn tìm|muon tim|tìm việc|tim viec|muốn làm|muon lam|làm việc|lam viec|ưu tiên|uu tien)\b",
            sentence,
        )
    ]
    if not target_sentences:
        # A clarification answer is often just “Da Nang or remote Vietnam”.
        # Accept that compact explicit answer, while not turning a long CV's
        # education/event history into a location preference.
        compact = folded.strip()
        history_markers = ("university", "education", "event", "conference", "joined", "202", "năm ")
        if len(compact) <= 160 and not any(marker in compact for marker in history_markers):
            target_sentences = [compact]
        else:
            return []
    target_text = " ".join(target_sentences)
    locations: list[str] = []
    for markers, label in [
        (("đà nẵng", "da nang", "danang"), "Đà Nẵng"),
        (("hồ chí minh", "ho chi minh", "hcm", "saigon", "sài gòn"), "Hồ Chí Minh"),
        (("remote", "từ xa"), "Remote Việt Nam"),
        (("hà nội", "ha noi", "hanoi"), "Hà Nội"),
    ]:
        if any(marker in target_text for marker in markers):
            locations.append(label)
    return locations


def _detect_level(text: str) -> str:
    folded = text.casefold()
    matches = [label for markers, label in [
        (("intern", "internship", "thực tập"), "internship"),
        (("fresher", "graduate", "new grad", "mới tốt nghiệp"), "fresher"),
        (("junior", "entry level", "entry-level"), "junior"),
    ] if any(marker in folded for marker in markers)]
    return "/".join(matches)


def _facts_from_text(text: str, source_name: str) -> list[dict[str, Any]]:
    redacted = _redact_contact(text)
    chunks = [re.sub(r"\s+", " ", value).strip(" •-\t") for value in re.split(r"[\r\n]+|(?<=[.!?])\s+", redacted)]
    chunks = [chunk for chunk in chunks if 24 <= len(chunk) <= 700]
    facts: list[dict[str, Any]] = []
    for index, chunk in enumerate(chunks[:24], start=1):
        tags = sorted({token.casefold() for token in re.findall(
            r"\b(?:Python|FastAPI|Flask|AWS|Docker|Kubernetes|TensorFlow|PyTorch|OpenCV|MLOps|AIOps|DevOps|"
            r"Java|C\+\+|ReactJS|PostgreSQL|MySQL|TensorRT|FAISS|Cybersecurity|Cyber Security|SOC|SIEM|"
            r"Wazuh|Splunk|pfSense|Suricata|Snort|SQLi|IDOR|AppSec|Application Security|Penetration Testing|"
            r"Linux|Windows|TCP/IP|DNS|DHCP|VPN|LLM)\b",
            chunk, re.I,
        )})
        facts.append({
            "id": f"onboarding-{index:02d}-{sha256(chunk.encode('utf-8')).hexdigest()[:6]}",
            "section": _guess_section(chunk), "heading": None, "text": chunk, "tags": tags,
            "strength": "user_supplied", "provenance": {"source": source_name, "chunk": index},
        })
    return facts


def _guess_section(text: str) -> str:
    folded = text.casefold()
    if any(marker in folded for marker in ("university", "bachelor", "gpa", "scholarship", "đại học")):
        return "Education"
    if any(marker in folded for marker in ("project", "built", "developed", "hackathon", "dự án")):
        return "Projects"
    if any(marker in folded for marker in ("intern", "engineer", "worked", "experience", "kinh nghiệm")):
        return "Experience"
    return "Profile"


def _validate_upload(filename: str, content_type: str, content: bytes) -> None:
    if len(content) > MAX_CV_BYTES:
        raise ValueError("CV vượt quá giới hạn 10 MB")
    extension = ALLOWED_MIME.get(content_type)
    if not extension or not filename.casefold().endswith(extension):
        raise ValueError("FreshApply chỉ nhận PDF hoặc DOCX")
    if extension == ".pdf" and not content.startswith(b"%PDF-"):
        raise ValueError("File không phải PDF hợp lệ")
    if extension == ".docx" and not content.startswith(b"PK\x03\x04"):
        raise ValueError("File không phải DOCX hợp lệ")


def _extract_document_text(content: bytes, extension: str) -> str:
    if extension == ".pdf":
        reader = PdfReader(io.BytesIO(content))
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    document = Document(io.BytesIO(content))
    parts = [paragraph.text for paragraph in document.paragraphs]
    for table in document.tables:
        parts.extend(" | ".join(cell.text for cell in row.cells) for row in table.rows)
    return "\n".join(parts)


def _redact_contact(text: str) -> str:
    text = re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", "[email kept private]", text)
    return re.sub(r"(?:\+?84|0)[\d\s.-]{8,14}", "[phone kept private]", text)


def _missing_fields(target: dict[str, Any]) -> list[str]:
    return [field for field in REQUIRED_TARGET_FIELDS if not target.get(field)]


def _as_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return [item.strip() for item in re.split(r"[,;\n]", str(value or "")) if item.strip()]


def _replace_facts(connection, user_id: str, facts: list[dict[str, Any]], now: str) -> None:
    connection.execute("DELETE FROM career_facts WHERE user_id=?", (user_id,))
    for index, fact in enumerate(_dedupe_facts(facts)):
        evidence_id = str(fact.get("id") or f"fact-{index + 1}")
        connection.execute(
            "INSERT INTO career_facts(user_id, evidence_id, section, heading, fact_text, tags_json, provenance_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id, evidence_id, str(fact.get("section") or "Profile"), fact.get("heading"), str(fact.get("text") or ""),
             json.dumps(fact.get("tags") or [], ensure_ascii=False), json.dumps(fact.get("provenance") or {}, ensure_ascii=False), now, now),
        )


def _dedupe_facts(facts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    result: list[dict[str, Any]] = []
    for fact in facts:
        key = re.sub(r"\W+", "", str(fact.get("text") or "").casefold())
        if not key or key in seen:
            continue
        seen.add(key)
        result.append(fact)
    return result


def _safe_segment(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "_", value)[:80]


def _profile_row(row) -> dict[str, Any]:
    result = dict(row)
    result["target"] = json.loads(result.pop("target_json") or "{}")
    result["vault"] = json.loads(result.pop("vault_json") or "{}")
    return result
