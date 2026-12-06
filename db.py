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


if __name__ == "__main__":
    init_db()
    for i in get_jobs():
        print(i)
