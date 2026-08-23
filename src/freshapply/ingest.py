from __future__ import annotations

from datetime import datetime
from hashlib import sha256
from pathlib import Path
import re
from uuid import uuid4

from .config import AppConfig, SourceConfig
from .models import JobPosting, SourcePolicy, utc_now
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
