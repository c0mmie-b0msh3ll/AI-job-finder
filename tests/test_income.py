from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from freshapply.config import AppConfig, Preferences
from freshapply.income import (
    import_income_opportunity,
    income_payload,
    run_income_scan,
    scam_flags,
)
from freshapply.storage import database


class IncomeRadarTests(unittest.TestCase):
    def config(self, root: Path) -> AppConfig:
        vault = root / "vault.json"
        vault.write_text(json.dumps({
            "identity": {},
            "skills": ["Python", "FastAPI", "Machine Learning"],
            "facts": [{
                "id": "evidence_python",
                "text": "Built Python and FastAPI services",
                "tags": ["Python", "FastAPI"],
            }],
        }), encoding="utf-8")
        return AppConfig(
            database=root / "freshapply.db",
            output_directory=root / "packets",
            career_vault=vault,
            request_timeout_seconds=5,
            user_agent="FreshApply tests",
            sources=[],
            preferences=Preferences(),
            localhost_port=0,
        )

    def test_scam_shield_normalizes_vietnamese_and_blocks_high_risk_patterns(self):
        self.assertIn("upfront_payment", scam_flags("Nộp cọc 500k để nhận nhiệm vụ"))
        flags = scam_flags("Cho thuê tài khoản ngân hàng để nhận và chuyển tiền hộ")
        self.assertIn("identity_or_account_rental", flags)
        self.assertIn("money_mule", flags)
        self.assertEqual(scam_flags("Dạy Python online, thanh toán sau mỗi buổi"), [])

    def test_skill_matching_ignores_javascript_shell_and_short_substrings(self):
        with TemporaryDirectory() as temporary:
            config = self.config(Path(temporary))

            def fixture_page(url: str, _timeout: int, _user_agent: str) -> str:
                if "oneforma" in url:
                    return "Vietnam Maps Evaluate React data application shell"
                if "outlier" in url:
                    return "Vietnamese Coding weekly React data application shell"
                return "coding remote React data application shell"

            with patch("freshapply.income._fetch_text", side_effect=fixture_page):
                run_income_scan(config)
            payload = income_payload(config)
            maps = next(item for item in payload["opportunities"] if item["platform"] == "OneForma")
            self.assertNotIn("FastAPI", maps["matched_skills"])
            self.assertNotIn("Python", maps["matched_skills"])

    def test_scan_persists_separate_real_source_candidates_and_progress_data(self):
        with TemporaryDirectory() as temporary:
            config = self.config(Path(temporary))

            def fixture_page(url: str, _timeout: int, _user_agent: str) -> str:
                if "oneforma" in url:
                    return "Vietnam Maps Evaluate local search results flexible schedule"
                if "outlier" in url:
                    return "Vietnamese Coding expertise weekly payout flexible remote"
                return "Solve coding problems for AI training remote and flexible"

            with patch("freshapply.income._fetch_text", side_effect=fixture_page):
                result = run_income_scan(config)

            self.assertEqual(len(result["observed"]), 3)
            self.assertEqual(result["warnings"], [])
            self.assertEqual(result["safe_count"], 3)
            payload = income_payload(config)
            self.assertEqual(payload["counts"]["safe"], 3)
            self.assertEqual(payload["counts"]["fast"], 1)
            self.assertEqual({item["platform"] for item in payload["opportunities"]}, {
                "OneForma", "Outlier", "CrowdGen by Appen",
            })
            with database(config.database) as connection:
                self.assertEqual(connection.execute("select count(*) from jobs").fetchone()[0], 0)
                self.assertEqual(connection.execute(
                    "select count(*) from schema_migrations where version=7"
                ).fetchone()[0], 1)

    def test_user_import_stays_separate_and_scam_content_is_blocked(self):
        with TemporaryDirectory() as temporary:
            config = self.config(Path(temporary))
            safe = import_income_opportunity(
                config,
                "Sửa bug Python FastAPI cho khách Việt Nam\n"
                "https://www.vlance.vn/viec-lam-python\n500000 VND/task · trả hàng tuần",
            )
            self.assertFalse(safe["risk_flags"])

            blocked = import_income_opportunity(
                config,
                "Việc online: nộp cọc 500000 VND rồi nạp tiền làm nhiệm vụ, cam kết thu nhập",
            )
            self.assertIn("upfront_payment", blocked["risk_flags"])
            self.assertIn("recharge_task", blocked["risk_flags"])
            self.assertEqual(blocked["score"], 0)

            payload = income_payload(config)
            self.assertEqual(payload["counts"]["safe"], 1)
            self.assertEqual(payload["counts"]["blocked"], 1)
            blocked_row = next(item for item in payload["opportunities"] if item["opportunity_id"] == blocked["opportunity_id"])
            self.assertEqual(blocked_row["status"], "blocked")


if __name__ == "__main__":
    unittest.main()
