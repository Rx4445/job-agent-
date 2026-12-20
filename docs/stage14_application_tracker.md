# Stage 14: Email Scanner & Application Tracker (`tracker.py`)

## Overview
Stage 14 adds a read-only Gmail scanner and spreadsheet tracker backed by SQLite (`jobs.db`):
1. **Deduplicated SQLite Tracking (`db.py`):** Adds `applications` and `processed_emails` tables so status updates advance cleanly (`Applied` → `Assessment` → `Interview` → `Offer` / `Rejected`) without regressing, and previously scanned emails are never re-processed.
2. **Read-Only Gmail IMAP Client (`tracker.py`):** Uses Python stdlib (`imaplib`, `email`) with a Gmail App Password stored in `.env` — zero OAuth boilerplate and zero new pip dependencies.
3. **Zero-Token Pre-Filter + Structured Gemini Classifier:** Skips promos/newsletters before calling Gemini (`gemini-3.6-flash`), with 120s timeout, exponential backoff, and 429 fail-fast.
4. **Spreadsheet Export:** Writes `applications/job_tracker.csv` (`utf-8-sig`, opens cleanly in Excel and Google Sheets; gitignored inside `applications/`).
5. **Manual Quick-Log Mode:** `--log` inserts/updates an application immediately right after you submit (0 tokens, no Gmail required).

---

## Commands

```powershell
# Scan last 30 days of Gmail, update SQLite, export CSV
.\.venv\Scripts\python.exe tracker.py

# Preview matches without writing DB/CSV
.\.venv\Scripts\python.exe tracker.py --days 14 --dry-run

# Manually log an application (0 tokens)
.\.venv\Scripts\python.exe tracker.py --log --company "Sarvam" --role "Strategic Deployment Engineer" --status Applied --url "https://..."

# Rebuild CSV from SQLite without IMAP/Gemini
.\.venv\Scripts\python.exe tracker.py --export-only
```

---

## Gmail App Password Setup (One-Time)
1. Open your browser.
2. Go to `https://myaccount.google.com/security`.
3. Turn on **2-Step Verification** (if not already on).
4. Go to `https://myaccount.google.com/apppasswords`.
5. Enter an app name (e.g., `job-agent`) and click **Create**.
6. Copy the 16-character password.
7. Open `.env` in your project root and add:
   ```
   GMAIL_USER=your_email@gmail.com
   GMAIL_APP_PASSWORD=your_16_char_app_password
   ```
8. Save `.env` (already gitignored — never commit secrets).

---

## How to Test

```powershell
# Run tracker & DB tests (17 tests)
.\.venv\Scripts\python.exe -m unittest test_tracker.py test_db.py -v

# Run full test suite (117 tests)
.\.venv\Scripts\python.exe -m unittest discover
```
