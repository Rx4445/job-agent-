import os
import tempfile
import unittest

from db import (
    compute_resume_hash,
    count_packets_prepared_today,
    get_applications,
    get_candidate_profile,
    get_existing_job,
    get_jobs,
    get_todo_items,
    init_db,
    is_email_processed,
    mark_email_processed,
    mark_todo_status,
    reconcile_todos_with_applications,
    save_candidate_profile,
    save_job,
    upsert_application,
    upsert_todo_item,
)


class TestDatabase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.temp_dir, "test_jobs.db")
        init_db(self.db_path)

    def tearDown(self):
        if os.path.exists(self.db_path):
            os.remove(self.db_path)
        if os.path.exists(self.temp_dir):
            os.rmdir(self.temp_dir)

    def test_compute_resume_hash_deterministic(self):
        text1 = "Alice. Python, Docker, RAG."
        text2 = "  Alice. Python, Docker, RAG.  \n"
        hash1 = compute_resume_hash(text1)
        hash2 = compute_resume_hash(text2)
        self.assertEqual(hash1, hash2)
        self.assertEqual(len(hash1), 64)

    def test_candidate_profile_cache_miss_returns_none(self):
        result = get_candidate_profile("non_existent_hash", db_path=self.db_path)
        self.assertIsNone(result)

    def test_candidate_profile_save_and_retrieve(self):
        text = "Aarya Pradhan. 2 years exp in AI Engineering. Skills: Python, RAG."
        h = compute_resume_hash(text)
        save_candidate_profile(
            resume_hash=h,
            name="Aarya Pradhan",
            experience_years=2,
            field="AI Engineering",
            skills=["Python", "RAG"],
            db_path=self.db_path,
        )

        profile = get_candidate_profile(h, db_path=self.db_path)
        self.assertIsNotNone(profile)
        self.assertEqual(profile["name"], "Aarya Pradhan")
        self.assertEqual(profile["experience_years"], 2)
        self.assertEqual(profile["field"], "AI Engineering")
        self.assertEqual(profile["skills"], ["Python", "RAG"])

    def test_candidate_profile_replace_on_conflict(self):
        h = "shared_hash_123"
        save_candidate_profile(
            resume_hash=h,
            name="Initial Name",
            experience_years=1,
            field="IT",
            skills=["SQL"],
            db_path=self.db_path,
        )
        save_candidate_profile(
            resume_hash=h,
            name="Updated Name",
            experience_years=2,
            field="AI",
            skills=["Python", "SQL"],
            db_path=self.db_path,
        )

        profile = get_candidate_profile(h, db_path=self.db_path)
        self.assertEqual(profile["name"], "Updated Name")
        self.assertEqual(profile["experience_years"], 2)
        self.assertEqual(profile["skills"], ["Python", "SQL"])

    def test_save_and_get_jobs(self):
        save_job("Software Engineer", "Acme Corp", ["Python", "Django"], db_path=self.db_path)
        jobs = get_jobs(db_path=self.db_path)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["title"], "Software Engineer")
        self.assertEqual(jobs[0]["company"], "Acme Corp")
        self.assertEqual(jobs[0]["skills"], ["Python", "Django"])

    def test_get_existing_job(self):
        save_job("AI Systems Engineer", "Nexus AI", ["Python", "RAG"], db_path=self.db_path)
        found = get_existing_job("ai systems engineer", "nexus ai", db_path=self.db_path)
        self.assertIsNotNone(found)
        self.assertEqual(found["title"], "AI Systems Engineer")
        self.assertEqual(found["skills"], ["Python", "RAG"])

        missing = get_existing_job("Frontend Dev", "Nexus AI", db_path=self.db_path)
        self.assertIsNone(missing)

    def test_processed_email_deduplication(self):
        msg_id = "<msg-123@greenhouse.io>"
        self.assertFalse(is_email_processed(msg_id, db_path=self.db_path))
        mark_email_processed(msg_id, db_path=self.db_path)
        self.assertTrue(is_email_processed(msg_id, db_path=self.db_path))
        # Idempotent repeat call
        mark_email_processed(msg_id, db_path=self.db_path)
        self.assertTrue(is_email_processed(msg_id, db_path=self.db_path))

    def test_upsert_application_advances_status_without_regression(self):
        r1 = upsert_application(
            company="Sarvam",
            role="Strategic Deployment Engineer",
            status="Applied",
            email_date="2026-12-18",
            sender="jobs@sarvam.ai",
            subject="Thanks for applying",
            db_path=self.db_path,
        )
        self.assertEqual(r1, "inserted")

        r2 = upsert_application(
            company="sarvam",
            role="strategic deployment engineer",
            status="Interview",
            email_date="2026-12-20",
            sender="recruiting@sarvam.ai",
            subject="Interview invite",
            db_path=self.db_path,
        )
        self.assertEqual(r2, "updated")

        # Older Applied confirmation must not regress Interview status
        r3 = upsert_application(
            company="Sarvam",
            role="Strategic Deployment Engineer",
            status="Applied",
            email_date="2026-12-17",
            sender="noreply@sarvam.ai",
            subject="Late copy",
            db_path=self.db_path,
        )
        self.assertEqual(r3, "unchanged")

        apps = get_applications(db_path=self.db_path)
        self.assertEqual(len(apps), 1)
        self.assertEqual(apps[0]["status"], "Interview")
        self.assertEqual(apps[0]["applied_date"], "2026-12-18")
        self.assertEqual(apps[0]["last_email_date"], "2026-12-20")

    def test_todo_items_upsert_reconcile_and_daily_cap(self):
        r1 = upsert_todo_item(
            item_key="https://jobs.ashbyhq.com/sarvam/123",
            company="Sarvam",
            role="Deployment Engineer",
            added_date="2026-12-31",
            status="DISCOVERED",
            portal_url="https://jobs.ashbyhq.com/sarvam/123",
            db_path=self.db_path,
        )
        self.assertEqual(r1, "inserted")

        # Upgrade DISCOVERED -> READY with generated PDF & draft
        r2 = upsert_todo_item(
            item_key="https://jobs.ashbyhq.com/sarvam/123",
            company="Sarvam",
            role="Deployment Engineer",
            added_date="2026-12-31",
            status="READY",
            cover_letter_pdf="applications/sarvam.pdf",
            gmail_draft="Yes",
            prepared_date="2026-12-31",
            db_path=self.db_path,
        )
        self.assertEqual(r2, "updated")
        self.assertEqual(count_packets_prepared_today("2026-12-31", db_path=self.db_path), 1)

        # Matching application auto-reconciles todo to APPLIED
        upsert_application(
            company="sarvam",
            role="deployment engineer",
            status="Applied",
            email_date="2026-12-31",
            db_path=self.db_path,
        )
        reconciled = reconcile_todos_with_applications(db_path=self.db_path)
        self.assertEqual(reconciled, 1)

        # Subsequent DISCOVERED upsert must NOT overwrite APPLIED
        r3 = upsert_todo_item(
            item_key="https://jobs.ashbyhq.com/sarvam/123",
            company="Sarvam",
            role="Deployment Engineer",
            added_date="2026-12-31",
            status="DISCOVERED",
            db_path=self.db_path,
        )
        self.assertEqual(r3, "unchanged")
        items = get_todo_items(db_path=self.db_path)
        self.assertEqual(items[0]["status"], "APPLIED")

        # Manual status update works
        self.assertTrue(mark_todo_status("https://jobs.ashbyhq.com/sarvam/123", "DONE", db_path=self.db_path))
        self.assertEqual(get_todo_items(db_path=self.db_path)[0]["status"], "DONE")


if __name__ == "__main__":
    unittest.main()
