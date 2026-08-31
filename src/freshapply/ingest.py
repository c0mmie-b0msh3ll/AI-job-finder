from __future__ import annotations

from datetime import datetime
import csv
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import re
from uuid import uuid4

from .config import AppConfig, SourceConfig
from .models import JobPosting, SourcePolicy, parse_datetime, utc_now
from .sources import fetch_source
from .storage import database, entity_for_job, rebuild_dedup, upsert_job


URL = re.compile(r"https?://\S+", re.IGNORECASE)


def ingest_file(config: AppConfig, path: Path, source_name: str = "manual") -> dict:
    source = SourceConfig(
        kind="manual_import",
        board=f"{source_name}-inbox",
        company="",
        settings={"path": str(path.resolve()), "original_source": source_name},
        policy=SourcePolicy(automation_mode="user_inbox", authoritative=False),
    )
    fetched = fetch_source(source, config.request_timeout_seconds, config.user_agent)
    return _persist(config, fetched.jobs)


def ingest_text(
    config: AppConfig,
    text: str,
    *,
    source_name: str = "telegram",
    observed_at: datetime | None = None,
) -> dict:
    observed_at = observed_at or utc_now()
    urls = URL.findall(text)
    if not urls:
        raise ValueError("Inbound text must contain a public job or apply URL")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    title = next((line for line in lines if not URL.fullmatch(line)), "Imported opportunity")
    url = urls[0].rstrip(".,);]")
    external_id = sha256(f"{source_name}\n{url}".encode()).hexdigest()[:16]
    job = JobPosting(
        source=f"{source_name.casefold()}_import",
        board=f"{source_name}-inbox",
        external_id=external_id,
        company="",
        title=title[:200],
        location="",
        description=text,
        url=url,
        apply_channel="message" if source_name.casefold() in {"facebook", "linkedin", "telegram"} else "web",
        metadata={"original_source": source_name, "inbound": True},
    )
    return _persist(config, [job], observed_at)


def ingest_content(config: AppConfig, text: str, *, source_name: str = "manual") -> dict:
    """Classify user-supplied structured text without fetching the shared source."""
    stripped = text.lstrip("\ufeff\r\n ")
    rows: list[dict] | None = None
    if stripped.startswith(("[", "{")):
        try:
            payload = json.loads(stripped)
            raw_rows = payload if isinstance(payload, list) else payload.get("jobs", [payload])
            rows = [dict(row) for row in raw_rows if isinstance(row, dict)]
        except (json.JSONDecodeError, AttributeError, TypeError):
            rows = None
    elif "\n" in stripped and "," in stripped.splitlines()[0]:
        candidate = list(csv.DictReader(StringIO(stripped)))
        if candidate and {key.casefold() for key in candidate[0]} & {"url", "external_url", "source_url"}:
            rows = [dict(row) for row in candidate]
    if rows is None:
        return ingest_text(config, text, source_name=source_name)

    jobs: list[JobPosting] = []
    for index, row in enumerate(rows, start=1):
        url = str(row.get("external_url") or row.get("url") or row.get("source_url") or "").strip()
        title = str(row.get("title") or "").strip()
        if not url or not title:
            continue
        original_source = str(row.get("source") or source_name or "manual")
        external_id = str(row.get("external_id") or "").strip() or sha256(
            f"{url}\n{title}".encode()
        ).hexdigest()[:16]
        jobs.append(JobPosting(
            source=f"{original_source.casefold()}_import", board=f"{source_name}-inbox",
            external_id=external_id, company=str(row.get("company") or "").strip(),
            title=title, location=str(row.get("location") or "").strip(),
            description=str(row.get("description") or row.get("text") or "").strip(),
            url=url, apply_url=str(row.get("apply_url") or row.get("external_url") or "").strip() or None,
            source_published_at=parse_datetime(row.get("posted_at") or row.get("date_posted")),
            deadline_at=parse_datetime(row.get("deadline")),
            apply_channel="message" if original_source.casefold() in {"facebook", "linkedin"} else "web",
            metadata={"original_source": original_source, "import_row": index, "inbound": True},
        ))
    if not jobs:
        raise ValueError("Structured import contains no rows with both title and URL")
    return _persist(config, jobs)


def _persist(config: AppConfig, jobs: list[JobPosting], observed_at: datetime | None = None) -> dict:
    observed_at = observed_at or utc_now()
    scan_id = str(uuid4())
    inserted = []
    with database(config.database) as connection:
        for job in jobs:
            event = upsert_job(connection, job, scan_id, observed_at)
            inserted.append({"job_key": job.key, "event": event})
        dedup = rebuild_dedup(connection)
        for item in inserted:
            item["entity_id"] = entity_for_job(connection, item["job_key"])
    return {"ingested": len(inserted), "jobs": inserted, "dedup": dedup}
