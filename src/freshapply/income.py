from __future__ import annotations

from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import re
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen
from uuid import uuid4

from .config import AppConfig, load_vault
from .models import plain_text, utc_now
from .normalization import match_text
from .storage import canonicalize_url, database


@dataclass(frozen=True, slots=True)
class IncomeSource:
    source: str
    external_id: str
    platform: str
    opportunity_type: str
    title: str
    url: str
    location: str
    description: str
    required_markers: tuple[str, ...]
    region_eligible: str
    compensation_text: str
    payout_days_min: int | None
    payout_days_max: int | None
    payment_methods: tuple[str, ...]
    kyc_required: bool
    qualification_required: bool


DEFAULT_INCOME_SOURCES = (
    IncomeSource(
        source="oneforma_public", external_id="maps-vietnam", platform="OneForma",
        opportunity_type="map_evaluation", title="Maps Evaluation — Vietnam",
        url="https://www.oneforma.com/join/maps/", location="Remote · Vietnam",
        description=(
            "Đánh giá kết quả tìm kiếm bản đồ bằng hiểu biết địa phương; dự án công khai "
            "ghi rõ Việt Nam, lịch linh hoạt và khoảng 20 giờ mỗi tuần."
        ),
        required_markers=("Vietnam", "Evaluate"), region_eligible="vietnam",
        compensation_text="Trả theo evaluation được duyệt · rate hiện khi onboarding",
        payout_days_min=None, payout_days_max=None, payment_methods=(),
        kyc_required=True, qualification_required=True,
    ),
    IncomeSource(
        source="outlier_public", external_id="coding-vietnamese-4501181005", platform="Outlier",
        opportunity_type="ai_training", title="Coding Expertise for AI Training — Vietnamese",
        url="https://app.outlier.ai/login?id=4501181005&job_post_id=4501181005",
        location="Remote · Vietnamese",
        description=(
            "Dùng kiến thức coding để đánh giá và cải thiện mô hình AI. Trang ứng tuyển công khai "
            "ghi lịch tự chọn và payout hàng tuần."
        ),
        required_markers=("Vietnamese", "Coding", "weekly"), region_eligible="vietnam",
        compensation_text="Competitive pay · payout hàng tuần",
        payout_days_min=7, payout_days_max=7, payment_methods=(),
        kyc_required=True, qualification_required=True,
    ),
    IncomeSource(
        source="crowdgen_public", external_id="pro-coding", platform="CrowdGen by Appen",
        opportunity_type="ai_coding", title="Coding problems for AI training",
        url="https://crowdgen.com/pro-coding/", location="Remote · kiểm tra eligibility",
        description=(
            "Giải bài coding và giải thích quyết định bằng tiếng Anh để huấn luyện AI; "
            "remote, linh hoạt, nhưng cần xác nhận dự án hiện nhận người tại Việt Nam."
        ),
        required_markers=("coding", "remote"), region_eligible="needs_verification",
        compensation_text="Rate thay đổi theo project · chưa công khai cho Việt Nam",
        payout_days_min=None, payout_days_max=None,
        payment_methods=("PayPal", "Payoneer", "Airtm", "Bank transfer"),
        kyc_required=True, qualification_required=True,
    ),
)


SCAM_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"\b(?:dong|nop|chuyen)\s+(?:coc|phi)|\bphi\s+(?:ho so|giu cho)", "upfront_payment"),
    (r"\b(?:nap tien|recharge|top[ -]?up)\b", "recharge_task"),
    (r"\b(?:usdt|crypto|tien ao|forex signal|binary option)\b", "crypto_or_trading"),
    (r"\b(?:thue|muon|nuoi)\s+(?:tai khoan|account)|cho muon danh tinh", "identity_or_account_rental"),
    (r"\b(?:nhan|chuyen)\s+tien\s+(?:ho|qua tai khoan)|money mule", "money_mule"),
    (r"\b(?:cam ket|dam bao)\s+(?:lai|thu nhap)|loi nhuan\s+khong\s+rui\s+ro", "guaranteed_income"),
)


def scam_flags(text: str) -> list[str]:
    normalized = match_text(text)
    return [flag for pattern, flag in SCAM_PATTERNS if re.search(pattern, normalized, re.IGNORECASE)]


def _fetch_text(url: str, timeout: int, user_agent: str) -> str:
    request = Request(
        url,
        headers={
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
            "User-Agent": user_agent,
        },
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            charset = response.headers.get_content_charset() or "utf-8"
            raw = response.read(2_000_000).decode(charset, errors="replace")
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        raise RuntimeError(f"Public opportunity fetch failed: {urlparse(url).netloc}: {exc}") from exc
    return plain_text(raw)


def _vault_skills(vault: dict[str, Any]) -> list[str]:
    values = [str(value) for value in vault.get("skills", [])]
    for fact in vault.get("facts", []):
        values.extend(str(value) for value in fact.get("tags", []))
    return list(dict.fromkeys(value for value in values if len(value.strip()) >= 2))


def _rank(
    source: IncomeSource | None,
    text: str,
    vault: dict[str, Any],
    *,
    skill_text: str | None = None,
    trust_level: str,
    payout_days_max: int | None,
    region_eligible: str,
    kyc_required: bool,
    qualification_required: bool,
) -> tuple[int, str, list[str], list[str], list[str]]:
    risks = scam_flags(text)
    searchable = match_text(skill_text if skill_text is not None else text)
    skills = []
    for skill in _vault_skills(vault):
        term = match_text(skill)
        if term and re.search(rf"(?<![a-z0-9+#.]){re.escape(term)}(?![a-z0-9+#.])", searchable):
            skills.append(skill)
    skill_score = min(30, 8 + len(skills) * 5)
    eligibility_score = 20 if region_eligible == "vietnam" else 11 if region_eligible == "global" else 5
    if payout_days_max is not None and payout_days_max <= 7:
        speed_score = 20
    elif payout_days_max is not None and payout_days_max <= 14:
        speed_score = 15
    elif payout_days_max is not None and payout_days_max <= 30:
        speed_score = 9
    else:
        speed_score = 4
    trust_score = 20 if trust_level == "official" else 12 if trust_level == "user_shared" else 5
    friction_score = max(0, 10 - (2 if kyc_required else 0) - (3 if qualification_required else 0))
    score = min(100, skill_score + eligibility_score + speed_score + trust_score + friction_score)
    reasons = []
    if skills:
        reasons.append(f"Khớp evidence: {', '.join(skills[:5])}")
    if region_eligible == "vietnam":
        reasons.append("Nguồn công khai ghi nhận ứng viên Việt Nam/ngôn ngữ Việt")
    elif region_eligible == "needs_verification":
        reasons.append("Cần xác nhận dự án đang mở cho người cư trú tại Việt Nam")
    if payout_days_max and payout_days_max <= 7:
        reasons.append("Nguồn công khai mô tả payout hàng tuần")
    if qualification_required:
        reasons.append("Có qualification/screening trước khi bắt đầu kiếm tiền")
    if risks:
        reasons.insert(0, "Bị chặn bởi Scam Shield")
        return 0, "C", risks, skills, reasons
    bucket = "A" if score >= 75 and region_eligible == "vietnam" else "B" if score >= 55 else "C"
    return score, bucket, risks, skills, reasons


def _hash_payload(payload: dict[str, Any]) -> str:
    return sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _store_opportunity(config: AppConfig, payload: dict[str, Any]) -> str:
    now = utc_now().isoformat()
    stable_key = f"{payload['source']}:{payload['external_id']}"
    opportunity_id = payload.get("opportunity_id") or f"inc_{sha256(stable_key.encode()).hexdigest()[:20]}"
    content_hash = _hash_payload({
        key: payload.get(key) for key in (
            "title", "description", "url", "compensation_text", "payout_days_max",
            "region_eligible", "risk_flags", "score", "bucket",
        )
    })
    with database(config.database) as connection:
        previous = connection.execute(
            "SELECT content_hash, first_seen_at, last_changed_at FROM income_opportunities WHERE source=? AND external_id=?",
            (payload["source"], payload["external_id"]),
        ).fetchone()
        first_seen = previous["first_seen_at"] if previous else now
        changed_at = now if not previous or previous["content_hash"] != content_hash else previous["last_changed_at"]
        connection.execute(
            """
            INSERT INTO income_opportunities(
                opportunity_id, source, external_id, platform, opportunity_type, title,
                location, description, url, status, compensation_text, payout_days_min,
                payout_days_max, payment_methods_json, kyc_required, qualification_required,
                region_eligible, trust_level, risk_flags_json, matched_skills_json,
                reasons_json, score, bucket, content_hash, metadata_json,
                first_seen_at, last_seen_at, last_changed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source, external_id) DO UPDATE SET
                platform=excluded.platform, opportunity_type=excluded.opportunity_type,
                title=excluded.title, location=excluded.location, description=excluded.description,
                url=excluded.url, status=excluded.status,
                compensation_text=excluded.compensation_text,
                payout_days_min=excluded.payout_days_min,
                payout_days_max=excluded.payout_days_max,
                payment_methods_json=excluded.payment_methods_json,
                kyc_required=excluded.kyc_required,
                qualification_required=excluded.qualification_required,
                region_eligible=excluded.region_eligible, trust_level=excluded.trust_level,
                risk_flags_json=excluded.risk_flags_json,
                matched_skills_json=excluded.matched_skills_json,
                reasons_json=excluded.reasons_json, score=excluded.score,
                bucket=excluded.bucket, content_hash=excluded.content_hash,
                metadata_json=excluded.metadata_json, last_seen_at=excluded.last_seen_at,
                last_changed_at=excluded.last_changed_at
            """,
            (
                opportunity_id, payload["source"], payload["external_id"], payload["platform"],
                payload["opportunity_type"], payload["title"], payload.get("location") or "Remote",
                payload["description"], payload["url"], payload.get("status") or "active",
                payload.get("compensation_text"), payload.get("payout_days_min"),
                payload.get("payout_days_max"), json.dumps(payload.get("payment_methods") or []),
                int(bool(payload.get("kyc_required"))), int(bool(payload.get("qualification_required"))),
                payload.get("region_eligible") or "needs_verification",
                payload.get("trust_level") or "unknown",
                json.dumps(payload.get("risk_flags") or [], ensure_ascii=False),
                json.dumps(payload.get("matched_skills") or [], ensure_ascii=False),
                json.dumps(payload.get("reasons") or [], ensure_ascii=False),
                int(payload.get("score") or 0), payload.get("bucket") or "C", content_hash,
                json.dumps(payload.get("metadata") or {}, ensure_ascii=False),
                first_seen, now, changed_at,
            ),
        )
    return opportunity_id


def run_income_scan(config: AppConfig, *, task_id: str | None = None) -> dict[str, Any]:
    from .events import emit_task

    vault = load_vault(config.career_vault)
    observed: list[dict[str, Any]] = []
    warnings: list[dict[str, str]] = []
    for index, source in enumerate(DEFAULT_INCOME_SOURCES):
        run_id = f"isr_{uuid4().hex[:20]}"
        started = utc_now().isoformat()
        if task_id:
            emit_task(
                config, task_id, "income.source.started",
                {"source": source.source, "platform": source.platform}, phase="reading_public_sources",
                progress={"mode": "determinate", "completed": index, "total": len(DEFAULT_INCOME_SOURCES), "unit": "sources"},
            )
        try:
            source_text = _fetch_text(source.url, config.request_timeout_seconds, config.user_agent)
            missing_markers = [marker for marker in source.required_markers if match_text(marker) not in match_text(source_text)]
            if missing_markers:
                raise RuntimeError(f"Source no longer confirms: {', '.join(missing_markers)}")
            combined = f"{source.title}\n{source.description}\n{source_text[:30000]}"
            score, bucket, risks, skills, reasons = _rank(
                source, combined, vault, trust_level="official",
                skill_text=f"{source.title}\n{source.description}",
                payout_days_max=source.payout_days_max,
                region_eligible=source.region_eligible, kyc_required=source.kyc_required,
                qualification_required=source.qualification_required,
            )
            opportunity_id = _store_opportunity(config, {
                **asdict(source), "opportunity_id": None, "description": source.description,
                "trust_level": "official", "risk_flags": risks, "matched_skills": skills,
                "reasons": reasons, "score": score, "bucket": bucket, "status": "active",
                "metadata": {"source_excerpt": source_text[:1200], "observed_live": True},
            })
            item = {
                "opportunity_id": opportunity_id, "title": source.title, "platform": source.platform,
                "compensation_text": source.compensation_text, "score": score, "bucket": bucket,
                "region_eligible": source.region_eligible, "risk_flags": risks,
            }
            observed.append(item)
            with database(config.database) as connection:
                connection.execute(
                    "INSERT INTO income_source_runs(run_id, source, started_at, finished_at, status, fetched_count) "
                    "VALUES (?, ?, ?, ?, 'success', 1)",
                    (run_id, source.source, started, utc_now().isoformat()),
                )
            if task_id:
                emit_task(
                    config, task_id, "income.candidate.observed", {"candidate": item},
                    phase="ranking_income_speed",
                    progress={"mode": "determinate", "completed": index + 1, "total": len(DEFAULT_INCOME_SOURCES), "unit": "sources"},
                )
        except Exception as exc:
            warning = {"source": source.source, "message": str(exc)}
            warnings.append(warning)
            with database(config.database) as connection:
                connection.execute(
                    "INSERT INTO income_source_runs(run_id, source, started_at, finished_at, status, error) "
                    "VALUES (?, ?, ?, ?, 'failed', ?)",
                    (run_id, source.source, started, utc_now().isoformat(), str(exc)),
                )
            if task_id:
                emit_task(config, task_id, "income.source.failed", warning, phase="reading_public_sources")
    result = {"observed": observed, "warnings": warnings, "safe_count": sum(not item.get("risk_flags") for item in observed)}
    return result


def _infer_platform(url: str) -> str:
    host = (urlparse(url).hostname or "User import").removeprefix("www.")
    labels = {
        "upwork.com": "Upwork", "fiverr.com": "Fiverr", "vlance.vn": "vLance",
        "linkedin.com": "LinkedIn", "facebook.com": "Facebook",
    }
    return next((label for domain, label in labels.items() if host.endswith(domain)), host)


def import_income_opportunity(config: AppConfig, text: str) -> dict[str, Any]:
    text = text.strip()
    if not text:
        raise ValueError("Hãy dán link kèm mô tả/rate của cơ hội")
    urls = re.findall(r"https?://[^\s<>'\"]+", text)
    url = canonicalize_url(urls[0]) if urls else ""
    lines = [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("http")]
    title = lines[0][:180] if lines else f"Cơ hội do Nam gửi từ {_infer_platform(url)}"
    platform = _infer_platform(url) if url else "User import"
    normalized = match_text(text)
    opportunity_type = (
        "ai_coding" if "coding" in normalized or "python" in normalized
        else "ai_training" if "ai training" in normalized or "annotation" in normalized
        else "freelance_gig"
    )
    compensation = next((match.group(0) for match in re.finditer(
        r"(?:USD|US\$|\$|VND|₫)\s?\d[\d.,]*(?:\s?[-–]\s?(?:USD|US\$|\$|VND|₫)?\s?\d[\d.,]*)?(?:\s?/(?:h|hr|hour|giờ|task))?",
        text, re.IGNORECASE,
    )), None)
    payout_max = 7 if re.search(r"weekly|hang tuan|moi tuan", normalized) else 30 if re.search(r"monthly|hang thang", normalized) else None
    region = "vietnam" if re.search(r"viet\s*nam|vietnamese|tieng viet", normalized) else "needs_verification"
    vault = load_vault(config.career_vault)
    score, bucket, risks, skills, reasons = _rank(
        None, text, vault, trust_level="user_shared", payout_days_max=payout_max,
        region_eligible=region, kyc_required=False, qualification_required=False,
    )
    external_id = sha256(f"{url}\n{title}".encode("utf-8")).hexdigest()[:24]
    opportunity_id = _store_opportunity(config, {
        "source": "user_income_import", "external_id": external_id, "platform": platform,
        "opportunity_type": opportunity_type, "title": title, "location": "Remote · cần xác minh",
        "description": text[:12000], "url": url, "status": "blocked" if risks else "active",
        "compensation_text": compensation or "Chưa thấy rate trong nội dung được gửi",
        "payout_days_min": None, "payout_days_max": payout_max, "payment_methods": [],
        "kyc_required": False, "qualification_required": False, "region_eligible": region,
        "trust_level": "user_shared", "risk_flags": risks, "matched_skills": skills,
        "reasons": reasons, "score": score, "bucket": bucket,
        "metadata": {"imported_by_user": True, "requires_manual_verification": True},
    })
    return {"opportunity_id": opportunity_id, "score": score, "bucket": bucket, "risk_flags": risks}


def income_payload(config: AppConfig, *, user_id: str = "local-nam") -> dict[str, Any]:
    with database(config.database) as connection:
        rows = connection.execute(
            "SELECT * FROM income_opportunities ORDER BY CASE bucket WHEN 'A' THEN 0 WHEN 'B' THEN 1 ELSE 2 END, "
            "score DESC, last_seen_at DESC LIMIT 80"
        ).fetchall()
        actions = {
            row["opportunity_id"]: dict(row) for row in connection.execute(
                "SELECT * FROM income_opportunity_actions WHERE user_id=?", (user_id,)
            ).fetchall()
        }
        run_rows = connection.execute(
            "SELECT r.* FROM income_source_runs r JOIN (SELECT source, MAX(started_at) latest "
            "FROM income_source_runs GROUP BY source) x ON x.source=r.source AND x.latest=r.started_at"
        ).fetchall()
    opportunities = []
    for row in rows:
        item = dict(row)
        for source_key, target_key in (
            ("payment_methods_json", "payment_methods"), ("risk_flags_json", "risk_flags"),
            ("matched_skills_json", "matched_skills"), ("reasons_json", "reasons"),
            ("metadata_json", "metadata"),
        ):
            item[target_key] = json.loads(item.pop(source_key) or "[]")
        item["kyc_required"] = bool(item["kyc_required"])
        item["qualification_required"] = bool(item["qualification_required"])
        item["action_state"] = (actions.get(item["opportunity_id"]) or {}).get("state")
        opportunities.append(item)
    source_status = {row["source"]: dict(row) for row in run_rows}
    sources = []
    for source in DEFAULT_INCOME_SOURCES:
        latest = source_status.get(source.source)
        sources.append({
            "id": source.source, "name": source.platform,
            "status": latest["status"] if latest else "unscanned",
            "last_run": latest["finished_at"] if latest else None,
            "warning": latest["error"] if latest else None,
        })
    safe = [item for item in opportunities if not item["risk_flags"] and item["status"] == "active"]
    return {
        "counts": {
            "total": len(opportunities), "safe": len(safe),
            "fast": sum(1 for item in safe if item["payout_days_max"] and item["payout_days_max"] <= 7),
            "blocked": sum(1 for item in opportunities if item["risk_flags"]),
        },
        "opportunities": opportunities, "sources": sources,
        "restricted_import_sources": ["Upwork", "Fiverr", "vLance", "LinkedIn", "Facebook"],
        "service_offers": [
            {"title": "Sửa bug Python / FastAPI", "delivery": "24–48 giờ", "starter_price": "300k–700k", "evidence": ["Python", "FastAPI", "Flask"]},
            {"title": "Kèm Python / AI 1:1", "delivery": "Đặt lịch trong ngày", "starter_price": "150k–250k/giờ", "evidence": ["Python", "Machine Learning", "Computer Vision"]},
            {"title": "Dọn data + automation nhỏ", "delivery": "1–3 ngày", "starter_price": "300k–900k", "evidence": ["Python", "Data", "Automation"]},
        ],
        "disclaimer": "Giá dịch vụ chỉ là mức mở đầu gợi ý, không phải thu nhập được đảm bảo.",
    }
