from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Any

from .config import Preferences
from .models import JobPosting, MatchResult
from .normalization import hydrate_posting, match_text


TOKEN = re.compile(r"c\+\+|c#|\.net|[a-z0-9]+(?:[.-][a-z0-9]+)*")
DIRECT_SOURCES = {"greenhouse", "lever", "ashby", "workday", "career_page", "public_pages"}
HARD_SENIORITY_TITLE = re.compile(
    r"\b(?:mid|middle|mid-level|senior|sr\.?|lead|principal|staff|manager|head|director)\b",
    re.IGNORECASE,
)


def tokens(value: str) -> set[str]:
    return set(TOKEN.findall(match_text(value)))


def _phrase_present(phrase: str, text: str) -> bool:
    return match_text(phrase) in match_text(text)


def _skill_present(skill: str, text_tokens: set[str]) -> bool:
    skill_tokens = tokens(skill)
    return bool(skill_tokens) and skill_tokens.issubset(text_tokens)


def _reject(reason: str, job: JobPosting, blockers: list[str] | None = None) -> MatchResult:
    return MatchResult(
        score=0,
        eligible=False,
        reasons=[reason],
        bucket="C",
        role_family=job.role_family,
        seniority=job.seniority,
        blockers=blockers or [reason],
        components={"skills": 0, "role": 0, "seniority": 0, "location": 0, "freshness": 0, "friction": 0},
    )


def rank_job(
    job: JobPosting,
    preferences: Preferences,
    vault: dict[str, Any],
    first_seen_at: datetime,
    now: datetime | None = None,
) -> MatchResult:
    job = hydrate_posting(job)
    now = now or datetime.now(timezone.utc)
    haystack = " ".join([job.title, job.location, job.description])
    reasons: list[str] = []
    blockers: list[str] = []

    hard_title_match = HARD_SENIORITY_TITLE.search(job.title)
    if hard_title_match:
        return _reject(
            f"Seniority/title outside target: {hard_title_match.group(0)}", job
        )

    blocked_titles = [
        term for term in preferences.excluded_title_terms if _phrase_present(term, job.title)
    ]
    if blocked_titles:
        return _reject(
            f"Seniority/title outside target: {', '.join(blocked_titles)}", job
        )
    if job.seniority == "reject":
        requirement = (
            f"minimum {job.experience_min:g} years" if job.experience_min is not None
            else "mid/senior title marker"
        )
        return _reject(f"Seniority outside fresher/junior scope: {requirement}", job)

    excluded = [term for term in preferences.excluded_terms if _phrase_present(term, haystack)]
    if excluded:
        return _reject(f"Excluded term: {', '.join(excluded)}", job)
    missing = [term for term in preferences.required_terms if not _phrase_present(term, haystack)]
    if missing:
        return _reject(f"Missing required term: {', '.join(missing)}", job)

    if preferences.minimum_salary is not None and job.salary_max is not None:
        if job.salary_max < preferences.minimum_salary:
            return _reject(
                f"Maximum listed salary {job.salary_max:g} is below the configured floor", job
            )

    location_text = match_text(job.location)
    location_match = any(match_text(location) in location_text for location in preferences.locations)
    remote_match = preferences.remote_ok and job.work_mode == "remote"
    if preferences.strict_location and not (location_match or remote_match):
        return _reject(f"Location outside target: {job.location or 'unknown'}", job)

    if preferences.maximum_required_years is not None and job.experience_min is not None:
        if job.experience_min > preferences.maximum_required_years:
            return _reject(
                f"Requires {job.experience_min:g}+ years; configured maximum is "
                f"{preferences.maximum_required_years}",
                job,
            )

    # Evidence-backed skill fit: 30 points.
    skills = [str(skill) for skill in vault.get("skills", [])]
    haystack_tokens = tokens(haystack)
    matched_skills = [skill for skill in skills if _skill_present(skill, haystack_tokens)]
    skill_score = min(30, len(matched_skills) * 10)
    if matched_skills:
        reasons.append(f"Evidence skills: {', '.join(matched_skills)} (+{skill_score})")

    # Role family/title fit: 25 points. Edge AI gets the same capped family score;
    # evidence selection later enforces that it uses only one existing Edge project.
    title_tokens = tokens(job.title)
    best_title: str | None = None
    role_score = 0
    for target in preferences.target_titles:
        target_tokens = tokens(target)
        overlap = len(title_tokens & target_tokens) / max(1, len(target_tokens))
        candidate = 25 if match_text(target) in match_text(job.title) else round(22 * overlap)
        if candidate > role_score:
            role_score, best_title = candidate, target
    if not preferences.target_titles:
        role_score = 18 if job.role_family else 0
    legacy_title_score = round(role_score / 25 * 40)
    if legacy_title_score < preferences.minimum_title_match_score:
        return _reject(
            f"Title match {legacy_title_score} is below required "
            f"{preferences.minimum_title_match_score}",
            job,
        )
    if best_title:
        reasons.append(f"Role match: {best_title} (+{role_score})")

    seniority_score = {"entry": 20, "stretch": 10, "unknown": 6}.get(job.seniority or "unknown", 6)
    reasons.append(f"Seniority: {job.seniority or 'unknown'} (+{seniority_score})")
    if job.seniority == "stretch":
        blockers.append("Stretch experience requirement; human review required")

    location_score = 10 if (location_match or remote_match or not preferences.locations) else 0
    reasons.append(
        ("Preferred location" if location_match else "Remote-compatible" if remote_match else "Location needs review")
        + f" (+{location_score})"
    )

    if first_seen_at.tzinfo is None:
        first_seen_at = first_seen_at.replace(tzinfo=timezone.utc)
    freshness_reference = first_seen_at
    freshness_label = "First seen"
    if job.source_published_at is not None and job.source_published_at < freshness_reference:
        freshness_reference = job.source_published_at
        freshness_label = "Source dated"
    age_hours = max(0.0, (now - freshness_reference).total_seconds() / 3600)
    freshness_score = 8 if age_hours <= preferences.fresh_hours else 4 if age_hours <= preferences.fresh_hours * 3 else 0
    trust_score = 2 if job.source in DIRECT_SOURCES else 1
    reasons.append(f"{freshness_label} {age_hours:.1f}h ago (+{freshness_score})")
    reasons.append(f"Source trust (+{trust_score})")

    friction_score = 5 if job.apply_channel in {"web", "email", "message"} and bool(job.url) else 0
    reasons.append(f"Application friction (+{friction_score})")

    score = min(
        100,
        skill_score + role_score + seniority_score + location_score
        + freshness_score + trust_score + friction_score,
    )
    bucket = "A" if score >= 80 and not blockers else "B" if score >= 65 else "C"
    return MatchResult(
        score=score,
        eligible=score >= preferences.minimum_score,
        reasons=reasons,
        matched_skills=matched_skills,
        matched_title=best_title,
        bucket=bucket,
        role_family=job.role_family,
        seniority=job.seniority,
        blockers=blockers,
        components={
            "skills": skill_score,
            "role": role_score,
            "seniority": seniority_score,
            "location": location_score,
            "freshness": freshness_score + trust_score,
            "friction": friction_score,
        },
    )
