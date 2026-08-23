import unittest
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory

from freshapply.config import SourceConfig
from freshapply.sources import fetch_jobs


class SourceTests(unittest.TestCase):
    @patch("freshapply.sources._get_json")
    def test_greenhouse_normalization(self, get_json):
        get_json.return_value = {
            "jobs": [
                {
                    "id": 123,
                    "title": "AI Engineer",
                    "location": {"name": "Remote"},
                    "content": "<p>Build reliable Python services.</p>",
                    "absolute_url": "https://example.test/jobs/123",
                    "updated_at": "2026-08-22T01:00:00Z",
                    "departments": [],
                }
            ]
        }
        jobs = fetch_jobs(
            SourceConfig("greenhouse", "example", "Example"), 10, "test-agent"
        )
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].key, "greenhouse:example:123")
        self.assertEqual(jobs[0].description, "Build reliable Python services.")
        self.assertEqual(jobs[0].location, "Remote")

    @patch("freshapply.sources._get_json")
    def test_lever_normalization(self, get_json):
        get_json.return_value = [
            {
                "id": "abc",
                "text": "Backend Engineer",
                "categories": {"location": "Singapore", "team": "Platform"},
                "descriptionPlain": "Build APIs",
                "additionalPlain": "Python required",
                "lists": [],
                "hostedUrl": "https://jobs.lever.co/example/abc",
                "applyUrl": "https://jobs.lever.co/example/abc/apply",
                "createdAt": 1787360400000,
            }
        ]
        job = fetch_jobs(SourceConfig("lever", "example", "Example"), 10, "agent")[0]
        self.assertIn("Python required", job.description)
        self.assertEqual(job.apply_url, "https://jobs.lever.co/example/abc/apply")

    @patch("freshapply.sources._get_json")
    def test_ashby_normalization_and_stable_url_id(self, get_json):
        get_json.return_value = {
            "jobs": [
                {
                    "title": "Product Engineer",
                    "location": "Remote",
                    "descriptionHtml": "<p>Build tools &amp; products.</p>",
                    "jobUrl": "https://jobs.ashbyhq.com/acme/job-uuid",
                    "applyUrl": "https://jobs.ashbyhq.com/acme/job-uuid/application",
                    "compensation": {
                        "minValue": 100000,
                        "maxValue": 150000,
                        "currencyCode": "USD",
                    },
                }
            ]
        }
        job = fetch_jobs(SourceConfig("ashby", "acme", "Acme"), 10, "agent")[0]
        self.assertEqual(job.key, "ashby:acme:job-uuid")
        self.assertEqual(job.description, "Build tools & products.")
        self.assertEqual(job.salary_max, 150000)

    @patch("freshapply.sources._get_json")
    @patch("freshapply.sources._post_json")
    def test_workday_filters_location_and_reads_detail(self, post_json, get_json):
        post_json.return_value = {
            "total": 2,
            "jobPostings": [
                {
                    "title": "AI Engineer",
                    "externalPath": "/job/Vietnam/AI-Engineer_JR1",
                    "locationsText": "Vietnam, Ho Chi Minh City",
                },
                {
                    "title": "AI Engineer",
                    "externalPath": "/job/India/AI-Engineer_JR2",
                    "locationsText": "India, Bangalore",
                },
            ],
        }
        get_json.return_value = {
            "jobPostingInfo": {
                "title": "AI Engineer",
                "jobDescription": "<p>Build ML systems.</p>",
                "location": "Vietnam, Ho Chi Minh City",
                "startDate": "2026-08-20",
                "jobReqId": "JR1",
                "externalUrl": "https://example.wd1.myworkdayjobs.com/External/job/Vietnam/AI-Engineer_JR1",
            },
            "hiringOrganization": {"name": "Example Vietnam Ltd"},
        }
        source = SourceConfig(
            "workday",
            "example",
            "Example",
            settings={
                "base_url": "https://example.wd1.myworkdayjobs.com/External",
                "location_keywords": ["Vietnam"],
            },
        )
        jobs = fetch_jobs(source, 10, "agent")
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].external_id, "JR1")
        self.assertEqual(jobs[0].description, "Build ML systems.")

    def test_linkedin_csv_import_prefers_official_apply_url(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "linkedin.csv"
            path.write_text(
                "title,company,location,linkedin_url,external_url,description,posted_at\n"
                "ML Engineer,Acme,Ho Chi Minh,https://linkedin.com/jobs/view/123,"
                "https://jobs.acme.test/123,Build ML systems,2026-08-21\n",
                encoding="utf-8",
            )
            job = fetch_jobs(
                SourceConfig(
                    "linkedin_import",
                    "inbox",
                    "",
                    settings={"path": str(path)},
                ),
                10,
                "agent",
            )[0]
            self.assertEqual(job.external_id, "123")
            self.assertEqual(job.url, "https://jobs.acme.test/123")
            self.assertEqual(job.metadata["linkedin_url"], "https://linkedin.com/jobs/view/123")

    @patch("freshapply.sources._get_text")
    def test_topdev_uses_job_id_from_url_not_schema_identifier(self, get_text):
        get_text.side_effect = [
            '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><sitemap><loc>https://topdev.test/page.xml</loc></sitemap></sitemapindex>',
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>https://topdev.vn/detail-jobs/ai-engineer-acme-2121220</loc></url></urlset>',
            '<script type="application/ld+json">'
            '{"@type":"JobPosting","identifier":{"value":"94276"},'
            '"title":"AI Engineer","description":"Build ML",'
            '"hiringOrganization":{"name":"Acme"},'
            '"jobLocation":{"address":{"addressLocality":"Ho Chi Minh"}}}'
            '</script>',
        ]
        source = SourceConfig(
            "topdev",
            "topdev",
            "",
            settings={"sitemap_index": "https://topdev.test/index.xml"},
        )
        job = fetch_jobs(source, 10, "agent")[0]
        self.assertEqual(job.external_id, "2121220")


if __name__ == "__main__":
    unittest.main()
