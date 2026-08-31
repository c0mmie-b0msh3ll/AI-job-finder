from __future__ import annotations

from datetime import datetime
from hashlib import sha256
import json
import os
from typing import Any
from urllib.request import Request, urlopen

from .config import AppConfig, load_vault
from .normalization import match_text
from .resume import NUMBERS, choose_profile, select_profile_facts
from .storage import database, get_entity, posting_from_record


_FIT_CACHE: dict[str, dict[str, Any]] = {}


def vault_fingerprint(vault: dict[str, Any]) -> str:
    return sha256(json.dumps(
        {"facts": vault.get("facts", []), "skills": vault.get("skills", [])},
        sort_keys=True, ensure_ascii=False, default=str,
    ).encode("utf-8")).hexdigest()


def _fit_context(config: AppConfig, entity_id: str, vault: dict[str, Any]) -> tuple[dict[str, Any], str, str, str]:
    with database(config.database) as connection:
        record = get_entity(connection, entity_id)
        match = connection.execute(
            "SELECT components_json, reasons_json, skills_json, blockers_json FROM job_matches WHERE entity_id = ?",
            (entity_id,),
        ).fetchone()
    if not record:
        raise ValueError(f"Unknown entity: {entity_id}")
    job = posting_from_record(record)
    selected = select_profile_facts(job, vault, choose_profile(job))
    matched_skills = json.loads(match["skills_json"]) if match else []
    requested = {match_text(value) for value in matched_skills}
    skill_facts = [
        fact for fact in vault.get("facts", [])
        if fact.get("section") == "Skills"
        and any(match_text(str(tag)) in requested for tag in fact.get("tags", []))
    ]
    evidence = _unique_facts([*selected, *skill_facts])[:14]
    model = os.environ.get("FRESHAPPLY_LLM_MODEL", "")
    vault_hash = vault_fingerprint(vault)
    input_hash = sha256(json.dumps({
        "content": record.get("content_hash"), "facts": evidence, "model": model,
    }, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()
    context = {
        "entity_id": entity_id,
        "job": {
            "company": job.company,
            "title": job.title,
            "location": job.location,
            "description": job.description[:14000],
        },
        "score": {
            "components": json.loads(match["components_json"]) if match else {},
            "reasons": json.loads(match["reasons_json"]) if match else [],
            "matched_skills": matched_skills,
            "blockers": json.loads(match["blockers_json"]) if match else [],
        },
        "evidence": [
            {"id": fact["id"], "heading": fact.get("heading"), "text": fact["text"], "tags": fact.get("tags", [])}
            for fact in evidence
        ],
    }
    return context, input_hash, str(record.get("content_hash") or ""), vault_hash


def explain_fit_batch(
    config: AppConfig,
    entity_ids: list[str],
    *,
    user_id: str = "local-nam",
    vault_override: dict[str, Any] | None = None,
    generate_missing: bool = True,
) -> dict[str, dict[str, Any]]:
    """Generate several grounded explanations in one model request and persist them."""
    vault = vault_override or load_vault(config.career_vault)
    unique_ids = list(dict.fromkeys(entity_ids))[:12]
    prepared: dict[str, tuple[dict[str, Any], str, str, str]] = {
        entity_id: _fit_context(config, entity_id, vault) for entity_id in unique_ids
    }
    output: dict[str, dict[str, Any]] = {}
    missing: list[dict[str, Any]] = []
    llm_ready = _llm_configured()
    with database(config.database) as connection:
        cached_rows = {
            row["entity_id"]: row for row in connection.execute(
                "SELECT entity_id, input_hash, explanation_json FROM fit_explanations "
                f"WHERE user_id = ? AND entity_id IN ({','.join('?' for _ in unique_ids)})",
                (user_id, *unique_ids),
            ).fetchall()
        } if unique_ids else {}
    for entity_id, (context, input_hash, _job_hash, _vault_hash) in prepared.items():
        memory = _FIT_CACHE.get(f"{user_id}:{input_hash}")
        row = cached_rows.get(entity_id)
        if memory and (memory.get("provider") == "groq" or not llm_ready):
            output[entity_id] = memory
        elif row and row["input_hash"] == input_hash:
            try:
                cached = json.loads(row["explanation_json"])
                if llm_ready and cached.get("provider") != "groq":
                    missing.append(context)
                    continue
                output[entity_id] = cached
                _FIT_CACHE[f"{user_id}:{input_hash}"] = cached
            except (TypeError, json.JSONDecodeError):
                missing.append(context)
        else:
            missing.append(context)
    if not generate_missing or not missing:
        return output

    proposed = _groq_explanations(missing)
    now = datetime.now().astimezone().isoformat()
    rows = []
    for context in missing:
        entity_id = context["entity_id"]
        candidate = proposed.get(entity_id)
        validated = _validate_explanation(candidate, context) if candidate else None
        if validated is None and llm_ready:
            corrective = _groq_explanation(context, corrective=bool(candidate))
            validated = _validate_explanation(corrective, context) if corrective else None
        explanation = validated or _fallback_explanation(context)
        output[entity_id] = explanation
        _context, input_hash, job_hash, vault_hash = prepared[entity_id]
        _FIT_CACHE[f"{user_id}:{input_hash}"] = explanation
        rows.append((
            user_id, entity_id, input_hash, job_hash, vault_hash,
            str(explanation.get("model") or ""), str(explanation.get("provider") or "local_fallback"),
            json.dumps(explanation, ensure_ascii=False), now, now,
        ))
    with database(config.database) as connection:
        connection.executemany(
            """
            INSERT INTO fit_explanations(
                user_id, entity_id, input_hash, job_content_hash, vault_hash, model,
                provider, explanation_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, entity_id) DO UPDATE SET
                input_hash=excluded.input_hash, job_content_hash=excluded.job_content_hash,
                vault_hash=excluded.vault_hash, model=excluded.model, provider=excluded.provider,
                explanation_json=excluded.explanation_json, updated_at=excluded.updated_at
            """,
            rows,
        )
    return output


def explain_fit(
    config: AppConfig,
    entity_id: str,
    *,
    user_id: str = "local-nam",
    vault_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return explain_fit_batch(
        config, [entity_id], user_id=user_id, vault_override=vault_override
    )[entity_id]


def _groq_explanations(contexts: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    base_url = os.environ.get("FRESHAPPLY_LLM_BASE_URL", "").rstrip("/")
    api_key = os.environ.get("FRESHAPPLY_LLM_API_KEY", "")
    model = os.environ.get("FRESHAPPLY_LLM_MODEL", "")
    if not (base_url and api_key and model and contexts):
        return {}
    # Groq's strict constrained decoder is reliable for this nested schema in
    # small batches. Keep two jobs per request: this still halves request count
    # versus per-card generation while avoiding whole-batch fallback.
    if len(contexts) > 2:
        combined: dict[str, dict[str, Any]] = {}
        for offset in range(0, len(contexts), 2):
            combined.update(_groq_explanations(contexts[offset:offset + 2]))
        return combined
    point_schema = {
        "type": "object",
        "properties": {
            "evidence_id": {"type": "string"},
            "explanation": {"type": "string"},
        },
        "required": ["evidence_id", "explanation"],
        "additionalProperties": False,
    }
    schema = {
        "name": "grounded_job_fit_batch",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "explanations": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "entity_id": {"type": "string"},
                            "summary": {"type": "string"},
                            "evidence_points": {"type": "array", "items": point_schema},
                            "caution": {"type": "string"},
                        },
                        "required": ["entity_id", "summary", "evidence_points", "caution"],
                        "additionalProperties": False,
                    },
                }
            },
            "required": ["explanations"],
            "additionalProperties": False,
        },
    }
    body = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": (
                    "Bạn là career analyst cho ứng viên fresher Việt Nam. Trả đúng một explanation cho mỗi entity_id. "
                    "Viết tiếng Việt cụ thể, súc tích và chỉ dùng JD, score, evidence được cung cấp. Không suy diễn. "
                    "Summary 2-3 câu; evidence_points 2-3 điểm và mỗi điểm cite đúng evidence_id; caution nêu khoảng trống thật."
                ),
            },
            {"role": "user", "content": json.dumps({"jobs": contexts}, ensure_ascii=False)},
        ],
        "response_format": {"type": "json_schema", "json_schema": schema},
        "temperature": 0.1,
        "reasoning_effort": "low",
    }
    try:
        request = Request(
            f"{base_url}/chat/completions", data=json.dumps(body).encode("utf-8"),
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json", "User-Agent": "FreshApply/0.2"},
        )
        with urlopen(request, timeout=55) as response:
            payload = json.loads(response.read().decode("utf-8"))
        values = json.loads(payload["choices"][0]["message"]["content"])["explanations"]
        generated = {
            str(item.get("entity_id")): {**item, "provider": "groq", "model": model}
            for item in values if item.get("entity_id")
        }
        if len(contexts) == 2 and len(generated) < 2:
            for context in contexts:
                if context["entity_id"] not in generated:
                    generated.update(_groq_explanations([context]))
        return generated
    except (KeyError, TypeError, ValueError, OSError, json.JSONDecodeError):
        if len(contexts) == 2:
            recovered: dict[str, dict[str, Any]] = {}
            for context in contexts:
                recovered.update(_groq_explanations([context]))
            return recovered
        return {}


def _llm_configured() -> bool:
    return bool(
        os.environ.get("FRESHAPPLY_LLM_BASE_URL")
        and os.environ.get("FRESHAPPLY_LLM_API_KEY")
        and os.environ.get("FRESHAPPLY_LLM_MODEL")
    )


def _groq_explanation(context: dict[str, Any], *, corrective: bool = False) -> dict[str, Any] | None:
    base_url = os.environ.get("FRESHAPPLY_LLM_BASE_URL", "").rstrip("/")
    api_key = os.environ.get("FRESHAPPLY_LLM_API_KEY", "")
    model = os.environ.get("FRESHAPPLY_LLM_MODEL", "")
    if not (base_url and api_key and model):
        return None
    schema = {
        "name": "grounded_job_fit",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "summary": {"type": "string"},
                "evidence_points": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "evidence_id": {"type": "string"},
                            "explanation": {"type": "string"},
                        },
                        "required": ["evidence_id", "explanation"],
                        "additionalProperties": False,
                    },
                },
                "caution": {"type": "string"},
            },
            "required": ["summary", "evidence_points", "caution"],
            "additionalProperties": False,
        },
    }
    body = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": (
                    "Bạn là career analyst cho ứng viên fresher Việt Nam. Viết tiếng Việt tự nhiên, cụ thể và súc tích. "
                    "Chỉ dùng JD, score và evidence được cung cấp. Không suy diễn kỹ năng, kinh nghiệm, số liệu hoặc thành tích. "
                    "Summary gồm 2-3 câu. Evidence_points gồm 2-3 điểm, mỗi điểm phải trích đúng một evidence_id. "
                    "Trong từng evidence_point, chỉ được nhắc skill hoặc kết quả xuất hiện trực tiếp trong text/tags của chính evidence_id đó; "
                    "skill nằm trong fact skills-* phải cite fact skills-* tương ứng, không được gán sang project. "
                    "Caution nêu khoảng trống thật; nếu không có blocker thì nói rõ điều nên xác nhận khi ứng tuyển."
                    + (" Lần trước evidence mapping chưa đủ chặt; hãy kiểm tra lại từng skill theo đúng evidence_id." if corrective else "")
                ),
            },
            {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
        ],
        "response_format": {"type": "json_schema", "json_schema": schema},
        "temperature": 0.1,
        "reasoning_effort": "low",
    }
    try:
        request = Request(
            f"{base_url}/chat/completions",
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {api_key}", "Content-Type": "application/json",
                "User-Agent": "FreshApply/0.2",
            },
        )
        with urlopen(request, timeout=35) as response:
            payload = json.loads(response.read().decode("utf-8"))
        content = payload["choices"][0]["message"]["content"]
        return {**json.loads(content), "provider": "groq", "model": model}
    except (KeyError, TypeError, ValueError, OSError, json.JSONDecodeError):
        return None


def _validate_explanation(result: dict[str, Any] | None, context: dict[str, Any]) -> dict[str, Any] | None:
    if not result:
        return None
    source = json.dumps(context, ensure_ascii=False)
    evidence_by_id = {item["id"]: item for item in context["evidence"]}
    evidence_ids = set(evidence_by_id)
    summary = str(result.get("summary") or "").strip()
    caution = str(result.get("caution") or "").strip()
    points = []
    for item in result.get("evidence_points") or []:
        evidence_id = str(item.get("evidence_id") or "")
        explanation = str(item.get("explanation") or "").strip()
        if evidence_id not in evidence_ids or not explanation:
            continue
        evidence_source = json.dumps(evidence_by_id[evidence_id], ensure_ascii=False)
        if not set(NUMBERS.findall(explanation)).issubset(set(NUMBERS.findall(evidence_source))):
            continue
        misplaced_skill = any(
            match_text(skill) in match_text(explanation) and match_text(skill) not in match_text(evidence_source)
            for skill in context["score"]["matched_skills"]
        )
        if not misplaced_skill:
            points.append({"evidence_id": evidence_id, "explanation": explanation})
        if len(points) == 3:
            break
    combined = " ".join([summary, caution, *(item["explanation"] for item in points)])
    if len(summary) < 60 or not points or len(caution) < 20:
        return None
    if not set(NUMBERS.findall(combined)).issubset(set(NUMBERS.findall(source))):
        return None
    return {
        "summary": summary[:700], "evidence_points": points, "caution": caution[:350],
        "provider": result.get("provider") or "groq", "model": result.get("model"),
    }


def _fallback_explanation(context: dict[str, Any]) -> dict[str, Any]:
    job = context["job"]
    skills = context["score"]["matched_skills"][:6]
    blockers = context["score"]["blockers"]
    evidence = context["evidence"][:3]
    skill_copy = ", ".join(skills) if skills else "nền tảng AI và software engineering"
    return {
        "summary": (
            f"{job['title']} tại {job['company']} phù hợp với hồ sơ của Nam nhờ nhóm kỹ năng đã xác thực gồm {skill_copy}. "
            "Seniority, hướng công việc và bằng chứng dự án hiện có đều gần với phạm vi của một vị trí đầu sự nghiệp."
        ),
        "evidence_points": [
            {"evidence_id": item["id"], "explanation": str(item["text"])} for item in evidence
        ],
        "caution": blockers[0] if blockers else "Cần xác nhận lại phạm vi công việc thực tế và kỳ vọng chuyển đổi sau kỳ internship.",
        "provider": "local_fallback", "model": None,
    }


def _unique_facts(facts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    seen: set[str] = set()
    for fact in facts:
        evidence_id = str(fact.get("id") or "")
        if evidence_id and evidence_id not in seen:
            output.append(fact)
            seen.add(evidence_id)
    return output
