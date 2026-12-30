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
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS todo_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            item_key TEXT UNIQUE NOT NULL,
            priority TEXT NOT NULL DEFAULT 'P2',
            action_type TEXT NOT NULL DEFAULT 'APPLY',
            status TEXT NOT NULL DEFAULT 'DISCOVERED',
            added_date TEXT NOT NULL,
            company TEXT NOT NULL,
            role TEXT NOT NULL,
            location TEXT DEFAULT '',
            yoe TEXT DEFAULT '',
            score TEXT DEFAULT '',
            portal_url TEXT DEFAULT '',
            cover_letter_pdf TEXT DEFAULT '',
            resume_pdf TEXT DEFAULT '',
            outreach_packet TEXT DEFAULT '',
            gmail_draft TEXT DEFAULT 'No',
            contact_hint TEXT DEFAULT '',
            notes TEXT DEFAULT '',
            prepared_date TEXT DEFAULT '',
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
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


# Called by: daily_sweep.py | tests: test_db.py
def upsert_todo_item(
    item_key: str,
    company: str,
    role: str,
    added_date: str,
    priority: str = "P2",
    action_type: str = "APPLY",
    status: str = "DISCOVERED",
    location: str = "",
    yoe: str = "",
    score: str = "",
    portal_url: str = "",
    cover_letter_pdf: str = "",
    resume_pdf: str = "",
    outreach_packet: str = "",
    gmail_draft: str = "No",
    contact_hint: str = "",
    notes: str = "",
    prepared_date: str = "",
    db_path: str = DB_FILE,
) -> str:
    """Inserts a new action item or updates enrichment fields without overwriting APPLIED/SKIPPED."""
    conn = sqlite3.connect(db_path)
    row = conn.execute(
        "SELECT id, status, cover_letter_pdf, resume_pdf, outreach_packet, gmail_draft, prepared_date, score, notes FROM todo_items WHERE item_key = ?",
        (item_key,),
    ).fetchone()

    if row is None:
        conn.execute(
            """
            INSERT INTO todo_items (
                item_key, priority, action_type, status, added_date, company, role,
                location, yoe, score, portal_url, cover_letter_pdf, resume_pdf,
                outreach_packet, gmail_draft, contact_hint, notes, prepared_date
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item_key, priority, action_type, status, added_date, company.strip(), role.strip(),
                location, yoe, score, portal_url, cover_letter_pdf, resume_pdf,
                outreach_packet, gmail_draft, contact_hint, notes, prepared_date,
            ),
        )
        conn.commit()
        conn.close()
        return "inserted"

    (
        todo_id, existing_status, existing_cl, existing_res,
        existing_out, existing_draft, existing_prep, existing_score, existing_notes,
    ) = row

    # Never revert terminal user/email states back to DISCOVERED/READY
    if existing_status in ("APPLIED", "SKIPPED", "DONE"):
        conn.close()
        return "unchanged"

    next_status = status if status == "READY" or existing_status == "DISCOVERED" else existing_status
    next_cl = cover_letter_pdf or existing_cl
    next_res = resume_pdf or existing_res
    next_out = outreach_packet or existing_out
    next_draft = "Yes" if gmail_draft == "Yes" else existing_draft
    next_prep = prepared_date or existing_prep
    next_score = score or existing_score
    next_notes = notes or existing_notes

    changed = (
        next_status != existing_status
        or next_cl != existing_cl
        or next_out != existing_out
        or next_draft != existing_draft
        or next_prep != existing_prep
        or next_score != existing_score
        or next_notes != existing_notes
    )
    if not changed:
        conn.close()
        return "unchanged"

    conn.execute(
        """
        UPDATE todo_items
        SET status = ?, cover_letter_pdf = ?, resume_pdf = ?, outreach_packet = ?,
            gmail_draft = ?, prepared_date = ?, score = ?, notes = ?, updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (next_status, next_cl, next_res, next_out, next_draft, next_prep, next_score, next_notes, todo_id),
    )
    conn.commit()
    conn.close()
    return "updated"


# Called by: daily_sweep.py | tests: test_db.py
def get_todo_items(db_path: str = DB_FILE) -> list[dict]:
    """Returns all action-queue items ordered with READY/TODO first, then DISCOVERED, then done."""
    conn = sqlite3.connect(db_path)
    rows = conn.execute(
        """
        SELECT id, item_key, priority, action_type, status, added_date, company, role,
               location, yoe, score, portal_url, cover_letter_pdf, resume_pdf,
               outreach_packet, gmail_draft, contact_hint, notes, prepared_date, updated_at
        FROM todo_items
        ORDER BY
            CASE status
                WHEN 'READY' THEN 1
                WHEN 'TODO' THEN 2
                WHEN 'DISCOVERED' THEN 3
                WHEN 'APPLIED' THEN 4
                WHEN 'DONE' THEN 5
                WHEN 'SKIPPED' THEN 6
                ELSE 7
            END,
            priority ASC,
            added_date DESC,
            id DESC
        """
    ).fetchall()
    conn.close()
    keys = (
        "id", "item_key", "priority", "action_type", "status", "added_date", "company", "role",
        "location", "yoe", "score", "portal_url", "cover_letter_pdf", "resume_pdf",
        "outreach_packet", "gmail_draft", "contact_hint", "notes", "prepared_date", "updated_at",
    )
    return [dict(zip(keys, row)) for row in rows]


# Called by: daily_sweep.py | tests: test_db.py
def mark_todo_status(item_key: str, status: str, notes: str = "", db_path: str = DB_FILE) -> bool:
    """Updates status for a specific todo item."""
    conn = sqlite3.connect(db_path)
    if notes:
        cur = conn.execute(
            "UPDATE todo_items SET status = ?, notes = ?, updated_at = CURRENT_TIMESTAMP WHERE item_key = ?",
            (status, notes, item_key),
        )
    else:
        cur = conn.execute(
            "UPDATE todo_items SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE item_key = ?",
            (status, item_key),
        )
    conn.commit()
    conn.close()
    return cur.rowcount > 0


# Called by: daily_sweep.py | tests: test_db.py
def reconcile_todos_with_applications(db_path: str = DB_FILE) -> int:
    """Marks open APPLY todo items as APPLIED when matching company & role exist in applications."""
    conn = sqlite3.connect(db_path)
    cur = conn.execute(
        """
        UPDATE todo_items
        SET status = 'APPLIED', updated_at = CURRENT_TIMESTAMP
        WHERE action_type = 'APPLY'
          AND status IN ('READY', 'DISCOVERED', 'TODO')
          AND EXISTS (
              SELECT 1 FROM applications a
              WHERE LOWER(TRIM(a.company)) = LOWER(TRIM(todo_items.company))
                AND LOWER(TRIM(a.role)) = LOWER(TRIM(todo_items.role))
          )
        """
    )
    updated_count = cur.rowcount
    conn.commit()
    conn.close()
    return updated_count


# Called by: daily_sweep.py | tests: test_db.py
def count_packets_prepared_today(date_str: str, db_path: str = DB_FILE) -> int:
    """Counts how many todo items already had full packets auto-prepared on date_str (YYYY-MM-DD)."""
    conn = sqlite3.connect(db_path)
    row = conn.execute(
        "SELECT COUNT(*) FROM todo_items WHERE prepared_date = ?",
        (date_str,),
    ).fetchone()
    conn.close()
    return int(row[0]) if row else 0


if __name__ == "__main__":
    init_db()
    for i in get_jobs():
        print(i)
