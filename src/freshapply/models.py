from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
from html import unescape
import re
from typing import Any, Protocol


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def isoformat(value: datetime | None) -> str | None:
    return value.astimezone(timezone.utc).isoformat() if value else None


def parse_datetime(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        seconds = value / 1000 if value > 10_000_000_000 else value
        return datetime.fromtimestamp(seconds, tz=timezone.utc)
    text = str(value).strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def plain_text(value: str | None) -> str:
    if not value:
        return ""
    text = re.sub(r"<[^>]+>", " ", value)
    text = unescape(text)
    return re.sub(r"\s+", " ", text).strip()


@dataclass(slots=True)
class JobPosting:
    source: str
    board: str
    external_id: str
    company: str
    title: str
    location: str
    description: str
    url: str
    apply_url: str | None = None
    source_published_at: datetime | None = None
    salary_min: float | None = None
    salary_max: float | None = None
    salary_currency: str | None = None
    raw_published_at: str | None = None
    raw_updated_at: str | None = None
    deadline_at: datetime | None = None
    city_id: str | None = None
    role_family: str | None = None
    seniority: str | None = None
    experience_min: float | None = None
    experience_max: float | None = None
    work_mode: str | None = None
    employment_type: str | None = None
    apply_channel: str = "web"
    requisition_id: str | None = None
    published_at_confidence: str = "unknown"
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def key(self) -> str:
        return f"{self.source}:{self.board}:{self.external_id}"

    @property
    def content_hash(self) -> str:
        stable = "\n".join(
            [self.title, self.location, self.description, self.url, self.apply_url or ""]
        )
        return sha256(stable.encode("utf-8")).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["key"] = self.key
        result["content_hash"] = self.content_hash
        result["source_published_at"] = isoformat(self.source_published_at)
        result["deadline_at"] = isoformat(self.deadline_at)
        return result


@dataclass(slots=True)
class MatchResult:
    score: int
    eligible: bool
    reasons: list[str]
    matched_skills: list[str] = field(default_factory=list)
    matched_title: str | None = None
    bucket: str = "C"
    role_family: str | None = None
    seniority: str | None = None
    blockers: list[str] = field(default_factory=list)
    components: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class SourceFetchResult:
    jobs: list[JobPosting]
    complete: bool = True
    cursor: str | None = None
    warnings: list[str] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class SourcePolicy:
    automation_mode: str = "public"
    cadence_seconds: int = 900
    rate_limit_per_minute: int = 30
    authoritative: bool = True
    canonical_priority: int = 50
    allowed_paths: list[str] = field(default_factory=list)
    terms_reviewed_at: str | None = None


@dataclass(slots=True)
class FetchContext:
    timeout_seconds: int
    user_agent: str
    cursor: str | None = None


class SourceAdapter(Protocol):
    def fetch(self, context: FetchContext) -> SourceFetchResult: ...


@dataclass(slots=True)
class JobEntity:
    entity_id: str
    canonical_job_key: str
    status: str = "active"
    suspected_duplicate_of: str | None = None


@dataclass(slots=True)
class CareerVaultV2:
    identity: dict[str, Any]
    skills: list[str]
    facts: list[dict[str, Any]]
    approved_answers: list[dict[str, Any]] = field(default_factory=list)
    version: int = 2


@dataclass(slots=True)
class ResumeArtifact:
    artifact_id: str
    entity_id: str
    profile: str
    status: str
    pdf_path: str | None = None
    html_path: str | None = None
    content_hash: str | None = None
    evidence_ids: list[str] = field(default_factory=list)


@dataclass(slots=True)
class Application:
    application_id: str
    entity_id: str
    state: str = "shortlisted"
    resume_artifact_id: str | None = None
    submitted_at: datetime | None = None


@dataclass(slots=True)
class ApprovedAnswer:
    key: str
    value: Any
    evidence_id: str | None = None
    approved_at: datetime | None = None


# V1 callers keep importing JobPosting; V2 callers get the same backwards-compatible type.
JobPostingV2 = JobPosting
