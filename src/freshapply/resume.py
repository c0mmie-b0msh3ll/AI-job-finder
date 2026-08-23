from __future__ import annotations

from datetime import datetime
from hashlib import sha256
from html import escape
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
        "intern-award", "intern-aiops",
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


def _skill_in_vault(term: str, vault: dict[str, Any]) -> bool:
    normalized = match_text(term)
    return any(normalized == match_text(str(skill)) for skill in vault.get("skills", []))


def select_profile_facts(job: JobPosting, vault: dict[str, Any], profile: str) -> list[dict[str, Any]]:
    allowed = PROFILE_FACTS[profile]
    ranked = select_facts(job, vault, limit=20)
    selected = [fact for fact in ranked if fact.get("id") in allowed]
    if not selected:
        selected = [fact for fact in vault.get("facts", []) if fact.get("id") in allowed]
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
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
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


def prepare_resume(config: AppConfig, entity_id: str, *, use_llm: bool = True) -> dict:
    vault = load_vault(config.career_vault)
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
    output = config.output_directory.parent / "resumes" / artifact_id
    output.mkdir(parents=True, exist_ok=True)
    manifest = {
        "version": 2,
        "artifact_id": artifact_id,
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
        )
    return {
        "artifact_id": artifact_id, "profile": profile, "manifest": str(manifest_path),
        "review": str(review_path), "outreach": str(outreach_path), "matrix": matrix,
    }


def _skill_evidence_ids(skill: str, selected: list[dict], vault: dict) -> list[str]:
    direct = [
        fact["id"] for fact in selected
        if match_text(skill) in match_text(f"{fact.get('text', '')} {' '.join(fact.get('tags', []))}")
    ]
    if direct:
        return direct
    for group, detail in (vault.get("skill_evidence") or {}).items():
        if match_text(skill) in match_text(group) or match_text(group) in match_text(skill):
            allowed = {fact["id"] for fact in selected}
            return [value for value in detail.get("evidence_ids", []) if value in allowed]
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
) -> dict:
    vault = load_vault(config.career_vault)
    with database(config.database) as connection:
        artifact = get_resume_artifact(connection, artifact_id)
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


def render_resume(config: AppConfig, artifact_id: str, *, accept_rewrites: bool = False) -> dict:
    vault = load_vault(config.career_vault)
    validate_vault(vault)
    with database(config.database) as connection:
        artifact = get_resume_artifact(connection, artifact_id)
    if not artifact or not artifact.get("manifest_path"):
        raise ValueError(f"Unknown resume artifact: {artifact_id}")
    manifest_path = Path(artifact["manifest_path"])
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    selected = manifest["facts"]
    accepted = (
        validate_rewrites(manifest.get("proposed_rewrites", []), selected, vault)
        if accept_rewrites
        else validate_rewrites(manifest.get("accepted_rewrites", []), selected, vault)
    )
    manifest["accepted_rewrites"] = accepted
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
    if len(reader.pages) != 1:
        raise EvidenceError(f"Resume must be exactly one page; rendered {len(reader.pages)} pages")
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
        )
    return {"artifact_id": artifact_id, "pdf": str(pdf_path), "html": str(html_path), "manifest": str(manifest_path), "content_hash": content_hash, "pages": 1}


def _slug(value: str) -> str:
    rendered = re.sub(r"[^A-Za-z0-9]+", "_", value).strip("_")
    return rendered[:55] or "Target"


def _resume_html(manifest: dict, vault: dict, facts: list[dict]) -> str:
    identity = vault.get("identity", {})
    contact = " | ".join(str(value) for value in [identity.get("email"), identity.get("phone"), identity.get("location")] if value)
    skills = ", ".join(manifest["matrix"]["matched"][:14])
    fact_html = "".join(
        f"<section><h3>{escape(str(fact.get('heading') or fact.get('section') or 'Evidence'))}</h3>"
        f"<p>{escape(str(fact['text']))}</p></section>" for fact in facts
    )
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
@page{{size:A4;margin:8mm 11mm}}*{{box-sizing:border-box}}body{{font-family:Arial,sans-serif;color:#171717;font-size:8.7pt;line-height:1.22;margin:0}}
h1{{font-size:18pt;margin:0;text-align:center}}.contact,.target{{text-align:center;margin:2px 0 6px}}h2{{font-size:10pt;letter-spacing:.7px;border-bottom:1px solid #555;margin:7px 0 3px;padding-bottom:2px}}
h3{{font-size:9pt;margin:4px 0 1px}}p{{margin:0 0 3px}}section{{break-inside:avoid}}.summary{{margin:2px 0}}.evidence{{font-size:7pt;color:#555}}
</style></head><body><h1>{escape(str(identity.get('name') or 'Dinh Danh Nam'))}</h1><div class="contact">{escape(contact)}</div>
<div class="target">Target: {escape(manifest['job']['title'])} at {escape(manifest['job']['company'])}</div>
<h2>PROFILE</h2><p class="summary">{escape(manifest['summary'])}</p>
<h2>RELEVANT SKILLS</h2><p>{escape(skills or 'See evidence below')}</p>
<h2>EDUCATION, EXPERIENCE & PROJECTS</h2>{fact_html}
<p class="evidence">Evidence manifest: {escape(manifest['artifact_id'])}. Every claim maps to locally approved evidence.</p>
</body></html>"""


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
