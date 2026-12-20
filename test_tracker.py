import csv
import email
import os
import shutil
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from db import get_applications, init_db, is_email_processed, upsert_application
from tracker import (
    ApplicationEmailEvent,
    async_classify_email,
    async_sync_email_tracker,
    decode_mime_header,
    export_applications_csv,
    extract_email_body,
    is_potential_job_email,
)


class TestTrackerHelpers(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.test_dir, "test_tracker.db")
        self.csv_path = os.path.join(self.test_dir, "job_tracker.csv")
        init_db(self.db_path)

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_decode_mime_header(self):
        encoded = "=?UTF-8?B?VGhhbmsgeW91IGZvciBhcHBseWluZw==?="
        self.assertEqual(decode_mime_header(encoded), "Thank you for applying")
        self.assertEqual(decode_mime_header(None), "")

    def test_extract_email_body_plain_and_html_fallback(self):
        plain_msg = email.message_from_string(
            "From: a@b.com\nContent-Type: text/plain; charset=utf-8\n\nThank you for applying to Acme."
        )
        self.assertIn("Thank you for applying to Acme.", extract_email_body(plain_msg))

        html_msg = email.message_from_string(
            "From: a@b.com\nContent-Type: text/html; charset=utf-8\n\n"
            "<html><style>.x{color:red}</style><body><p>Interview <b>invite</b>!</p></body></html>"
        )
        body = extract_email_body(html_msg)
        self.assertIn("Interview invite", body)
        self.assertNotIn("color:red", body)

    def test_is_potential_job_email(self):
        self.assertTrue(
            is_potential_job_email("Thank you for applying to Sarvam", "no-reply@ashbyhq.com", "")
        )
        self.assertTrue(
            is_potential_job_email("Quick update", "no-reply@greenhouse.io", "Your application for FDE")
        )
        self.assertFalse(
            is_potential_job_email("Your weekly pizza coupon", "deals@pizza.com", "50% off tonight")
        )

    def test_export_applications_csv(self):
        upsert_application(
            company="Cloudflare",
            role="Forward Deployed Engineer",
            status="Applied",
            email_date="2026-12-20",
            portal_url="https://boards.greenhouse.io/cloudflare",
            notes="Submitted resume + cover letter PDF",
            db_path=self.db_path,
        )
        out = export_applications_csv(output_path=self.csv_path, db_path=self.db_path)
        self.assertTrue(os.path.exists(out))
        with open(out, "r", encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["Company"], "Cloudflare")
        self.assertEqual(rows[0]["Status"], "Applied")
        self.assertEqual(rows[0]["Portal URL"], "https://boards.greenhouse.io/cloudflare")


class TestTrackerAsync(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.test_dir, "test_tracker.db")
        self.csv_path = os.path.join(self.test_dir, "job_tracker.csv")
        init_db(self.db_path)

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    @patch("tracker.asyncio.sleep", new_callable=AsyncMock)
    @patch("tracker.client.aio.models.generate_content", new_callable=AsyncMock)
    async def test_async_classify_email_retries_503(self, mock_gen, mock_sleep):
        expected = ApplicationEmailEvent(
            is_job_email=True,
            company="Databricks",
            role="Solutions Architect",
            status="Interview",
            summary="Invited to recruiter screen.",
        )
        mock_gen.side_effect = [
            Exception("503 Service Unavailable"),
            SimpleNamespace(parsed=expected),
        ]

        result = await async_classify_email(
            {"sender": "hr@databricks.com", "subject": "Interview", "date": "2026-12-20", "body": "Chat?"}
        )
        self.assertEqual(result.company, "Databricks")
        self.assertEqual(result.status, "Interview")
        self.assertEqual(mock_gen.call_count, 2)
        mock_sleep.assert_awaited_once_with(1)

    @patch("tracker.asyncio.sleep", new_callable=AsyncMock)
    @patch("tracker.client.aio.models.generate_content", new_callable=AsyncMock)
    async def test_async_classify_email_fails_fast_on_429(self, mock_gen, mock_sleep):
        err = Exception("429 Quota exceeded")
        err.code = 429
        mock_gen.side_effect = err

        with self.assertRaises(Exception):
            await async_classify_email(
                {"sender": "hr@databricks.com", "subject": "Interview", "date": "2026-12-20", "body": "Chat?"}
            )
        self.assertEqual(mock_gen.call_count, 1)
        mock_sleep.assert_not_awaited()

    @patch("tracker.async_classify_email", new_callable=AsyncMock)
    @patch("tracker.fetch_recent_emails")
    async def test_async_sync_email_tracker_dedupes_and_filters(self, mock_fetch, mock_classify):
        mock_fetch.return_value = [
            {
                "message_id": "<promo-1>",
                "subject": "50% off shoes",
                "sender": "promo@store.com",
                "date": "2026-12-20",
                "body": "Weekend sale!",
            },
            {
                "message_id": "<apply-1>",
                "subject": "Thank you for applying to Anthropic",
                "sender": "no-reply@greenhouse.io",
                "date": "2026-12-20",
                "body": "We received your application for Applied AI Architect.",
            },
        ]
        mock_classify.return_value = ApplicationEmailEvent(
            is_job_email=True,
            company="Anthropic",
            role="Applied AI Architect",
            status="Applied",
            summary="Application confirmation received.",
        )

        # First sync classifies 1 email, filters 1 promo, inserts 1 row
        stats1 = await async_sync_email_tracker(db_path=self.db_path, output_csv=self.csv_path)
        self.assertEqual(stats1["fetched"], 2)
        self.assertEqual(stats1["filtered_out"], 1)
        self.assertEqual(stats1["classified"], 1)
        self.assertEqual(stats1["inserted"], 1)
        self.assertTrue(os.path.exists(self.csv_path))
        self.assertTrue(is_email_processed("<promo-1>", db_path=self.db_path))
        self.assertTrue(is_email_processed("<apply-1>", db_path=self.db_path))
        self.assertEqual(len(get_applications(db_path=self.db_path)), 1)

        # Second sync skips both emails with 0 Gemini calls
        mock_classify.reset_mock()
        stats2 = await async_sync_email_tracker(db_path=self.db_path, output_csv=self.csv_path)
        self.assertEqual(stats2["already_processed"], 2)
        self.assertEqual(stats2["classified"], 0)
        mock_classify.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
