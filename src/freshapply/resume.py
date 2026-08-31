from __future__ import annotations

from datetime import datetime
from hashlib import sha256
from html import escape, unescape
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any
from urllib.request import Request, urlopen
from uuid import uuid4

from pypdf import PdfReader

from .config import AppConfig, load_vault
from .models import JobPosting, utc_now
from .normalization import hydrate_posting, match_text
from .packets import select_facts
from .storage import (
    database,
    get_entity,
    get_resume_artifact,
    posting_from_record,
    save_resume_artifact,
)


PROFILE_FACTS = {
    "AI_ML_EDGE": {
        "edu-ai-major", "project-fairy-tale", "project-face-attendance",
        "project-hbv", "intern-award", "intern-aiops", "intern-aws",
    },
    "AIOPS_CLOUD": {
        "intern-aiops", "intern-aws", "intern-observability",
        "intern-platform-exposure", "intern-award", "edu-ai-major",
    },
    "PYTHON_SWE": {
        "project-hbv", "project-fairy-tale", "edu-ai-major",
        "intern-platform-exposure", "intern-award",
    },
}
COMMON_REQUIREMENTS = {
    "python", "pytorch", "tensorflow", "opencv", "scikit learn", "keras",
    "docker", "kubernetes", "terraform", "aws", "azure", "gcp", "sql",
    "postgresql", "mysql", "fastapi", "flask", "react", "linux", "git",
    "mlops", "aiops", "devops", "computer vision", "machine learning",
    "deep learning", "english", "c++", "java", "data structures", "tensorrt",
    "onnx", "faiss", "prometheus", "grafana", "opentelemetry",
}
NUMBERS = re.compile(r"\b\d+(?:[.,]\d+)?%?\b")
NAMED_TERMS = re.compile(r"\b(?:[A-Z]{2,}[A-Za-z0-9.+#-]*|[A-Z][a-z]+(?:\s+[A-Z][a-z]+)+)\b")


class EvidenceError(ValueError):
    pass


def choose_profile(job: JobPosting) -> str:
    job = hydrate_posting(job)
    return job.role_family or "PYTHON_SWE"


def validate_vault(vault: dict[str, Any]) -> dict[str, dict[str, Any]]:
    facts = vault.get("facts") or []
    by_id: dict[str, dict[str, Any]] = {}
    for fact in facts:
        evidence_id = str(fact.get("id") or "").strip()
        if not evidence_id:
            raise EvidenceError("Every career-vault fact must have an evidence ID")
        if evidence_id in by_id:
            raise EvidenceError(f"Duplicate evidence ID: {evidence_id}")
        if not str(fact.get("text") or "").strip():
            raise EvidenceError(f"Evidence fact has no text: {evidence_id}")
        by_id[evidence_id] = fact
    return by_id


def evidence_matrix(job: JobPosting, vault: dict[str, Any]) -> dict[str, list[str]]:
    job_text = match_text(f"{job.title} {job.description}")
    evidence_text = match_text(" ".join(str(fact.get("text", "")) for fact in vault.get("facts", [])))
    requested = sorted(term for term in COMMON_REQUIREMENTS if term in job_text)
    matched = [term for term in requested if term in evidence_text or _skill_in_vault(term, vault)]
    missing = [term for term in requested if term not in matched]
    do_not_claim = list(missing)
    if job.experience_min is not None:
        marker = f"{job.experience_min:g}+ years experience"
        (matched if job.experience_min <= 1 else missing).append(marker)
        if job.experience_min > 1:
            do_not_claim.append(marker)
    return {"matched": matched, "missing": missing, "do_not_claim": do_not_claim}


def extract_job_requirements(job: JobPosting) -> dict[str, list[str]]:
    text = match_text(job.description)
    must_have = sorted(term for term in COMMON_REQUIREMENTS if term in text)
    for marker in ("final year", "fresh graduate", "bachelor degree", "internship"):
        if marker in text:
            must_have.append(marker)
    if job.experience_min is not None:
        must_have.append(f"{job.experience_min:g}-{job.experience_max or job.experience_min:g} years experience")
    nice_to_have = []
    for sentence in re.split(r"[.\n]+", job.description):
        if re.search(r"\b(?:nice to have|preferred|bonus|advantage)\b", sentence, re.I):
            nice_to_have.append(sentence.strip())
    application = [
        marker for marker in ("resume", "cv", "cover letter", "portfolio", "transcript", "email", "github")
        if marker in text
    ]
    return {"must_have": must_have, "nice_to_have": nice_to_have, "application": application}


def extract_job_sections(job: JobPosting) -> dict[str, Any]:
    """Turn a public JD into compact, source-grounded UI sections.

    ATS feeds often return rich HTML. We preserve list boundaries here instead
    of sending a wall of markup to the browser or inventing a summary with AI.
    """
    source = job.description or ""
    text = re.sub(r"(?i)<\s*br\s*/?\s*>", "\n", source)
    text = re.sub(r"(?i)</\s*(?:p|li|ul|ol|h[1-6]|div|section)\s*>", "\n", text)
    text = re.sub(r"(?i)<\s*li(?:\s[^>]*)?>", "• ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = unescape(text).replace("\xa0", " ")
    lines = [re.sub(r"\s+", " ", line).strip(" •\t") for line in text.splitlines()]
    lines = [line for line in lines if len(line) > 2]
    if len(lines) <= 2:
        lines = [
            part.strip() for part in re.split(r"(?<=[.!?])\s+", re.sub(r"\s+", " ", text).strip())
            if len(part.strip()) > 2
        ]

    sections: dict[str, list[str]] = {
        "summary": [], "responsibilities": [], "requirements": [],
        "preferred": [], "benefits": [],
    }
    current = "summary"
    heading_patterns = (
        ("preferred", r"\b(?:preferred|nice to have|bonus|advantage|good to have)\b"),
        ("requirements", r"\b(?:requirements?|qualifications?|what you(?:'|’)ll need|who you are)\b"),
        ("responsibilities", r"\b(?:job description|responsibilities|what you(?:'|’)ll do|the role|your impact)\b"),
        ("benefits", r"\b(?:benefits?|what we offer|perks|why join)\b"),
    )
    seen: set[str] = set()
    for raw_line in lines:
        normalized = match_text(raw_line.rstrip(":"))
        is_heading = len(raw_line) <= 80 and (
            raw_line.rstrip().endswith(":") or len(normalized.split()) <= 7
        )
        matched_heading = None
        if is_heading:
            matched_heading = next(
                (section for section, pattern in heading_patterns if re.search(pattern, normalized, re.I)), None
            )
        if matched_heading:
            current = matched_heading
            continue
        key = match_text(raw_line)
        if key in seen:
            continue
        seen.add(key)
        if len(raw_line) <= 360:
            sections[current].append(raw_line)

    if not sections["responsibilities"]:
        sections["responsibilities"] = sections["summary"][1:5]
    description_text = re.sub(r"\s+", " ", text).strip()
    summary = " ".join(sections["summary"][:2]).strip() or description_text[:520]
    structured = extract_job_requirements(job)
    return {
        "summary": summary[:520],
        "responsibilities": sections["responsibilities"][:5],
        "requirements": sections["requirements"][:7],
        "preferred": sections["preferred"][:4],
        "benefits": sections["benefits"][:3],
        "must_have_tags": structured["must_have"][:12],
        "application": structured["application"][:8],
        "description_length": len(description_text),
    }


def _skill_in_vault(term: str, vault: dict[str, Any]) -> bool:
    normalized = match_text(term)
    return any(normalized == match_text(str(skill)) for skill in vault.get("skills", []))


def select_profile_facts(job: JobPosting, vault: dict[str, Any], profile: str) -> list[dict[str, Any]]:
    allowed = PROFILE_FACTS[profile]
    ranked = select_facts(job, vault, limit=20)
    selected = [fact for fact in ranked if fact.get("id") in allowed]
    if not selected:
        selected = ranked[:7] or list(vault.get("facts", []))[:7]
    selected = selected[:7]
    if profile == "AI_ML_EDGE":
        edge = [fact for fact in selected if fact.get("id") == "project-face-attendance"]
        selected = [fact for fact in selected if fact.get("id") != "project-face-attendance"]
        if edge:
            selected.append(edge[0])
    return selected


def _llm_rewrites(job: JobPosting, facts: list[dict[str, Any]], matrix: dict) -> list[dict]:
    base_url = os.environ.get("FRESHAPPLY_LLM_BASE_URL", "").rstrip("/")
    api_key = os.environ.get("FRESHAPPLY_LLM_API_KEY", "")
    model = os.environ.get("FRESHAPPLY_LLM_MODEL", "")
    if not (base_url and api_key and model):
        return []
    schema = {
        "name": "grounded_resume_rewrites",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "rewrites": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "fact_id": {"type": "string"},
                            "text": {"type": "string"},
                            "evidence_ids": {"type": "array", "items": {"type": "string"}},
                        },
                        "required": ["fact_id", "text", "evidence_ids"],
                        "additionalProperties": False,
                    },
                }
            },
            "required": ["rewrites"],
            "additionalProperties": False,
        },
    }
    candidate_payload = {
        "job": {"title": job.title, "description": job.description, "location": job.location},
        "evidence": [
            {"id": fact["id"], "text": fact["text"], "tags": fact.get("tags", [])}
            for fact in facts
        ],
        "do_not_claim": matrix["do_not_claim"],
    }
    prompt = (
        "Propose only minimal English rewrites. Each sentence must be fully supported by the cited "
        "evidence_ids. Do not add skills, numbers, employers, dates, or achievements. "
        + json.dumps(candidate_payload, ensure_ascii=False)
    )
    body = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "response_format": {"type": "json_schema", "json_schema": schema},
        "temperature": 0,
    }
    for _attempt in range(2):
        try:
            request = Request(
                f"{base_url}/chat/completions",
                data=json.dumps(body).encode("utf-8"),
                headers={
                    "Authorization": f"Bearer {api_key}", "Content-Type": "application/json",
                    "User-Agent": "FreshApply/0.2",
                },
            )
            with urlopen(request, timeout=45) as response:
                payload = json.loads(response.read().decode("utf-8"))
            content = payload["choices"][0]["message"]["content"]
            return json.loads(content)["rewrites"]
        except (KeyError, TypeError, ValueError, OSError, json.JSONDecodeError):
            continue
    return []


def validate_rewrites(
    rewrites: list[dict], selected: list[dict[str, Any]], vault: dict[str, Any]
) -> list[dict]:
    by_id = {fact["id"]: fact for fact in selected}
    accepted: list[dict] = []
    for rewrite in rewrites:
        fact_id = str(rewrite.get("fact_id") or "")
        evidence_ids = [str(value) for value in rewrite.get("evidence_ids") or []]
        text = str(rewrite.get("text") or "").strip()
        if fact_id not in by_id or not evidence_ids or any(value not in by_id for value in evidence_ids):
            continue
        source = " ".join(str(by_id[value]["text"]) for value in evidence_ids)
        if not set(NUMBERS.findall(text)).issubset(set(NUMBERS.findall(source))):
            continue
        source_named = {match_text(value) for value in NAMED_TERMS.findall(source)}
        introduced_named = {
            value for value in NAMED_TERMS.findall(text)
            if match_text(value) not in source_named and value.casefold() not in {"built", "developed", "designed", "implemented"}
        }
        if introduced_named:
            continue
        introduced_skills = [
            str(skill) for skill in vault.get("skills", [])
            if match_text(str(skill)) in match_text(text) and match_text(str(skill)) not in match_text(source)
        ]
        if introduced_skills:
            continue
        accepted.append({"fact_id": fact_id, "text": text, "evidence_ids": evidence_ids})
    return accepted


def prepare_resume(
    config: AppConfig,
    entity_id: str,
    *,
    use_llm: bool = True,
    vault_override: dict[str, Any] | None = None,
    user_id: str | None = None,
) -> dict:
    vault = vault_override or load_vault(config.career_vault)
    validate_vault(vault)
    with database(config.database) as connection:
        record = get_entity(connection, entity_id)
    if not record:
        raise ValueError(f"Unknown entity: {entity_id}")
    job = posting_from_record(record)
    profile = choose_profile(job)
    selected = select_profile_facts(job, vault, profile)
    matrix = evidence_matrix(job, vault)
    requirements = extract_job_requirements(job)
    unsupported_selected = [
        skill for skill in matrix["matched"]
        if not _skill_evidence_ids(skill, selected, vault)
    ]
    if unsupported_selected:
        matrix["matched"] = [skill for skill in matrix["matched"] if skill not in unsupported_selected]
        matrix["missing"].extend(skill for skill in unsupported_selected if skill not in matrix["missing"])
        matrix["do_not_claim"].extend(skill for skill in unsupported_selected if skill not in matrix["do_not_claim"])
    proposed = validate_rewrites(_llm_rewrites(job, selected, matrix), selected, vault) if use_llm else []
    artifact_id = f"res_{uuid4().hex[:20]}"
    owner_folder = re.sub(r"[^A-Za-z0-9_-]+", "_", user_id or "local")
    output = config.output_directory.parent / "resumes" / owner_folder / artifact_id
    output.mkdir(parents=True, exist_ok=True)
    manifest = {
        "version": 2,
        "artifact_id": artifact_id,
        "user_id": user_id,
        "entity_id": entity_id,
        "profile": profile,
        "job": {"company": job.company, "title": job.title, "url": job.url},
        "summary": str(vault.get("summary") or ""),
        "claim_evidence": {
            "summary": [fact["id"] for fact in selected],
            "skills": {
                skill: _skill_evidence_ids(skill, selected, vault)
                for skill in matrix["matched"]
            },
        },
        "matrix": matrix,
        "requirements": requirements,
        "facts": selected,
        "proposed_rewrites": proposed,
        "accepted_rewrites": [],
        "rejected_rewrites": [],
        "status": "ready_for_review",
    }
    manifest_path = output / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    review_path = output / "review.html"
    review_path.write_text(_review_html(manifest), encoding="utf-8")
    outreach_path = output / "outreach.md"
    outreach_path.write_text(_outreach(job, vault, selected), encoding="utf-8")
    with database(config.database) as connection:
        save_resume_artifact(
            connection,
            artifact_id=artifact_id,
            entity_id=entity_id,
            profile=profile,
            status="ready_for_review",
            evidence_ids=[fact["id"] for fact in selected],
            manifest_path=str(manifest_path),
            html_path=str(review_path),
            observed_at=utc_now(),
            user_id=user_id,
        )
    return {
        "artifact_id": artifact_id, "profile": profile, "manifest": str(manifest_path),
        "review": str(review_path), "outreach": str(outreach_path), "matrix": matrix,
        "facts": selected, "proposed_rewrites": proposed,
    }


def _skill_evidence_ids(skill: str, selected: list[dict], vault: dict) -> list[str]:
    direct = [
        fact["id"] for fact in selected
        if match_text(skill) in match_text(f"{fact.get('text', '')} {' '.join(fact.get('tags', []))}")
    ]
    if direct:
        return direct
    vault_direct = [
        fact["id"] for fact in vault.get("facts", [])
        if match_text(skill) in match_text(f"{fact.get('text', '')} {' '.join(fact.get('tags', []))}")
    ]
    if vault_direct:
        return vault_direct[:3]
    for group, detail in (vault.get("skill_evidence") or {}).items():
        if match_text(skill) in match_text(group) or match_text(group) in match_text(skill):
            known = {fact["id"] for fact in vault.get("facts", [])}
            return [value for value in detail.get("evidence_ids", []) if value in known]
    return []


def _review_html(manifest: dict) -> str:
    rows = []
    rewrites = {item["fact_id"]: item for item in manifest["proposed_rewrites"]}
    for fact in manifest["facts"]:
        proposed = rewrites.get(fact["id"])
        rows.append(
            f"<article><h3>{escape(fact['id'])}</h3><p><b>Approved evidence:</b> {escape(fact['text'])}</p>"
            + (f"<p><b>Proposed:</b> {escape(proposed['text'])}</p>" if proposed else "<p>No rewrite; use approved fact.</p>")
            + "</article>"
        )
    return "<!doctype html><meta charset=utf-8><title>Resume review</title><style>body{font:15px Arial;max-width:900px;margin:32px auto}article{border-bottom:1px solid #ddd;padding:12px}</style>" + "".join(rows)


def _outreach(job: JobPosting, vault: dict, selected: list[dict]) -> str:
    identity = vault.get("identity", {})
    name = str(identity.get("name") or "Dinh Danh Nam")
    evidence = selected[0] if selected else None
    evidence_line = str(evidence.get("text")) if evidence else ""
    evidence_id = str(evidence.get("id")) if evidence else "no-selected-evidence"
    vietnamese = bool(re.search(r"[ăâđêôơưáàảãạéèẻẽẹíìỉĩịóòỏõọúùủũụýỳỷỹỵ]", job.description, re.I))
    if vietnamese or job.apply_channel in {"email", "message"}:
        return (
            f"Chào anh/chị phụ trách tuyển dụng {job.company},\n\n"
            f"Em là {name} và em quan tâm vị trí {job.title}. "
            f"Một bằng chứng liên quan trong hồ sơ của em: {evidence_line} [{evidence_id}]\n\n"
            "Em gửi CV để anh/chị xem xét. Em cảm ơn anh/chị.\n"
        )
    return (
        f"Hello {job.company} hiring team,\n\n"
        f"I am {name}, and I am interested in the {job.title} role. "
        f"One relevant item from my approved evidence is: {evidence_line} [{evidence_id}]\n\n"
        "Thank you for reviewing my resume.\n"
    )


def decide_resume(
    config: AppConfig,
    artifact_id: str,
    *,
    accept_fact_ids: list[str],
    reject_fact_ids: list[str],
    vault_override: dict[str, Any] | None = None,
    user_id: str | None = None,
) -> dict:
    vault = vault_override or load_vault(config.career_vault)
    with database(config.database) as connection:
        artifact = get_resume_artifact(connection, artifact_id, user_id=user_id)
    if not artifact or not artifact.get("manifest_path"):
        raise ValueError(f"Unknown resume artifact: {artifact_id}")
    manifest_path = Path(artifact["manifest_path"])
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    valid = validate_rewrites(manifest.get("proposed_rewrites", []), manifest["facts"], vault)
    by_id = {item["fact_id"]: item for item in valid}
    unknown = (set(accept_fact_ids) | set(reject_fact_ids)) - set(by_id)
    if unknown:
        raise ValueError(f"No validated proposal for fact(s): {', '.join(sorted(unknown))}")
    accepted_ids = {item["fact_id"] for item in manifest.get("accepted_rewrites", [])}
    accepted_ids |= set(accept_fact_ids)
    accepted_ids -= set(reject_fact_ids)
    rejected_ids = set(manifest.get("rejected_rewrites", [])) | set(reject_fact_ids)
    rejected_ids -= set(accept_fact_ids)
    manifest["accepted_rewrites"] = [by_id[value] for value in sorted(accepted_ids)]
    manifest["rejected_rewrites"] = sorted(rejected_ids)
    manifest["status"] = "reviewed"
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"artifact_id": artifact_id, "accepted": sorted(accepted_ids), "rejected": sorted(rejected_ids)}


def render_resume(
    config: AppConfig,
    artifact_id: str,
    *,
    accept_rewrites: bool = False,
    vault_override: dict[str, Any] | None = None,
    user_id: str | None = None,
) -> dict:
    vault = vault_override or load_vault(config.career_vault)
    validate_vault(vault)
    with database(config.database) as connection:
        artifact = get_resume_artifact(connection, artifact_id, user_id=user_id)
    if not artifact or not artifact.get("manifest_path"):
        raise ValueError(f"Unknown resume artifact: {artifact_id}")
    manifest_path = Path(artifact["manifest_path"])
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    selected = _complete_profile_facts(manifest["facts"], vault, manifest["profile"])
    accepted = (
        validate_rewrites(manifest.get("proposed_rewrites", []), selected, vault)
        if accept_rewrites
        else validate_rewrites(manifest.get("accepted_rewrites", []), selected, vault)
    )
    manifest["accepted_rewrites"] = accepted
    manifest["facts"] = selected
    manifest.setdefault("claim_evidence", {})["summary"] = [fact["id"] for fact in selected]
    displayed_skills = [
        skill for _label, skills in _source_format_skill_groups(vault) for skill in skills
    ]
    manifest["claim_evidence"]["skills"] = {
        skill: _skill_evidence_ids(skill, selected, vault) for skill in displayed_skills
    }
    if vault.get("languages"):
        manifest["claim_evidence"]["languages"] = ["languages"]
    manifest["status"] = "approved"
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    rewrite_by_id = {item["fact_id"]: item for item in accepted}
    facts = [
        {**fact, "text": rewrite_by_id.get(fact["id"], {}).get("text", fact["text"])}
        for fact in selected
    ]
    output = manifest_path.parent
    html_path = output / "resume.html"
    html_path.write_text(_resume_html(manifest, vault, facts), encoding="utf-8")
    date = datetime.now().strftime("%Y%m%d")
    filename = f"DinhDanhNam_{_slug(manifest['job']['company'])}_{_slug(manifest['job']['title'])}_{date}.pdf"
    pdf_path = output / filename
    _chrome_pdf(html_path, pdf_path)
    reader = PdfReader(str(pdf_path))
    if len(reader.pages) != 2:
        raise EvidenceError(f"Resume must match the two-page source format; rendered {len(reader.pages)} pages")
    extracted = " ".join(page.extract_text() or "" for page in reader.pages)
    extracted_normalized = match_text(extracted)
    facts_readable = all(
        set(match_text(str(fact["text"])).split()[:4]).issubset(set(extracted_normalized.split()))
        for fact in facts
    )
    if not extracted.strip() or not facts_readable:
        raise EvidenceError("PDF text verification failed")
    content_hash = sha256(pdf_path.read_bytes()).hexdigest()
    with database(config.database) as connection:
        save_resume_artifact(
            connection,
            artifact_id=artifact_id,
            entity_id=manifest["entity_id"],
            profile=manifest["profile"],
            status="approved",
            evidence_ids=[fact["id"] for fact in selected],
            pdf_path=str(pdf_path),
            html_path=str(html_path),
            manifest_path=str(manifest_path),
            content_hash=content_hash,
            observed_at=utc_now(),
            user_id=user_id,
        )
    return {"artifact_id": artifact_id, "pdf": str(pdf_path), "html": str(html_path), "manifest": str(manifest_path), "content_hash": content_hash, "pages": 2}


def _slug(value: str) -> str:
    rendered = re.sub(r"[^A-Za-z0-9]+", "_", value).strip("_")
    return rendered[:55] or "Target"


def _complete_profile_facts(selected: list[dict], vault: dict, profile: str) -> list[dict]:
    current_by_id = {fact["id"]: fact for fact in vault.get("facts", []) if fact.get("id")}
    completed = [current_by_id.get(fact.get("id"), fact) for fact in selected]
    known = {fact["id"] for fact in completed}
    allowed = PROFILE_FACTS.get(profile, set())
    for fact in vault.get("facts", []):
        display_section = fact.get("section") in {"Experience", "Awards", "Education", "Projects"}
        if (fact.get("id") in allowed or display_section) and fact.get("id") not in known:
            completed.append(fact)
            known.add(fact["id"])
    return completed


def _resume_html(manifest: dict, vault: dict, facts: list[dict]) -> str:
    identity = vault.get("identity", {})
    headline = str(identity.get("headline") or "").strip()
    if not headline:
        if str(vault.get("source_document") or "").casefold() == "cv_dinhdanhnam.pdf":
            headline = "Student of Computer Science"
        else:
            target_roles = (vault.get("target_profile") or {}).get("primary_roles") or []
            headline = str(target_roles[0] if target_roles else "Early-career technologist")
    contact_items = [identity.get("address") or identity.get("location"), identity.get("phone"), identity.get("email")]
    contact = " <span class=dot>•</span> ".join(escape(str(value)) for value in contact_items if value)
    experience = [fact for fact in facts if fact.get("section") == "Experience"]
    awards = [fact for fact in facts if fact.get("section") == "Awards"]
    education = [fact for fact in facts if fact.get("section") == "Education"]
    fact_map = {fact["id"]: fact for fact in facts}
    projects = [fact_map[value] for value in ("project-fairy-tale", "project-hbv", "project-face-attendance") if value in fact_map]
    if not projects:
        projects = [fact for fact in facts if fact.get("section") == "Projects"]
    skill_groups = _source_format_skill_groups(vault)
    summary = str(vault.get("summary") or _resume_summary(manifest, fact_map))

    experience_html = ""
    if experience:
        title, org, date = _parse_fact_heading(str(experience[0].get("heading") or "Experience"))
        bullets = [str(fact["text"]) for fact in experience]
        bullets.extend(str(fact["text"]) for fact in awards)
        experience_html = _entry_html(title, org, date, bullets)
    education_html = "".join(
        _entry_html(*_parse_fact_heading(str(fact.get("heading") or "Education")), [str(fact["text"])])
        for fact in education
    )
    projects_html = "".join(
        _project_html(fact) for fact in projects
    )
    skill_page_one = _skill_rows_html(skill_groups[:4])
    skill_page_two = _skill_rows_html(skill_groups[4:])
    language_values = [
        f"{name} ({level})" for name, level in (vault.get("languages") or {}).items()
    ]
    languages_html = "".join(
        f'<div class="language-row"><b>{escape(name)}</b><span>-</span><span>{escape(level)}</span></div>'
        for name, level in (vault.get("languages") or {}).items()
    )

    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
@page{{size:A4;margin:0}}
*{{box-sizing:border-box}}
:root{{--ink:#111;--muted:#5b5b5b;--line:#bdbdbd}}
html,body{{margin:0;padding:0;font-family:Arial,"Helvetica Neue",sans-serif;color:var(--ink);font-size:11.2pt;line-height:1.18}}
.page{{width:210mm;height:297mm;padding:14mm 20mm 16mm;page-break-after:always;overflow:hidden;background:#fff}}
.page:last-child{{page-break-after:auto}}
.resume-head{{text-align:center;margin:0 0 7mm}}
.resume-head h1{{font-size:22.5pt;line-height:1;margin:0 0 2.5mm}}
.resume-head h1 span{{font-weight:400;font-size:18pt}}
.contact{{font-size:9.6pt;color:var(--muted);white-space:nowrap}}.dot{{padding:0 1.5mm;color:#666}}
.row-section{{display:grid;grid-template-columns:42mm minmax(0,1fr);border-top:.7pt solid var(--line);padding-top:4.3mm;margin-top:4.3mm}}
.section-label{{font-size:10.5pt;font-weight:700;color:var(--muted);text-transform:uppercase;padding-right:5mm}}
.section-body{{padding-left:3mm}}
.summary{{font-size:11.2pt;margin:0}}
.entry{{break-inside:avoid;margin:0 0 4mm}}.entry-head{{display:grid;grid-template-columns:1fr auto;gap:5mm;align-items:baseline}}
.entry h3{{font-size:11.6pt;line-height:1.14;margin:0}}.entry time{{font-size:10.5pt;color:var(--muted);font-style:italic;white-space:nowrap}}
.org{{color:var(--muted);font-size:10.6pt;font-style:italic;margin:1mm 0 2mm}}
ul{{margin:0;padding-left:6mm}}li{{padding-left:1mm;margin:0 0 1.4mm}}
.education-copy p{{margin:1.5mm 0 0}}
.language-row{{display:grid;grid-template-columns:28mm 7mm 1fr;gap:0;margin-bottom:1.3mm}}
.skill-row{{display:grid;grid-template-columns:52mm 1fr;gap:0;margin:0 0 2.2mm}}
.skill-row b{{font-size:11pt}}.skill-row span{{font-size:11pt}}
.continuation{{margin-top:0;padding-top:0;border-top:0}}
.project{{break-inside:avoid;margin:0 0 5mm}}.project h3{{font-size:12pt;margin:0 0 .5mm}}
.project .context{{font-size:10.8pt;color:var(--muted);font-style:italic;margin-bottom:1.4mm}}
.project p{{font-size:11pt;line-height:1.19;margin:0}}
</style></head><body>
<main class="page">
<header class="resume-head"><h1>{escape(str(identity.get('name') or 'Candidate'))}<span>, {escape(headline)}</span></h1><div class="contact">{contact}</div></header>
{_source_section('Profile', f'<p class="summary">{escape(summary)}</p>')}
{_source_section('Experience', experience_html)}
{_source_section('Education', education_html)}
{_source_section('Languages', languages_html)}
{_source_section('Skills', skill_page_one)}
</main>
<main class="page">
{_source_section('', skill_page_two, extra_class='continuation')}
{_source_section('Projects', projects_html)}
</main>
</body></html>"""


def _resume_summary(manifest: dict, selected_by_id: dict[str, dict]) -> str:
    profile = manifest.get("profile")
    if profile == "AI_ML_EDGE":
        return (
            "Final-year Computer Science student specializing in Artificial Intelligence, with applied "
            "machine learning and computer vision projects plus current AI Ops and cloud internship experience. "
            "Combines strong academic performance with hands-on model deployment and software engineering."
        )
    if profile == "AIOPS_CLOUD":
        return (
            "Final-year Computer Science student and current AI Ops and Cloud Computing intern with hands-on "
            "exposure to AWS, monitoring, observability, automation, and DevOps practices."
        )
    return (
        "Final-year Computer Science student with a strong software engineering foundation and hands-on experience "
        "building Python-backed web, data, and AI projects."
    )


def _source_format_skill_groups(vault: dict) -> list[tuple[str, list[str]]]:
    skills = [str(value) for value in vault.get("skills", [])]
    by_normalized = {match_text(value): value for value in skills}
    categories = [
        ("Programming Languages:", ["python", "c", "c#", "c++", "java"]),
        ("Backend & Web:", ["reactjs", "fastapi", "flask"]),
        ("Database:", ["mysql", "sqlite", "postgresql"]),
        ("Machine Learning & Deep Learning:", ["tensorflow", "pytorch", "scikit learn", "keras", "opencv"]),
        ("Cloud & DevOps:", ["aws", "docker", "kubernetes", "terraform"]),
        ("Observability & Monitoring:", ["grafana", "prometheus", "opentelemetry", "pagerduty"]),
        ("AI Ops, MLOps & Edge AI:", ["tensorrt", "onnx", "faiss"]),
        ("Software Testing:", ["pytest"]),
    ]
    return [(label, [by_normalized[value] for value in members if value in by_normalized]) for label, members in categories]


def _skill_rows_html(groups: list[tuple[str, list[str]]]) -> str:
    return "".join(
        f'<div class="skill-row"><b>{escape(label)}</b><span>{escape(", ".join(values))}</span></div>'
        for label, values in groups if values
    )


def _source_section(label: str, content: str, *, extra_class: str = "") -> str:
    return f'<section class="row-section {extra_class}"><div class="section-label">{escape(label)}</div><div class="section-body">{content}</div></section>'


def _parse_fact_heading(heading: str) -> tuple[str, str, str]:
    dated = re.match(r"^(.*?) - (.*?) \(([^()]*)\)$", heading)
    if dated:
        return dated.group(1), dated.group(2), dated.group(3)
    parts = heading.split(" - ", 1)
    return parts[0], parts[1] if len(parts) > 1 else "", ""


def _entry_html(title: str, org: str, date: str, bullets: list[str]) -> str:
    list_html = "".join(f"<li>{escape(value)}</li>" for value in bullets)
    date_html = f"<time>{escape(date)}</time>" if date else ""
    org_html = f'<div class="org">{escape(org)}</div>' if org else ""
    return f'<article class="entry"><div class="entry-head"><h3>{escape(title)}</h3>{date_html}</div>{org_html}<ul>{list_html}</ul></article>'


def _project_html(fact: dict) -> str:
    title, context, _date = _parse_fact_heading(str(fact.get("heading") or "Project"))
    context_html = f'<div class="context">{escape(context)}</div>' if context else ""
    return f'<article class="project"><h3>{escape(title)}</h3>{context_html}<p>{escape(str(fact["text"]))}</p></article>'


def _chrome_pdf(html_path: Path, pdf_path: Path) -> None:
    candidates = [
        os.environ.get("FRESHAPPLY_CHROME_PATH"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    ]
    browser = next((Path(value) for value in candidates if value and Path(value).exists()), None)
    if not browser:
        raise RuntimeError("Chrome/Edge not found; set FRESHAPPLY_CHROME_PATH")
    profile = html_path.parent / ".chrome-profile"
    command = [
        str(browser), "--headless", "--disable-gpu", "--no-pdf-header-footer",
        f"--user-data-dir={profile}", f"--print-to-pdf={pdf_path.resolve()}",
        html_path.resolve().as_uri(),
    ]
    result = subprocess.run(command, capture_output=True, text=True, timeout=60, check=False)
    if result.returncode != 0 or not pdf_path.exists():
        raise RuntimeError(f"Chrome PDF rendering failed: {result.stderr[-500:]}")
    shutil.rmtree(profile, ignore_errors=True)
