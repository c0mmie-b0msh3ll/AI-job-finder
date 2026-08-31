from __future__ import annotations

import json
import io
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from docx import Document
from pypdf import PdfWriter

from freshapply.config import AppConfig, Preferences, SourceConfig
from freshapply.models import JobPosting, SourcePolicy, utc_now
from freshapply.onboarding import (
    OnboardingInput, answer_onboarding, compute_user_match_scan, confirm_onboarding,
    get_member_profile, location_matches_target, profile_discovery_sources, start_onboarding,
)
from freshapply.events import create_task, emit_task, events_after, get_task, list_tasks
from freshapply.storage import database, upsert_job


class OnboardingTests(unittest.TestCase):
    def setUp(self):
        self.llm_env = patch.dict(os.environ, {
            "FRESHAPPLY_LLM_BASE_URL": "",
            "FRESHAPPLY_LLM_API_KEY": "",
            "FRESHAPPLY_LLM_MODEL": "",
        })
        self.llm_env.start()

    def tearDown(self):
        self.llm_env.stop()

    def config(self, root: Path) -> AppConfig:
        vault = root / "vault.json"
        vault.write_text(json.dumps({"identity": {}, "facts": [], "skills": []}), encoding="utf-8")
        return AppConfig(
            database=root / "freshapply.db", output_directory=root / "packets",
            career_vault=vault, request_timeout_seconds=5, user_agent="test",
            sources=[], preferences=Preferences(), localhost_port=0,
        )

    def test_prompt_asks_only_missing_required_target_then_confirms(self):
        with TemporaryDirectory() as temporary:
            config = self.config(Path(temporary))
            session = start_onboarding(
                config, "user-a",
                OnboardingInput(kind="prompt", text="Mình là sinh viên AI, đang tìm AI/ML internship. Có dự án Python và FastAPI."),
            )
            self.assertEqual(session["status"], "needs_clarification")
            self.assertEqual(session["missing_fields"], ["locations"])
            session = answer_onboarding(config, "user-a", session["session_id"], "Đà Nẵng hoặc remote tại Việt Nam")
            self.assertEqual(session["status"], "review_ready")
            target = session["extracted"]["target"]
            profile = confirm_onboarding(config, "user-a", session["session_id"], target)
            self.assertEqual(profile["onboarding_status"], "complete")
            self.assertEqual(profile["profile_version"], 1)
            self.assertIn("Đà Nẵng", profile["target"]["locations"])

    def test_location_matching_uses_canonical_city_not_display_accents(self):
        self.assertTrue(location_matches_target(
            {"location": "Da Nang, Da Nang, Vietnam", "city_id": "da_nang", "work_mode": None},
            ["Đà Nẵng"],
        ))
        self.assertTrue(location_matches_target(
            {"location": "Vietnam, Ho_Chi_Minh_City", "city_id": "ho_chi_minh", "work_mode": None},
            ["TP.HCM"],
        ))
        self.assertFalse(location_matches_target(
            {"location": "Vietnam, Ho_Chi_Minh_City", "city_id": "ho_chi_minh", "work_mode": None},
            ["Đà Nẵng"],
        ))

    def test_remote_and_vietnam_wide_targets_remain_explicit(self):
        remote_job = {"location": "Remote - APAC", "city_id": None, "work_mode": "remote"}
        onsite_job = {"location": "Da Nang, Vietnam", "city_id": "da_nang", "work_mode": "onsite"}
        self.assertTrue(location_matches_target(remote_job, ["Remote Việt Nam"]))
        self.assertFalse(location_matches_target(onsite_job, ["Remote Việt Nam"]))
        self.assertTrue(location_matches_target(onsite_job, ["Toàn Việt Nam"]))

    def test_review_edit_increments_version_and_invalidates_old_target(self):
        with TemporaryDirectory() as temporary:
            config = self.config(Path(temporary))
            first = start_onboarding(config, "user-b", OnboardingInput(
                kind="prompt", text="Junior Python backend engineer looking for jobs in Ho Chi Minh City. Built FastAPI services.",
            ))
            self.assertEqual(first["status"], "review_ready")
            confirm_onboarding(config, "user-b", first["session_id"], first["extracted"]["target"])
            second = start_onboarding(config, "user-b", OnboardingInput(
                kind="prompt", text="Fresher MLOps engineer seeking remote Vietnam roles with AWS and Docker experience.",
            ))
            confirm_onboarding(config, "user-b", second["session_id"], second["extracted"]["target"])
            profile = get_member_profile(config, "user-b")
            self.assertEqual(profile["profile_version"], 2)
            self.assertEqual(profile["target"]["level"], "fresher")

    def test_upload_rejects_invalid_mime_and_signature(self):
        with TemporaryDirectory() as temporary:
            config = self.config(Path(temporary))
            with self.assertRaisesRegex(ValueError, "PDF hoặc DOCX"):
                start_onboarding(config, "user-c", OnboardingInput(
                    kind="cv", filename="cv.txt", content_type="text/plain", content=b"hello",
                ))
            with self.assertRaisesRegex(ValueError, "PDF hợp lệ"):
                start_onboarding(config, "user-c", OnboardingInput(
                    kind="cv", filename="cv.pdf", content_type="application/pdf", content=b"not pdf",
                ))

    def test_task_snapshots_and_events_are_scoped_to_owner(self):
        with TemporaryDirectory() as temporary:
            config = self.config(Path(temporary))
            start_onboarding(
                config, "user-a", OnboardingInput(
                    kind="prompt", text="AI internship in Da Nang with Python project experience."
                ),
            )
            start_onboarding(
                config, "user-b", OnboardingInput(
                    kind="prompt", text="Junior backend role in Ho Chi Minh City with FastAPI experience."
                ),
            )
            task_id = create_task(config, "onboarding_match", user_id="user-a", context_id="session-a")
            emit_task(config, task_id, "match.candidate.observed", {"candidate": {"title": "Real job"}})
            self.assertIsNotNone(get_task(config, task_id, user_id="user-a"))
            self.assertIsNone(get_task(config, task_id, user_id="user-b"))
            self.assertEqual([task["task_id"] for task in list_tasks(config, user_id="user-a")], [task_id])
            self.assertEqual(list_tasks(config, user_id="user-b"), [])
            self.assertEqual(len(events_after(config, 0, user_id="user-a")[1]), 2)
            self.assertEqual(events_after(config, 0, user_id="user-b")[1], [])

    def test_each_required_target_field_is_clarified_independently(self):
        cases = {
            "roles": "Mình muốn tìm internship ở Đà Nẵng và từng xây một sản phẩm hoàn chỉnh.",
            "locations": "Mình đang tìm AI/ML internship và từng làm Computer Vision bằng Python.",
            "level": "Mình muốn làm AI/ML ở Đà Nẵng và đã có dự án Python với OpenCV.",
        }
        with TemporaryDirectory() as temporary:
            config = self.config(Path(temporary))
            for index, (missing, text) in enumerate(cases.items()):
                with self.subTest(missing=missing):
                    session = start_onboarding(
                        config, f"required-{index}", OnboardingInput(kind="prompt", text=text)
                    )
                    self.assertEqual(session["missing_fields"], [missing])
                    self.assertEqual(len(session["questions"]), 1)

    def test_docx_upload_parses_and_scanned_pdf_has_clear_fallback(self):
        with TemporaryDirectory() as temporary:
            config = self.config(Path(temporary))
            document = Document()
            document.add_paragraph("Alex Nguyen")
            document.add_paragraph(
                "Junior Python backend engineer seeking remote Vietnam roles. "
                "Built and maintained FastAPI services with PostgreSQL, Docker, tests, and deployment workflows."
            )
            docx = io.BytesIO()
            document.save(docx)
            session = start_onboarding(config, "docx-user", OnboardingInput(
                kind="cv", filename="resume.docx",
                content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                content=docx.getvalue(),
            ))
            self.assertEqual(session["status"], "review_ready")
            blank_pdf = io.BytesIO()
            writer = PdfWriter()
            writer.add_blank_page(width=595, height=842)
            writer.write(blank_pdf)
            with self.assertRaisesRegex(ValueError, "text-based"):
                start_onboarding(config, "pdf-user", OnboardingInput(
                    kind="cv", filename="scan.pdf", content_type="application/pdf",
                    content=blank_pdf.getvalue(),
                ))

    def test_upload_over_ten_megabytes_is_rejected_before_parsing(self):
        with TemporaryDirectory() as temporary:
            config = self.config(Path(temporary))
            oversized = b"%PDF-1.7\n" + (b"0" * (10 * 1024 * 1024))
            with self.assertRaisesRegex(ValueError, "10 MB"):
                start_onboarding(config, "large-user", OnboardingInput(
                    kind="cv", filename="large.pdf", content_type="application/pdf", content=oversized,
                ))

    def test_cybersecurity_profile_does_not_treat_event_history_as_job_location(self):
        with TemporaryDirectory() as temporary:
            config = self.config(Path(temporary))
            session = start_onboarding(config, "cyber-user", OnboardingInput(
                kind="prompt",
                text=("Cybersecurity student with SOC, Wazuh and Suricata projects, seeking a "
                      "cybersecurity internship or entry-level role. Joined a Da Nang security event in 2024."),
            ))
            self.assertEqual(session["extracted"]["target"]["roles"], ["Cybersecurity / SOC / Application Security"])
            self.assertEqual(session["extracted"]["target"]["level"], "internship/junior")
            self.assertEqual(session["missing_fields"], ["locations"])

    def test_user_matching_uses_the_candidate_vault_not_seeded_ai_preferences(self):
        with TemporaryDirectory() as temporary:
            config = self.config(Path(temporary))
            session = start_onboarding(config, "cyber-user", OnboardingInput(
                kind="prompt",
                text=("Cybersecurity student seeking a cybersecurity internship in Da Nang. "
                      "Built a SOC lab with Wazuh SIEM, Suricata and Windows event logs."),
            ))
            confirm_onboarding(config, "cyber-user", session["session_id"], session["extracted"]["target"])
            security_job = JobPosting(
                source="itviec", board="cyber-test", external_id="security", company="Security Co",
                title="Cybersecurity Intern - SOC", location="Da Nang, Vietnam",
                description="Cybersecurity internship: Wazuh SIEM, Suricata, Windows event logs and incident response.",
                url="https://example.test/cybersecurity",
            )
            ai_job = JobPosting(
                source="itviec", board="ai-test", external_id="ai", company="AI Co",
                title="AI Engineer Intern", location="Da Nang, Vietnam",
                description="Machine learning internship with Python and computer vision.",
                url="https://example.test/ai",
            )
            with database(config.database) as connection:
                upsert_job(connection, security_job, "test-scan", utc_now())
                upsert_job(connection, ai_job, "test-scan", utc_now())
            matches = compute_user_match_scan(config, "cyber-user")["matches"]
            self.assertIn("Cybersecurity Intern - SOC", [match["title"] for match in matches])
            self.assertNotIn("AI Engineer Intern", [match["title"] for match in matches])

    def test_profile_discovery_queries_follow_the_confirmed_role(self):
        with TemporaryDirectory() as temporary:
            config = self.config(Path(temporary))
            config.sources = [
                SourceConfig("itviec", "base-itviec", "", settings={"search_urls": []}, policy=SourcePolicy(authoritative=False)),
                SourceConfig("topdev", "base-topdev", "", settings={"url_keywords": []}, policy=SourcePolicy(authoritative=False)),
            ]
            session = start_onboarding(config, "cyber-user", OnboardingInput(
                kind="prompt", text="Cybersecurity intern seeking roles in Ho Chi Minh City with SOC and SIEM experience.",
            ))
            confirm_onboarding(config, "cyber-user", session["session_id"], session["extracted"]["target"])
            sources = profile_discovery_sources(config, "cyber-user")
            itviec = next(source for source in sources if source.kind == "itviec")
            topdev = next(source for source in sources if source.kind == "topdev")
            self.assertTrue(any("cybersecurity" in url for url in itviec.settings["search_urls"]))
            self.assertIn("cybersecurity", topdev.settings["url_keywords"])
            self.assertFalse(itviec.policy.authoritative)


if __name__ == "__main__":
    unittest.main()
