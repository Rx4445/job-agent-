import csv
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from daily_sweep import run_daily_sweep
from db import get_todo_items, init_db, upsert_application


class TestDailySweep(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.temp_dir, "test_sweep.db")
        self.todo_csv = os.path.join(self.temp_dir, "todo_queue.csv")
        self.brief_md = os.path.join(self.temp_dir, "todo_today.md")
        self.telemetry_csv = os.path.join(self.temp_dir, "sweep_telemetry.csv")
        self.log_file = os.path.join(self.temp_dir, "daily_sweep.log")
        init_db(self.db_path)

    def tearDown(self):
        for name in os.listdir(self.temp_dir):
            os.remove(os.path.join(self.temp_dir, name))
        os.rmdir(self.temp_dir)

    @patch("daily_sweep._prepare_single_job_packet", new_callable=AsyncMock)
    @patch("daily_sweep.sweep_watchlist", new_callable=AsyncMock)
    @patch("daily_sweep.async_sync_email_tracker", new_callable=AsyncMock)
    async def test_run_daily_sweep_prepares_capped_packets_and_exports(
        self, mock_tracker, mock_sweep, mock_prep
    ):
        mock_tracker.return_value = {"fetched": 10, "classified": 1, "inserted": 1, "updated": 0}
        upsert_application(
            company="Composio",
            role="APM - integrations",
            status="Assessment",
            email_date="2026-12-24",
            notes="Take-home submitted",
            db_path=self.db_path,
        )
        mock_sweep.return_value = [
            {
                "id": "1",
                "company": "Sarvam",
                "title": "Deployment Engineer",
                "location": "Bengaluru",
                "url": "https://jobs.ashbyhq.com/sarvam/1",
                "discovery_score": 55,
                "discovery_tags": ["TIER-1-NICHE", "INDIA"],
                "required_min_yoe": 1,
                "raw_content": "Python APIs",
            },
            {
                "id": "2",
                "company": "SigNoz",
                "title": "Backend Engineer",
                "location": "Remote - India",
                "url": "https://jobs.ashbyhq.com/signoz/2",
                "discovery_score": 48,
                "discovery_tags": ["TIER-2-CORE", "INDIA"],
                "required_min_yoe": 2,
                "raw_content": "Python APIs",
            },
        ]
        mock_prep.return_value = {
            "score": "80.0%",
            "cover_letter_pdf": "applications/sarvam.pdf",
            "resume_pdf": "applications/Aarya_Pradhan_Resume.pdf",
            "outreach_packet": "applications/sarvam_outreach.md",
            "gmail_draft": "Yes",
            "notes": "Auditor 9/10",
        }

        summary = await run_daily_sweep(
            max_prep=1,
            db_path=self.db_path,
            todo_csv=self.todo_csv,
            brief_md=self.brief_md,
            telemetry_csv=self.telemetry_csv,
            log_file=self.log_file,
        )

        self.assertEqual(summary["new_inserted"], 2)
        self.assertEqual(summary["packets_prepared"], 1)
        self.assertEqual(summary["action_added"], 1)  # Composio assessment follow-up
        mock_prep.assert_called_once()
        self.assertEqual(mock_prep.call_args[0][0]["company"], "Sarvam")

        # Verify Excel-ready CSV exists and has all 3 rows
        with open(self.todo_csv, "r", encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 3)
        statuses = {(r["Company"], r["Status"]) for r in rows}
        self.assertIn(("Sarvam", "READY"), statuses)
        self.assertIn(("SigNoz", "DISCOVERED"), statuses)
        self.assertIn(("Composio", "TODO"), statuses)

        # Verify brief and telemetry were written
        self.assertTrue(os.path.exists(self.brief_md))
        self.assertTrue(os.path.exists(self.telemetry_csv))

    @patch("daily_sweep._prepare_single_job_packet", new_callable=AsyncMock)
    @patch("daily_sweep.sweep_watchlist", new_callable=AsyncMock)
    @patch("daily_sweep.async_sync_email_tracker", side_effect=RuntimeError("IMAP down"))
    async def test_run_daily_sweep_survives_tracker_failure(
        self, mock_tracker, mock_sweep, mock_prep
    ):
        mock_sweep.return_value = [
            {
                "id": "9",
                "company": "Cred",
                "title": "Software Engineer",
                "location": "Bengaluru",
                "url": "https://jobs.lever.co/cred/9",
                "discovery_score": 45,
                "discovery_tags": ["TIER-3-GENERAL", "INDIA"],
                "required_min_yoe": 1,
                "raw_content": "Backend Python",
            }
        ]

        summary = await run_daily_sweep(
            no_prep=True,
            db_path=self.db_path,
            todo_csv=self.todo_csv,
            brief_md=self.brief_md,
            telemetry_csv=self.telemetry_csv,
            log_file=self.log_file,
        )
        self.assertTrue(summary["tracker_summary"].startswith("failed:"))
        self.assertEqual(summary["new_inserted"], 1)
        mock_prep.assert_not_called()
        items = get_todo_items(db_path=self.db_path)
        self.assertEqual(items[0]["company"], "Cred")


if __name__ == "__main__":
    unittest.main()
