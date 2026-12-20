import argparse
import asyncio
import csv
import email
import hashlib
import html
import imaplib
import os
import re
from datetime import datetime, timedelta, timezone
from email.header import decode_header
from email.utils import parsedate_to_datetime
from typing import Literal

from dotenv import load_dotenv
from google import genai
from google.genai import types
from pydantic import BaseModel

from db import (
    DB_FILE,
    get_applications,
    init_db,
    is_email_processed,
    mark_email_processed,
    upsert_application,
)

load_dotenv()
client = genai.Client()

IMAP_HOST = "imap.gmail.com"
IMAP_PORT = 993
DEFAULT_TRACKER_CSV = "applications/job_tracker.csv"

ATS_SENDER_KEYWORDS = (
    "greenhouse",
    "lever",
    "ashby",
    "workday",
    "myworkday",
    "smartrecruiters",
    "icims",
    "breezy",
    "recruiting",
    "careers",
    "talent",
    "jobs@",
    "hiring",
    "no-reply",
    "noreply",
)

JOB_EMAIL_KEYWORDS = (
    "thank you for applying",
    "thanks for applying",
    "application received",
    "received your application",
    "application submitted",
    "your application",
    "application status",
    "interview",
    "assessment",
    "coding challenge",
    "take-home",
    "technical screen",
    "next steps",
    "unfortunately",
    "not moving forward",
    "other candidates",
    "offer letter",
    "pleased to offer",
)


class ApplicationEmailEvent(BaseModel):
    is_job_email: bool
    company: str
    role: str
    status: Literal["Applied", "Assessment", "Interview", "Offer", "Rejected", "Ignore"]
    summary: str


# Called by: fetch_recent_emails (this file) | tests: test_tracker.py
def decode_mime_header(value: str | None) -> str:
    """Decodes MIME-encoded email headers (e.g., UTF-8 base64/quoted-printable) into plain text."""
    if not value:
        return ""
    parts = []
    for chunk, charset in decode_header(value):
        if isinstance(chunk, bytes):
            encoding = charset or "utf-8"
            try:
                parts.append(chunk.decode(encoding, errors="replace"))
            except LookupError:
                parts.append(chunk.decode("utf-8", errors="replace"))
        else:
            parts.append(chunk)
    return "".join(parts).strip()


# Called by: extract_email_body (this file) | tests: test_tracker.py
def _strip_html(raw_html: str) -> str:
    """Strips script/style blocks and HTML tags into compact plain text."""
    text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", raw_html)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


# Called by: fetch_recent_emails (this file) | tests: test_tracker.py
def extract_email_body(msg: email.message.Message, max_chars: int = 3000) -> str:
    """Extracts a compact plain-text body from a parsed email message."""
    plain_parts: list[str] = []
    html_parts: list[str] = []

    if msg.is_multipart():
        for part in msg.walk():
            disposition = str(part.get("Content-Disposition") or "").lower()
            if "attachment" in disposition:
                continue
            content_type = part.get_content_type()
            payload = part.get_payload(decode=True)
            if not payload:
                continue
            charset = part.get_content_charset() or "utf-8"
            try:
                decoded = payload.decode(charset, errors="replace")
            except LookupError:
                decoded = payload.decode("utf-8", errors="replace")

            if content_type == "text/plain":
                plain_parts.append(decoded)
            elif content_type == "text/html":
                html_parts.append(decoded)
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            try:
                decoded = payload.decode(charset, errors="replace")
            except LookupError:
                decoded = payload.decode("utf-8", errors="replace")
            if msg.get_content_type() == "text/html":
                html_parts.append(decoded)
            else:
                plain_parts.append(decoded)

    if plain_parts:
        text = re.sub(r"\s+", " ", "\n".join(plain_parts)).strip()
    elif html_parts:
        text = _strip_html("\n".join(html_parts))
    else:
        text = ""

    return text[:max_chars]


# Called by: fetch_recent_emails (this file)
def _normalize_email_date(raw_date: str) -> str:
    """Converts RFC 2822 email date header into ISO YYYY-MM-DD string."""
    if not raw_date:
        return ""
    try:
        dt = parsedate_to_datetime(raw_date)
        return dt.strftime("%Y-%m-%d")
    except Exception:
        return ""


# Called by: fetch_recent_emails (this file)
def _make_message_key(message_id: str, sender: str, subject: str, date_str: str) -> str:
    """Returns canonical Message-ID or deterministic fallback hash for deduplication."""
    cleaned = (message_id or "").strip()
    if cleaned:
        return cleaned
    raw = f"{sender}|{subject}|{date_str}".encode("utf-8")
    return f"sha256:{hashlib.sha256(raw).hexdigest()}"


# Called by: async_sync_email_tracker (this file) | tests: test_tracker.py
def is_potential_job_email(subject: str, sender: str, body: str = "") -> bool:
    """Zero-token pre-filter checking whether an email looks like a job application update."""
    subject_lower = (subject or "").lower()
    sender_lower = (sender or "").lower()
    body_lower = (body or "").lower()[:1500]
    combined = f"{subject_lower} {body_lower}"

    if any(kw in combined for kw in JOB_EMAIL_KEYWORDS):
        return True
    if any(s in sender_lower for s in ATS_SENDER_KEYWORDS) and any(
        term in combined for term in ("application", "applied", "position", "role", "candidate", "hiring")
    ):
        return True
    return False


# Called by: async_sync_email_tracker (this file) | tests: test_tracker.py
def fetch_recent_emails(
    days: int = 30,
    mailbox: str = "INBOX",
    limit: int = 100,
) -> list[dict]:
    """Fetches recent emails read-only via Gmail IMAP using credentials from .env."""
    gmail_user = os.getenv("GMAIL_USER", "").strip()
    gmail_password = os.getenv("GMAIL_APP_PASSWORD", "").strip()
    if not gmail_user or not gmail_password:
        raise ValueError(
            "Missing GMAIL_USER or GMAIL_APP_PASSWORD in .env. "
            "See .env.example and docs/stage14_application_tracker.md."
        )

    since_date = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%d-%b-%Y")
    emails: list[dict] = []

    with imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT) as mail:
        mail.login(gmail_user, gmail_password)
        mail.select(mailbox, readonly=True)
        status, data = mail.search(None, f'(SINCE "{since_date}")')
        if status != "OK" or not data or not data[0]:
            return []

        msg_ids = data[0].split()
        # Scan newest messages first up to limit
        for msg_num in reversed(msg_ids[-limit:]):
            fetch_status, msg_data = mail.fetch(msg_num, "(RFC822)")
            if fetch_status != "OK" or not msg_data:
                continue
            raw_bytes = None
            for part in msg_data:
                if isinstance(part, tuple) and len(part) >= 2:
                    raw_bytes = part[1]
                    break
            if not raw_bytes:
                continue

            msg = email.message_from_bytes(raw_bytes)
            subject = decode_mime_header(msg.get("Subject"))
            sender = decode_mime_header(msg.get("From"))
            date_iso = _normalize_email_date(msg.get("Date", ""))
            body = extract_email_body(msg)
            msg_id = _make_message_key(msg.get("Message-ID", ""), sender, subject, date_iso)

            emails.append(
                {
                    "message_id": msg_id,
                    "subject": subject,
                    "sender": sender,
                    "date": date_iso,
                    "body": body,
                }
            )

    return emails


# Called by: async_sync_email_tracker (this file) | tests: test_tracker.py
def build_email_classifier_prompt(email_item: dict) -> str:
    """Builds a strict extraction prompt for classifying a single candidate email."""
    return f"""Classify whether this email is a job application update for the candidate.

Rules:
- Set is_job_email=true ONLY for personal application confirmations, assessments, interviews, offers, or rejections.
- Set is_job_email=false and status="Ignore" for job alerts, newsletters, marketing, LinkedIn digests, or unrelated emails.
- Extract the exact company name and job title/role (use "Not specified" if the role is omitted).
- Choose status strictly from: Applied, Assessment, Interview, Offer, Rejected, Ignore.
- Write a 1-sentence summary of the update.

From: {email_item.get("sender", "")}
Date: {email_item.get("date", "")}
Subject: {email_item.get("subject", "")}
Body:
{email_item.get("body", "")}
"""


# Called by: async_sync_email_tracker (this file) | tests: test_tracker.py
async def async_classify_email(email_item: dict, max_retries: int = 3) -> ApplicationEmailEvent:
    """Classifies a candidate email via Gemini structured output with 429 fail-fast."""
    prompt = build_email_classifier_prompt(email_item)
    for attempt in range(max_retries):
        try:
            response = await client.aio.models.generate_content(
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=ApplicationEmailEvent,
                    http_options=types.HttpOptions(timeout=120000),
                ),
                model="gemini-3.6-flash",
                contents=prompt,
            )
            return response.parsed
        except Exception as e:
            if getattr(e, "code", None) == 429 or "429" in str(e):
                raise
            delay = 2 ** attempt
            print(f"[Attempt {attempt + 1}/{max_retries}] Error: {e}. Retrying in {delay}s...")
            if attempt == max_retries - 1:
                raise
            await asyncio.sleep(delay)


# Called by: async_sync_email_tracker, main (this file) | tests: test_tracker.py
def export_applications_csv(
    output_path: str = DEFAULT_TRACKER_CSV,
    db_path: str = DB_FILE,
) -> str:
    """Exports all tracked applications from SQLite into an Excel/Sheets-ready CSV file."""
    parent = os.path.dirname(os.path.abspath(output_path))
    os.makedirs(parent, exist_ok=True)
    rows = get_applications(db_path=db_path)

    fieldnames = [
        "Company",
        "Role",
        "Status",
        "Applied Date",
        "Last Email Date",
        "Portal URL",
        "Sender",
        "Subject",
        "Notes",
        "Updated At",
    ]
    with open(output_path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    "Company": row["company"],
                    "Role": row["role"],
                    "Status": row["status"],
                    "Applied Date": row["applied_date"],
                    "Last Email Date": row["last_email_date"],
                    "Portal URL": row["portal_url"],
                    "Sender": row["sender"],
                    "Subject": row["subject"],
                    "Notes": row["notes"],
                    "Updated At": row["updated_at"],
                }
            )
    return output_path


# Called by: main (this file) | tests: test_tracker.py
async def async_sync_email_tracker(
    days: int = 30,
    limit: int = 100,
    db_path: str = DB_FILE,
    output_csv: str = DEFAULT_TRACKER_CSV,
    dry_run: bool = False,
) -> dict:
    """Fetches recent emails, classifies job updates, upserts SQLite, and exports CSV."""
    init_db(db_path=db_path)
    emails = fetch_recent_emails(days=days, limit=limit)

    stats = {
        "fetched": len(emails),
        "already_processed": 0,
        "filtered_out": 0,
        "classified": 0,
        "ignored_by_llm": 0,
        "inserted": 0,
        "updated": 0,
        "unchanged": 0,
        "csv_path": "",
    }

    for item in emails:
        msg_id = item["message_id"]
        if is_email_processed(msg_id, db_path=db_path):
            stats["already_processed"] += 1
            continue

        if not is_potential_job_email(item["subject"], item["sender"], item["body"]):
            stats["filtered_out"] += 1
            if not dry_run:
                mark_email_processed(msg_id, db_path=db_path)
            continue

        event = await async_classify_email(item)
        stats["classified"] += 1

        if not event.is_job_email or event.status == "Ignore":
            stats["ignored_by_llm"] += 1
            if not dry_run:
                mark_email_processed(msg_id, db_path=db_path)
            continue

        if dry_run:
            print(f"[DRY RUN] {event.company} | {event.role} | {event.status} | {item['date']}")
            continue

        action = upsert_application(
            company=event.company,
            role=event.role,
            status=event.status,
            email_date=item["date"],
            sender=item["sender"],
            subject=item["subject"],
            notes=event.summary,
            db_path=db_path,
        )
        stats[action] += 1
        mark_email_processed(msg_id, db_path=db_path)

    if not dry_run:
        stats["csv_path"] = export_applications_csv(output_path=output_csv, db_path=db_path)
    return stats


def main():
    parser = argparse.ArgumentParser(description="Stage 14: Email Scanner & Application Tracker")
    parser.add_argument("--days", type=int, default=30, help="Look back N days in Gmail INBOX")
    parser.add_argument("--limit", type=int, default=100, help="Max recent emails to inspect")
    parser.add_argument("--dry-run", action="store_true", help="Preview classified updates without writing DB/CSV")
    parser.add_argument("--export-only", action="store_true", help="Rebuild CSV from SQLite without IMAP/Gemini")
    parser.add_argument("--csv", default=DEFAULT_TRACKER_CSV, help="Output CSV path")

    # Quick manual logging (0 tokens, no Gmail required)
    parser.add_argument("--log", action="store_true", help="Manually log a single application")
    parser.add_argument("--company", default="", help="Company name (with --log)")
    parser.add_argument("--role", default="", help="Role title (with --log)")
    parser.add_argument(
        "--status",
        default="Applied",
        choices=["Applied", "Assessment", "Interview", "Offer", "Rejected"],
        help="Application status (with --log)",
    )
    parser.add_argument("--url", default="", help="Portal URL (with --log)")
    parser.add_argument("--notes", default="", help="Optional notes (with --log)")
    args = parser.parse_args()

    init_db()

    if args.log:
        if not args.company or not args.role:
            parser.error("--log requires both --company and --role")
        today = datetime.now().strftime("%Y-%m-%d")
        action = upsert_application(
            company=args.company,
            role=args.role,
            status=args.status,
            email_date=today,
            portal_url=args.url,
            notes=args.notes,
        )
        csv_path = export_applications_csv(output_path=args.csv)
        print(f"Logged ({action}): {args.company} | {args.role} | {args.status}")
        print(f"Tracker CSV updated: {csv_path}")
        return

    if args.export_only:
        csv_path = export_applications_csv(output_path=args.csv)
        print(f"Exported tracker CSV: {csv_path}")
        return

    stats = asyncio.run(
        async_sync_email_tracker(
            days=args.days,
            limit=args.limit,
            output_csv=args.csv,
            dry_run=args.dry_run,
        )
    )
    print(
        f"Sync complete | fetched={stats['fetched']} skipped_seen={stats['already_processed']} "
        f"filtered={stats['filtered_out']} classified={stats['classified']} "
        f"inserted={stats['inserted']} updated={stats['updated']} unchanged={stats['unchanged']}"
    )
    if stats["csv_path"]:
        print(f"Tracker CSV updated: {stats['csv_path']}")


if __name__ == "__main__":
    main()
