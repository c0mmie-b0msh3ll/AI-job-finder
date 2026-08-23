from __future__ import annotations

import re
import unicodedata
from typing import Iterable

from .models import JobPosting


CITY_ALIASES = {
    "ho_chi_minh": (
        "ho chi minh", "ho_ chi_minh", "ho_chi_minh", "hcm", "tp hcm",
        "tp.hcm", "sai gon", "saigon",
    ),
    "da_nang": ("da nang", "danang", "đa nang", "đà nẵng"),
}

ROLE_PATTERNS = {
    "AI_ML_EDGE": (
        r"\bedge ai\b", r"\bmachine learning\b", r"\bdeep learning\b",
        r"\bcomputer vision\b", r"\bai(?:[ -]?ml)? engineer\b", r"\bml engineer\b",
        r"\bartificial intelligence\b", r"\bai ml\b",
    ),
    "AIOPS_CLOUD": (
        r"\baiops\b", r"\bai ops\b", r"\bmlops\b", r"\bdevops\b", r"\bcloud engineer\b",
        r"\bsite reliability\b", r"\bsre\b", r"\bplatform engineer\b",
    ),
    "PYTHON_SWE": (
        r"\bpython\b", r"\bbackend\b", r"\bback-end\b", r"\bsoftware engineer\b",
        r"\bsoftware developer\b",
    ),
}

REJECT_TITLE = re.compile(
    r"\b(?:senior|sr\.?|middle|mid[- ]?level|lead|principal|staff|manager|head|director)\b",
    re.IGNORECASE,
)
ENTRY_MARKERS = re.compile(
    r"\b(?:intern(?:ship)?|fresher|fresh graduate|graduate|final[- ]year|entry[- ]level|junior|trainee)\b",
    re.IGNORECASE,
)
REQUIREMENT_HEADING = re.compile(
    r"(?im)^\s*(?:requirements?|qualifications?|what you(?:'|’)ll need|must have|who you are)\s*:?.*$"
)
NEXT_HEADING = re.compile(r"(?m)^\s*[A-Z][A-Za-z /&-]{2,40}:?\s*$")
YEAR_RANGE = re.compile(
    r"(?:(?:minimum|at least|min\.?|requires?|required)\s+(?:of\s+)?)?"
    r"(?P<minimum>\d+(?:\.\d+)?)\s*(?:[-–—to]+\s*(?P<maximum>\d+(?:\.\d+)?))?\s*\+?\s*"
    r"(?:years?|yrs?)(?:\s+of)?(?:\s+[a-z/-]+){0,5}\s+(?:experience|exp\b)",
    re.IGNORECASE,
)


def nfc(value: str | None) -> str:
    return unicodedata.normalize("NFC", value or "")


def match_text(value: str | None) -> str:
    decomposed = unicodedata.normalize("NFD", nfc(value)).casefold()
    without_marks = "".join(char for char in decomposed if unicodedata.category(char) != "Mn")
    without_marks = without_marks.replace("đ", "d")
    return re.sub(r"[^a-z0-9+#.]+", " ", without_marks).strip()


def normalize_city(location: str | None) -> str | None:
    text = f" {match_text(location)} "
    for city_id, aliases in CITY_ALIASES.items():
        if any(f" {match_text(alias)} " in text for alias in aliases):
            return city_id
    if re.search(r"\bviet ?nam\b", text):
        return "vietnam_other"
    return None


def role_family(title: str, description: str = "") -> str | None:
    title_text = match_text(title)
    body_text = match_text(description)
    for family, patterns in ROLE_PATTERNS.items():
        if any(re.search(pattern, title_text, re.IGNORECASE) for pattern in patterns):
            return family
    for family, patterns in ROLE_PATTERNS.items():
        if any(re.search(pattern, body_text, re.IGNORECASE) for pattern in patterns):
            return family
    return None


def _requirement_text(description: str) -> str:
    text = nfc(description)
    match = REQUIREMENT_HEADING.search(text)
    if match:
        tail = text[match.end():]
        next_heading = NEXT_HEADING.search(tail)
        return tail[: next_heading.start()] if next_heading else tail
    sentences = re.split(r"(?<=[.!?])\s+|[\r\n]+", text)
    selected = [
        sentence for sentence in sentences
        if re.search(r"\b(?:require|required|minimum|at least|experience|qualification)\b", sentence, re.I)
    ]
    return " ".join(selected)


def experience_range(title: str, description: str) -> tuple[float | None, float | None]:
    searchable = f"{nfc(title)}\n{_requirement_text(description)}"
    ranges: list[tuple[float, float]] = []
    for match in YEAR_RANGE.finditer(searchable):
        minimum = float(match.group("minimum"))
        maximum = float(match.group("maximum") or minimum)
        ranges.append((minimum, maximum))
    if not ranges:
        return None, None
    return max(value[0] for value in ranges), max(value[1] for value in ranges)


def seniority(title: str, description: str, minimum_years: float | None) -> str:
    if REJECT_TITLE.search(title):
        return "reject"
    if minimum_years is not None and minimum_years >= 3:
        return "reject"
    if ENTRY_MARKERS.search(f"{title} {_requirement_text(description)}"):
        return "entry"
    if minimum_years is not None and minimum_years <= 1:
        return "entry"
    if minimum_years is not None and minimum_years < 3:
        return "stretch"
    return "unknown"


def work_mode(location: str, description: str) -> str | None:
    text = match_text(f"{location} {description[:1000]}")
    if re.search(r"\bhybrid\b", text):
        return "hybrid"
    if re.search(r"\bremote\b|\bwork from home\b", text):
        return "remote"
    if re.search(r"\bon site\b|\bonsite\b", text):
        return "onsite"
    return None


def hydrate_posting(job: JobPosting) -> JobPosting:
    job.title = nfc(job.title)
    job.company = nfc(job.company)
    job.location = nfc(job.location)
    job.description = nfc(job.description)
    job.city_id = job.city_id or normalize_city(job.location)
    job.role_family = job.role_family or role_family(job.title, job.description)
    minimum, maximum = experience_range(job.title, job.description)
    job.experience_min = minimum if job.experience_min is None else job.experience_min
    job.experience_max = maximum if job.experience_max is None else job.experience_max
    job.seniority = job.seniority or seniority(job.title, job.description, job.experience_min)
    job.work_mode = job.work_mode or work_mode(job.location, job.description)
    if not job.requisition_id:
        job.requisition_id = str(job.metadata.get("requisition_id") or "") or None
    return job


def is_target_vietnam_location(location: str, allowed_city_ids: Iterable[str] = ("ho_chi_minh", "da_nang")) -> bool:
    return normalize_city(location) in set(allowed_city_ids)
