from datetime import datetime, timezone
import unittest

from freshapply.config import Preferences
from freshapply.models import JobPosting
from freshapply.packets import build_packet, select_facts
from freshapply.ranking import rank_job


class RankingPacketTests(unittest.TestCase):
    def setUp(self):
        self.job = JobPosting(
            source="ashby",
            board="acme",
            external_id="42",
            company="Acme",
            title="Machine Learning Engineer",
            location="Remote, APAC",
            description="Build Python retrieval systems with PostgreSQL and Docker.",
            url="https://example.test/42",
        )
        self.vault = {
            "identity": {"name": "A Candidate", "email": "a@example.test"},
            "summary": "Engineer building reliable systems.",
            "skills": ["Python", "PostgreSQL", "Docker", "Rust"],
            "facts": [
                {
                    "id": "fact-retrieval",
                    "section": "Projects",
                    "heading": "Search",
                    "text": "Built a retrieval service in Python and PostgreSQL.",
                    "tags": ["retrieval", "python", "postgresql"],
                },
                {
                    "id": "fact-unrelated",
                    "section": "Projects",
                    "heading": "Other",
                    "text": "Painted landscape studies.",
                    "tags": ["painting"],
                },
            ],
        }
        self.preferences = Preferences(
            target_titles=["machine learning engineer"],
            locations=["remote"],
            minimum_score=60,
            fresh_hours=24,
        )

    def test_explainable_high_fit_score(self):
        now = datetime(2026, 8, 22, tzinfo=timezone.utc)
        match = rank_job(self.job, self.preferences, self.vault, now, now)
        self.assertTrue(match.eligible)
        self.assertEqual(match.score, 86)
        self.assertIn("Python", match.matched_skills)

    def test_excluded_term_is_hard_filter(self):
        preferences = Preferences(excluded_terms=["retrieval systems"])
        match = rank_job(
            self.job,
            preferences,
            self.vault,
            datetime(2026, 8, 22, tzinfo=timezone.utc),
            datetime(2026, 8, 22, tzinfo=timezone.utc),
        )
        self.assertFalse(match.eligible)
        self.assertEqual(match.score, 0)

    def test_packet_contains_only_relevant_evidence(self):
        now = datetime(2026, 8, 22, tzinfo=timezone.utc)
        match = rank_job(self.job, self.preferences, self.vault, now, now)
        selected = select_facts(self.job, self.vault)
        self.assertEqual([fact["id"] for fact in selected], ["fact-retrieval"])
        packet = build_packet(self.job, match, self.vault, now.isoformat())
        self.assertIn("fact-retrieval", packet)
        self.assertNotIn("fact-unrelated", packet)

    def test_personalized_hard_filters(self):
        now = datetime(2026, 8, 22, tzinfo=timezone.utc)
        preferences = Preferences(
            target_titles=["ai engineer"],
            locations=["da nang", "ho chi minh"],
            strict_location=True,
            remote_ok=False,
            excluded_title_terms=["senior"],
            minimum_title_match_score=30,
            maximum_required_years=3,
        )

        senior = JobPosting(
            source="greenhouse",
            board="acme",
            external_id="senior",
            company="Acme",
            title="Senior AI Engineer",
            location="Da Nang, Vietnam",
            description="Python and PyTorch",
            url="https://example.test/senior",
        )
        self.assertFalse(rank_job(senior, preferences, self.vault, now, now).eligible)

        wrong_location = JobPosting(
            source="greenhouse",
            board="acme",
            external_id="remote",
            company="Acme",
            title="AI Engineer",
            location="United States - Remote",
            description="Python and PyTorch",
            url="https://example.test/remote",
        )
        self.assertFalse(
            rank_job(wrong_location, preferences, self.vault, now, now).eligible
        )

        overqualified = JobPosting(
            source="greenhouse",
            board="acme",
            external_id="years",
            company="Acme",
            title="AI Engineer",
            location="Ho Chi Minh City, Vietnam",
            description="Requires 5+ years of machine learning experience.",
            url="https://example.test/years",
        )
        self.assertFalse(
            rank_job(overqualified, preferences, self.vault, now, now).eligible
        )

    def test_short_skill_does_not_match_inside_words(self):
        now = datetime(2026, 8, 22, tzinfo=timezone.utc)
        vault = {"skills": ["C", "C#", "AWS"]}
        job = JobPosting(
            source="greenhouse",
            board="acme",
            external_id="tokens",
            company="Acme",
            title="AI Engineer",
            location="Remote",
            description="Build scalable machine learning services on AWS.",
            url="https://example.test/tokens",
        )
        match = rank_job(job, Preferences(target_titles=["ai engineer"]), vault, now, now)
        self.assertEqual(match.matched_skills, ["AWS"])

    def test_initial_scan_uses_older_source_date_for_freshness(self):
        now = datetime(2026, 8, 22, tzinfo=timezone.utc)
        job = JobPosting(
            source="greenhouse",
            board="acme",
            external_id="old",
            company="Acme",
            title="AI Engineer",
            location="Remote",
            description="Python",
            url="https://example.test/old",
            source_published_at=datetime(2026, 8, 1, tzinfo=timezone.utc),
        )
        match = rank_job(
            job,
            Preferences(target_titles=["ai engineer"], fresh_hours=24),
            {"skills": ["Python"]},
            now,
            now,
        )
        self.assertTrue(any(reason.endswith("(+0)") for reason in match.reasons))
        self.assertTrue(any(reason.startswith("Source dated") for reason in match.reasons))


if __name__ == "__main__":
    unittest.main()
