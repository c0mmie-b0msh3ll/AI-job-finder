from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from freshapply.config import AppConfig, Preferences
from freshapply.fit import explain_fit_batch
from freshapply.models import JobPosting, utc_now
from freshapply.storage import database, entity_for_job, rebuild_dedup, upsert_job


class FitBatchTests(unittest.TestCase):
    def test_two_jobs_share_one_model_call_and_persist_cache(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            vault_path = root / "vault.json"
            vault = {
                "identity": {}, "skills": ["Python"],
                "facts": [{"id": "fact-python", "section": "Projects", "text": "Built a Python machine learning project with tested data pipelines.", "tags": ["Python"]}],
            }
            vault_path.write_text(json.dumps(vault), encoding="utf-8")
            config = AppConfig(
                database=root / "freshapply.db", output_directory=root / "packets",
                career_vault=vault_path, request_timeout_seconds=5, user_agent="test",
                sources=[], preferences=Preferences(), localhost_port=0,
            )
            jobs = [
                JobPosting(source="greenhouse", board="a", external_id=str(index), company=f"Company {index}",
                           title="AI Engineer Intern", location="Da Nang", description="Build Python machine learning systems.",
                           url=f"https://example.test/{index}")
                for index in (1, 2)
            ]
            with database(config.database) as connection:
                for job in jobs:
                    upsert_job(connection, job, "scan-1", utc_now())
                rebuild_dedup(connection)
                entity_ids = [entity_for_job(connection, job.key) for job in jobs]

            def batch_result(contexts):
                return {
                    context["entity_id"]: {
                        "summary": "Vị trí này phù hợp với nền tảng Python và dự án machine learning đã được lưu trong Career Vault của ứng viên.",
                        "evidence_points": [{"evidence_id": "fact-python", "explanation": "Dự án đã dùng Python trong một pipeline machine learning có kiểm thử."}],
                        "caution": "Cần xác nhận phạm vi mentoring và yêu cầu triển khai thực tế khi phỏng vấn.",
                        "provider": "groq", "model": "test-model",
                    }
                    for context in contexts
                }

            with patch("freshapply.fit._groq_explanations", side_effect=batch_result) as model_call:
                first = explain_fit_batch(config, entity_ids, user_id="user-a", vault_override=vault)
                second = explain_fit_batch(config, entity_ids, user_id="user-a", vault_override=vault)
            self.assertEqual(model_call.call_count, 1)
            self.assertEqual(set(first), set(entity_ids))
            self.assertEqual(first, second)
            with database(config.database) as connection:
                self.assertEqual(connection.execute(
                    "SELECT COUNT(*) FROM fit_explanations WHERE user_id='user-a'"
                ).fetchone()[0], 2)


if __name__ == "__main__":
    unittest.main()
