import hashlib
import json
import sqlite3

DB_FILE = "jobs.db"


# Called by: agent.py (run_job_agent), batch.py (evaluate_batch_jobs), boards.py (ingest_live_board_and_rank), __main__ (this file), main.py (module top-level) | tests: test_db.py
def init_db(db_path: str = DB_FILE):
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            company TEXT NOT NULL,
            skills TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS candidate_profile (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            resume_hash TEXT UNIQUE NOT NULL,
            name TEXT NOT NULL,
            experience_years INTEGER NOT NULL,
            field TEXT NOT NULL,
            skills TEXT NOT NULL,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS applications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company TEXT NOT NULL,
            role TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Applied',
            applied_date TEXT DEFAULT '',
            last_email_date TEXT DEFAULT '',
            portal_url TEXT DEFAULT '',
            sender TEXT DEFAULT '',
            subject TEXT DEFAULT '',
            notes TEXT DEFAULT '',
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS processed_emails (
            message_id TEXT PRIMARY KEY,
            processed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.commit()
    conn.close()


# Called by: agent.py (run_job_agent), batch.py (evaluate_batch_jobs), boards.py (ingest_live_board_and_rank), main.py (extract, match, generate_letter) | tests: test_db.py
def save_job(title, company, skills, db_path: str = DB_FILE):
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO jobs (title, company, skills) VALUES (?, ?, ?)",
        (title, company, json.dumps(skills)),
    )
    conn.commit()
    conn.close()


# Called by: __main__ (this file), main.py (match_all, generate_letter) | tests: test_db.py
def get_jobs(db_path: str = DB_FILE):
    conn = sqlite3.connect(db_path)
    rows = conn.execute("SELECT id, title, company, skills FROM jobs").fetchall()
    conn.close()
    jobs = []
    for row in rows:
        jobs.append(
            {
                "id": row[0],
                "title": row[1],
                "company": row[2],
                "skills": json.loads(row[3]),
            }
        )
    return jobs


# Called by: boards.py (ingest_live_board_and_rank) | tests: test_db.py
def get_existing_job(title: str, company: str, db_path: str = DB_FILE) -> dict | None:
    """Finds a previously saved job by title and company to avoid redundant LLM extraction."""
    conn = sqlite3.connect(db_path)
    row = conn.execute(
        "SELECT id, title, company, skills FROM jobs WHERE LOWER(TRIM(title)) = LOWER(TRIM(?)) AND LOWER(TRIM(company)) = LOWER(TRIM(?))",
        (title, company),
    ).fetchone()
    conn.close()
    if not row:
        return None
    return {
        "id": row[0],
        "title": row[1],
        "company": row[2],
        "skills": json.loads(row[3]),
    }



# Called by: agent.py (run_job_agent), batch.py (evaluate_batch_jobs), boards.py (ingest_live_board_and_rank) | tests: test_db.py
def compute_resume_hash(resume_text: str) -> str:
    """Computes a deterministic SHA-256 fingerprint for resume text."""
    return hashlib.sha256(resume_text.strip().encode("utf-8")).hexdigest()


# Called by: agent.py (run_job_agent), batch.py (evaluate_batch_jobs), boards.py (ingest_live_board_and_rank) | tests: test_db.py
def save_candidate_profile(
    resume_hash: str,
    name: str,
    experience_years: int,
    field: str,
    skills: list[str],
    db_path: str = DB_FILE,
) -> None:
    """Caches an extracted candidate profile in SQLite using its SHA-256 hash."""
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        INSERT OR REPLACE INTO candidate_profile (resume_hash, name, experience_years, field, skills, updated_at)
        VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
        """,
        (resume_hash, name, experience_years, field, json.dumps(skills)),
    )
    conn.commit()
    conn.close()


# Called by: agent.py (run_job_agent), batch.py (evaluate_batch_jobs), boards.py (ingest_live_board_and_rank) | tests: test_db.py
def get_candidate_profile(resume_hash: str, db_path: str = DB_FILE) -> dict | None:
    """Fetches a cached candidate profile by resume hash, or None if not found."""
    conn = sqlite3.connect(db_path)
    row = conn.execute(
        "SELECT name, experience_years, field, skills FROM candidate_profile WHERE resume_hash = ?",
        (resume_hash,),
    ).fetchone()
    conn.close()
    if row is None:
        return None
    return {
        "name": row[0],
        "experience_years": row[1],
        "field": row[2],
        "skills": json.loads(row[3]),
    }


STATUS_PRIORITY = {
    "Applied": 1,
    "Assessment": 2,
    "Interview": 3,
    "Offer": 4,
    "Rejected": 5,
}


# Called by: tracker.py (async_sync_email_tracker) | tests: test_db.py
def is_email_processed(message_id: str, db_path: str = DB_FILE) -> bool:
    """Checks whether a Gmail Message-ID has already been processed."""
    conn = sqlite3.connect(db_path)
    row = conn.execute(
        "SELECT 1 FROM processed_emails WHERE message_id = ?",
        (message_id,),
    ).fetchone()
    conn.close()
    return row is not None


# Called by: tracker.py (async_sync_email_tracker) | tests: test_db.py
def mark_email_processed(message_id: str, db_path: str = DB_FILE) -> None:
    """Records a Gmail Message-ID so future scans skip it without burning tokens."""
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT OR IGNORE INTO processed_emails (message_id) VALUES (?)",
        (message_id,),
    )
    conn.commit()
    conn.close()


# Called by: tracker.py (async_sync_email_tracker, main) | tests: test_db.py
def upsert_application(
    company: str,
    role: str,
    status: str = "Applied",
    email_date: str = "",
    sender: str = "",
    subject: str = "",
    portal_url: str = "",
    notes: str = "",
    db_path: str = DB_FILE,
) -> str:
    """Inserts a tracked job application or advances its status without regressing."""
    clean_company = company.strip()
    clean_role = role.strip()
    clean_status = status.strip()

    conn = sqlite3.connect(db_path)
    row = conn.execute(
        """
        SELECT id, status, applied_date, last_email_date, portal_url, sender, subject, notes
        FROM applications
        WHERE LOWER(TRIM(company)) = LOWER(TRIM(?)) AND LOWER(TRIM(role)) = LOWER(TRIM(?))
        """,
        (clean_company, clean_role),
    ).fetchone()

    if row is None:
        conn.execute(
            """
            INSERT INTO applications (company, role, status, applied_date, last_email_date, portal_url, sender, subject, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                clean_company,
                clean_role,
                clean_status,
                email_date,
                email_date,
                portal_url,
                sender,
                subject,
                notes,
            ),
        )
        conn.commit()
        conn.close()
        return "inserted"

    app_id, existing_status, existing_applied, existing_last_date, existing_url, existing_sender, existing_subject, existing_notes = row
    existing_rank = STATUS_PRIORITY.get(existing_status, 0)
    new_rank = STATUS_PRIORITY.get(clean_status, 0)

    # Advance status if higher priority; otherwise keep existing unless email is strictly newer and not a regression to Applied
    next_status = clean_status if new_rank >= existing_rank else existing_status
    next_last_date = email_date if email_date and email_date >= (existing_last_date or "") else existing_last_date
    next_applied = existing_applied or email_date
    next_url = portal_url or existing_url
    next_sender = sender if email_date and email_date >= (existing_last_date or "") else (existing_sender or sender)
    next_subject = subject if email_date and email_date >= (existing_last_date or "") else (existing_subject or subject)
    next_notes = notes or existing_notes

    changed = (
        next_status != existing_status
        or next_last_date != existing_last_date
        or next_url != existing_url
        or next_notes != existing_notes
    )
    if not changed:
        conn.close()
        return "unchanged"

    conn.execute(
        """
        UPDATE applications
        SET status = ?, applied_date = ?, last_email_date = ?, portal_url = ?, sender = ?, subject = ?, notes = ?, updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (next_status, next_applied, next_last_date, next_url, next_sender, next_subject, next_notes, app_id),
    )
    conn.commit()
    conn.close()
    return "updated"


# Called by: tracker.py (export_applications_csv) | tests: test_db.py
def get_applications(db_path: str = DB_FILE) -> list[dict]:
    """Returns all tracked applications ordered from most recently updated to oldest."""
    conn = sqlite3.connect(db_path)
    rows = conn.execute(
        """
        SELECT id, company, role, status, applied_date, last_email_date, portal_url, sender, subject, notes, updated_at
        FROM applications
        ORDER BY COALESCE(NULLIF(last_email_date, ''), NULLIF(applied_date, ''), updated_at) DESC, id DESC
        """
    ).fetchall()
    conn.close()
    return [
        {
            "id": row[0],
            "company": row[1],
            "role": row[2],
            "status": row[3],
            "applied_date": row[4],
            "last_email_date": row[5],
            "portal_url": row[6],
            "sender": row[7],
            "subject": row[8],
            "notes": row[9],
            "updated_at": row[10],
        }
        for row in rows
    ]


if __name__ == "__main__":
    init_db()
    for i in get_jobs():
        print(i)
