from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from freshapply.models import JobPosting
from freshapply.storage import (
    close_missing,
    database,
    get_job,
    list_jobs,
    rebuild_dedup,
    upsert_job,
)


def job(description="Python role"):
    return JobPosting(
        source="greenhouse",
        board="acme",
        external_id="1",
        company="Acme",
        title="AI Engineer",
        location="Remote",
        description=description,
        url="https://example.test/1",
    )


class StorageTests(unittest.TestCase):
    def test_lifecycle_new_changed_closed_reopened(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "jobs.db"
            now = datetime(2026, 8, 22, tzinfo=timezone.utc)
            with database(path) as connection:
                self.assertEqual(upsert_job(connection, job(), "scan-1", now), "new")
                self.assertEqual(upsert_job(connection, job(), "scan-2", now), "unchanged")
                self.assertEqual(
                    upsert_job(connection, job("Python and PostgreSQL"), "scan-3", now),
                    "changed",
                )
                closed = close_missing(
                    connection, "greenhouse", "acme", "scan-4", now + timedelta(hours=1)
                )
                self.assertEqual(closed, ["greenhouse:acme:1"])
                self.assertEqual(
                    upsert_job(
                        connection,
                        job("Python and PostgreSQL"),
                        "scan-5",
                        now + timedelta(hours=2),
                    ),
                    "reopened",
                )
            with database(path) as connection:
                record = get_job(connection, "greenhouse:acme:1")
                self.assertEqual(record["status"], "active")
                self.assertEqual(record["first_seen_at"], now.isoformat())

    def test_cross_source_dedup_uses_official_url_and_keeps_direct_source(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "jobs.db"
            now = datetime(2026, 8, 22, tzinfo=timezone.utc)
            direct = job()
            imported = JobPosting(
                source="linkedin_import",
                board="inbox",
                external_id="99",
                company="Acme Ltd",
                title="AI Engineer",
                location="Remote",
                description="Python role",
                url="https://example.test/1?utm_source=linkedin",
                apply_url="https://example.test/1?utm_source=linkedin",
            )
            with database(path) as connection:
                upsert_job(connection, direct, "scan-1", now)
                upsert_job(connection, imported, "scan-1", now)
                result = rebuild_dedup(connection)
                visible = list_jobs(connection)
                all_jobs = list_jobs(connection, include_duplicates=True)
            self.assertEqual(result["duplicates"], 1)
            self.assertEqual([item["job_key"] for item in visible], [direct.key])
            self.assertEqual(len(all_jobs), 2)


if __name__ == "__main__":
    unittest.main()
