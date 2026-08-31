from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from pypdf import PdfReader

from freshapply.config import AppConfig, Preferences
from freshapply.models import JobPosting
from freshapply.local_api import start_local_api
from freshapply.events import create_task, emit_task, events_after, list_tasks
from freshapply.ingest import ingest_content
from freshapply.normalization import experience_range, hydrate_posting, normalize_city
from freshapply.ranking import rank_job
from freshapply.resume import prepare_resume, render_resume, select_profile_facts, validate_rewrites
from freshapply.sources import _topdev_keyword_match
from freshapply.sources import _posting_from_schema
from freshapply.config import SourceConfig
from freshapply.storage import close_missing, database, rebuild_dedup, split_entity_source, upsert_job


NOW = datetime(2026, 8, 23, tzinfo=timezone.utc)


class RadarV2AcceptanceTests(unittest.TestCase):
    def test_location_aliases_keep_intel_hcm_internship(self):
        job = hydrate_posting(JobPosting(
            source="workday", board="intel", external_id="JR1", company="Intel",
            title="AI Software Intern", location="Ho_Chi_Minh_City, Vietnam",
            description="Final-year student. Python and machine learning.",
            url="https://intel.test/JR1", source_published_at=NOW,
        ))
        self.assertEqual(normalize_city(job.location), "ho_chi_minh")
        result = rank_job(
            job,
            Preferences(
                target_titles=["ai software intern"], locations=["ho chi minh"],
                strict_location=True, minimum_score=0,
            ),
            {"skills": ["Python", "Machine Learning"]},
            NOW,
            NOW,
        )
        self.assertTrue(result.eligible)
        self.assertNotEqual(result.bucket, "C")

    def test_topdev_ai_keyword_obeys_slug_boundary(self):
        self.assertTrue(_topdev_keyword_match("https://topdev.vn/detail-jobs/ai-engineer-acme-1", "ai-"))
        self.assertFalse(_topdev_keyword_match("https://topdev.vn/detail-jobs/chuyen-vien-tai-chinh-ngan-hang-1", "ai-"))

    def test_senior_and_three_year_minimum_are_rejected(self):
        preferences = Preferences(target_titles=["ai engineer"], minimum_score=0)
        vault = {"skills": ["Python"]}
        senior = JobPosting(
            source="greenhouse", board="a", external_id="1", company="A",
            title="Mid-level AI Engineer", location="Da Nang",
            description="Python", url="https://a.test/1",
        )
        years = JobPosting(
            source="greenhouse", board="a", external_id="2", company="A",
            title="AI Engineer", location="Da Nang",
            description="Requirements:\nAt least 3 years of machine learning experience. Company founded 20 years ago.",
            url="https://a.test/2",
        )
        self.assertFalse(rank_job(senior, preferences, vault, NOW, NOW).eligible)
        self.assertFalse(rank_job(years, preferences, vault, NOW, NOW).eligible)
        self.assertEqual(experience_range("AI Engineer", "Company has 20 years of success."), (None, None))

    def test_plain_mid_title_is_rejected_before_prewarm(self):
        job = JobPosting(
            source="topdev", board="topdev", external_id="mid-1", company="A",
            title="Mid DevOps Engineer for AI Platform", location="Ho Chi Minh City",
            description="Python, Docker, CI/CD", url="https://a.test/mid-1",
        )
        result = rank_job(
            job, Preferences(target_titles=["devops engineer"], minimum_score=0),
            {"skills": ["Python", "Docker"]}, NOW, NOW,
        )
        self.assertFalse(result.eligible)
        self.assertEqual(result.bucket, "C")
        self.assertIn("Mid", result.blockers[0])

    def test_persisted_task_events_replay_with_real_progress(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            vault_path = root / "vault.json"
            vault_path.write_text(json.dumps({"identity": {}, "facts": [], "skills": []}), encoding="utf-8")
            config = AppConfig(
                database=root / "freshapply.db", output_directory=root / "packets",
                career_vault=vault_path, request_timeout_seconds=5, user_agent="test",
                sources=[], preferences=Preferences(), localhost_port=0,
            )
            task_id = create_task(config, "scan")
            emit_task(
                config, task_id, "scan.source.completed",
                {"source": "greenhouse", "fetched": 4},
                phase="fetching", status="running",
                progress={"mode": "determinate", "completed": 1, "total": 2, "unit": "sources"},
            )
            epoch, replay = events_after(config, 0)
            self.assertTrue(epoch.startswith("db_"))
            self.assertEqual([item["event_type"] for item in replay], ["task.created", "scan.source.completed"])
            snapshot = list_tasks(config)[0]
            self.assertEqual(snapshot["progress"]["completed"], 1)
            with database(config.database) as connection:
                self.assertEqual(connection.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()[-1][0], 7)

    def test_magic_capture_ingests_all_csv_rows(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            vault_path = root / "vault.json"
            vault_path.write_text(json.dumps({"identity": {}, "facts": [], "skills": []}), encoding="utf-8")
            config = AppConfig(
                database=root / "freshapply.db", output_directory=root / "packets",
                career_vault=vault_path, request_timeout_seconds=5, user_agent="test",
                sources=[], preferences=Preferences(), localhost_port=0,
            )
            result = ingest_content(
                config,
                "title,company,url,location\nAI Intern,A,https://a.test/1,Da Nang\nML Intern,B,https://b.test/2,HCM\n",
                source_name="ui_inbox",
            )
            self.assertEqual(result["ingested"], 2)
            self.assertEqual(len({item["entity_id"] for item in result["jobs"]}), 2)

    def test_partial_scan_never_closes_and_two_complete_scans_do(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "jobs.db"
            job = JobPosting(
                source="greenhouse", board="a", external_id="1", company="A",
                title="AI Intern", location="Da Nang", description="Python", url="https://a.test/1",
            )
            with database(path) as connection:
                upsert_job(connection, job, "scan-1", NOW)
                self.assertEqual(close_missing(connection, "greenhouse", "a", "partial", NOW, complete=False, required_complete_scans=2), [])
                self.assertEqual(close_missing(connection, "greenhouse", "a", "scan-2", NOW, required_complete_scans=2), [])
                self.assertEqual(close_missing(connection, "greenhouse", "a", "scan-3", NOW, required_complete_scans=2), [job.key])

    def test_five_vietnam_seed_fixtures_normalize_and_dedup(self):
        root = Path(__file__).resolve().parent
        payload = json.loads((root / "fixtures" / "vietnam_seed_jobs.json").read_text(encoding="utf-8"))
        source = SourceConfig("public_pages", "vietnam-seeds", "")
        jobs = [_posting_from_schema(item, source, item["url"]) for item in payload]
        self.assertEqual({hydrate_posting(job).city_id for job in jobs}, {"ho_chi_minh", "da_nang"})
        with TemporaryDirectory() as temporary:
            with database(Path(temporary) / "jobs.db") as connection:
                for job in jobs:
                    upsert_job(connection, job, "scan-1", NOW)
                duplicate = JobPosting(
                    source="linkedin_import", board="inbox", external_id="ave-copy",
                    company="AvePoint Vietnam", title="Junior AI Engineer", location="Da Nang",
                    description="Junior AI role using Python and machine learning.",
                    url="https://avepoint.example/jobs/8040081?utm_source=linkedin",
                    apply_url="https://avepoint.example/jobs/8040081",
                )
                upsert_job(connection, duplicate, "scan-1", NOW)
                result = rebuild_dedup(connection)
                entity_count = connection.execute(
                    "SELECT COUNT(DISTINCT entity_id) FROM job_entity_sources"
                ).fetchone()[0]
            self.assertEqual(result["duplicates"], 1)
            self.assertEqual(entity_count, 5)

    def test_manual_split_override_survives_dedup_rebuild(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "jobs.db"
            direct = JobPosting(
                source="greenhouse", board="a", external_id="1", company="A",
                title="AI Intern", location="Da Nang", description="Python " * 100,
                url="https://a.test/1",
            )
            imported = JobPosting(
                source="linkedin_import", board="inbox", external_id="2", company="A",
                title="AI Intern", location="Da Nang", description="Python " * 100,
                url="https://a.test/1?utm_source=linkedin", apply_url="https://a.test/1",
            )
            with database(path) as connection:
                upsert_job(connection, direct, "scan", NOW)
                upsert_job(connection, imported, "scan", NOW)
                rebuild_dedup(connection)
                entity_id = connection.execute(
                    "SELECT entity_id FROM job_entity_sources WHERE job_key = ?", (direct.key,)
                ).fetchone()[0]
                split_entity_source(connection, entity_id, imported.key, observed_at=NOW)
                result = rebuild_dedup(connection)
                entities = connection.execute(
                    "SELECT COUNT(DISTINCT entity_id) FROM job_entity_sources"
                ).fetchone()[0]
            self.assertEqual(result["duplicates"], 0)
            self.assertEqual(entities, 2)


class ResumeV2AcceptanceTests(unittest.TestCase):
    def _vault(self):
        return {
            "identity": {"name": "Dinh Danh Nam", "email": "nam@example.test", "phone": "+84 1", "location": "Da Nang"},
            "summary": "Computer Science student focused on artificial intelligence and reliable software.",
            "skills": ["Python", "TensorRT", "FAISS"],
            "facts": [
                {"id": "edu-ai-major", "section": "Education", "heading": "BSc Computer Science", "text": "Studies Computer Science with an Artificial Intelligence major.", "tags": ["ai"]},
                {"id": "project-face-attendance", "section": "Projects", "heading": "Facial Attendance System", "text": "Deployed one facial attendance project on NVIDIA edge devices using TensorRT and FAISS.", "tags": ["edge ai", "TensorRT", "FAISS"]},
                {"id": "project-fairy-tale", "section": "Projects", "heading": "AI Story Project", "text": "Built an AI story project in Python.", "tags": ["Python"]},
            ],
            "approved_answers": {},
        }

    def test_invented_metric_is_rejected_and_edge_project_is_unique(self):
        vault = self._vault()
        job = hydrate_posting(JobPosting(
            source="greenhouse", board="a", external_id="1", company="A",
            title="Edge AI Intern", location="Da Nang", description="Python TensorRT", url="https://a.test/1",
        ))
        selected = select_profile_facts(job, vault, "AI_ML_EDGE")
        self.assertEqual(sum(fact["id"] == "project-face-attendance" for fact in selected), 1)
        rewrites = [{"fact_id": "project-face-attendance", "text": "Improved inference by 99%.", "evidence_ids": ["project-face-attendance"]}]
        self.assertEqual(validate_rewrites(rewrites, selected, vault), [])

    def test_chrome_renderer_matches_source_format_and_stays_readable(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            vault_path = root / "vault.json"
            vault_path.write_text(json.dumps(self._vault()), encoding="utf-8")
            config = AppConfig(
                database=root / "freshapply.db",
                output_directory=root / "packets",
                career_vault=vault_path,
                request_timeout_seconds=5,
                user_agent="test",
                sources=[],
                preferences=Preferences(),
            )
            job = JobPosting(
                source="greenhouse", board="a", external_id="1", company="A",
                title="Edge AI Intern", location="Da Nang", description="Python TensorRT", url="https://a.test/1",
            )
            with database(config.database) as connection:
                upsert_job(connection, job, "scan-1", NOW)
                entity_id = connection.execute("SELECT entity_id FROM job_entity_sources WHERE job_key = ?", (job.key,)).fetchone()[0]
            artifact = prepare_resume(config, entity_id, use_llm=False)
            rendered = render_resume(config, artifact["artifact_id"])
            self.assertEqual(rendered["pages"], 2)
            self.assertGreater(Path(rendered["pdf"]).stat().st_size, 1000)
            extracted = " ".join(page.extract_text() or "" for page in PdfReader(rendered["pdf"]).pages)
            for section in ("PROFILE", "EXPERIENCE", "EDUCATION", "PROJECTS", "SKILLS"):
                self.assertIn(section, extracted)
            self.assertIn("Python", extracted)
            self.assertIn("TensorRT", extracted)
            self.assertNotIn("Evidence manifest", extracted)


class ExtensionSafetyTests(unittest.TestCase):
    def test_manifest_permissions_and_no_submit_or_cookie_automation(self):
        root = Path(__file__).resolve().parents[1]
        manifest = json.loads((root / "extension" / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(set(manifest["permissions"]), {"activeTab", "scripting"})
        self.assertEqual(manifest["host_permissions"], ["http://127.0.0.1/*"])
        content = (root / "extension" / "content.js").read_text(encoding="utf-8").casefold()
        self.assertNotIn("document.cookie", content)
        self.assertNotIn(".click()", content)
        self.assertIn('field.type === "submit"', content)

    def test_local_api_requires_token_and_explicit_submit_confirmation(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            vault_path = root / "vault.json"
            vault_path.write_text(json.dumps({"identity": {}, "facts": [], "skills": []}), encoding="utf-8")
            config = AppConfig(
                database=root / "freshapply.db", output_directory=root / "packets",
                career_vault=vault_path, request_timeout_seconds=5, user_agent="test",
                sources=[], preferences=Preferences(), localhost_port=0,
            )
            job = JobPosting(
                source="greenhouse", board="a", external_id="1", company="A",
                title="AI Intern", location="Da Nang", description="Python", url="https://a.test/1",
            )
            with database(config.database) as connection:
                upsert_job(connection, job, "scan-1", NOW)
                entity_id = connection.execute("SELECT entity_id FROM job_entity_sources").fetchone()[0]
            server = start_local_api(config)
            try:
                port = server.server_address[1]
                token = (root / "session-token").read_text(encoding="utf-8")
                with self.assertRaises(HTTPError) as unauthorized:
                    urlopen(f"http://127.0.0.1:{port}/v1/entity/{entity_id}/application-profile")
                self.assertEqual(unauthorized.exception.code, 401)
                request = Request(
                    f"http://127.0.0.1:{port}/v1/application/confirm-submitted",
                    data=json.dumps({"entity_id": entity_id, "confirmed": False}).encode(),
                    headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                )
                with self.assertRaises(HTTPError) as unconfirmed:
                    urlopen(request)
                self.assertEqual(unconfirmed.exception.code, 409)
                challenge_request = Request(
                    f"http://127.0.0.1:{port}/v1/pairing/challenges",
                    data=b"{}",
                    headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                )
                challenge = json.loads(urlopen(challenge_request).read())["data"]
                extension_origin = "chrome-extension://freshapply-test"
                redeem_request = Request(
                    f"http://127.0.0.1:{port}/v1/pairing/redeem",
                    data=json.dumps({"challenge_id": challenge["challenge_id"], "code": challenge["code"]}).encode(),
                    headers={"Origin": extension_origin, "Content-Type": "application/json"},
                )
                pairing = json.loads(urlopen(redeem_request).read())["data"]
                profile_request = Request(
                    f"http://127.0.0.1:{port}/v1/entity/{entity_id}/application-profile",
                    headers={"Origin": extension_origin, "Authorization": f"Bearer {pairing['token']}"},
                )
                self.assertEqual(urlopen(profile_request).status, 200)
                with database(config.database) as connection:
                    self.assertEqual(connection.execute("SELECT count(*) FROM applications").fetchone()[0], 0)
                    self.assertEqual(connection.execute("SELECT count(*) FROM extension_pairings").fetchone()[0], 1)
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
