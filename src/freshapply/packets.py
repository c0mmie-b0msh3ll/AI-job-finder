from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
import re
from typing import Any

from .models import JobPosting, MatchResult
from .ranking import tokens


def _fact_score(fact: dict[str, Any], job_tokens: set[str]) -> int:
    tags = tokens(" ".join(str(tag) for tag in fact.get("tags", [])))
    body = tokens(f"{fact.get('heading', '')} {fact.get('text', '')}")
    return len(tags & job_tokens) * 3 + len(body & job_tokens)


def select_facts(
    job: JobPosting, vault: dict[str, Any], *, limit: int = 10
) -> list[dict[str, Any]]:
    job_tokens = tokens(f"{job.title} {job.description}")
    scored = [(_fact_score(fact, job_tokens), index, fact) for index, fact in enumerate(vault.get("facts", []))]
    relevant = [item for item in scored if item[0] > 0]
    relevant.sort(key=lambda item: (-item[0], item[1]))
    return [item[2] for item in relevant[:limit]]


def _slug(value: str) -> str:
    value = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return value[:80] or "job"


def build_packet(
    job: JobPosting,
    match: MatchResult,
    vault: dict[str, Any],
    first_seen_at: str,
) -> str:
    identity = vault.get("identity", {})
    selected = select_facts(job, vault)
    sections: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for fact in selected:
        sections[str(fact.get("section", "Evidence"))].append(fact)

    contact = " | ".join(
        str(value)
        for value in [
            identity.get("email"),
            identity.get("phone"),
            identity.get("location"),
        ]
        if value
    )
    links = " | ".join(str(link) for link in identity.get("links", []))
    lines = [
        f"# {identity.get('name', 'Candidate')}",
        "",
        contact,
        links,
        "",
        f"## Target: {job.title} - {job.company}",
        "",
        str(vault.get("summary", "")).strip(),
        "",
        "## Relevant skills",
        "",
        ", ".join(match.matched_skills) if match.matched_skills else "No explicit skill match found; review required.",
        "",
    ]
    for section, facts in sections.items():
        lines.extend([f"## {section}", ""])
        current_heading = None
        for fact in facts:
            heading = str(fact.get("heading", "Evidence"))
            if heading != current_heading:
                lines.extend([f"### {heading}", ""])
                current_heading = heading
            lines.append(f"- {fact.get('text', '')} `[{fact.get('id', 'missing-id')}]`")
        lines.append("")

    lines.extend(
        [
            "---",
            "",
            "## Review sheet (not part of the resume)",
            "",
            f"- Job: [{job.title}]({job.url})",
            f"- Source key: `{job.key}`",
            f"- First observed: {first_seen_at}",
            f"- Fit score: {match.score}/100",
            f"- Prepared: {datetime.now(timezone.utc).isoformat()}",
            "- Evidence rule: candidate claims above come only from approved vault facts; IDs appear inline.",
            "",
            "### Score explanation",
            "",
            *[f"- {reason}" for reason in match.reasons],
            "",
            "### Required human checks",
            "",
            "- Confirm the role is still open and the location/work authorization is acceptable.",
            "- Remove inline evidence IDs before exporting the final resume.",
            "- Review every screening answer and the final form before submission.",
        ]
    )
    if not selected:
        lines.extend(
            [
                "- **No relevant career facts were selected. Do not submit until the vault is expanded or the match is rejected.**"
            ]
        )
    return "\n".join(lines).strip() + "\n"


def write_packet(output_directory: Path, job: JobPosting, content: str) -> Path:
    output_directory.mkdir(parents=True, exist_ok=True)
    filename = f"{_slug(job.company)}--{_slug(job.title)}--{_slug(job.external_id)}.md"
    path = output_directory / filename
    path.write_text(content, encoding="utf-8")
    return path
