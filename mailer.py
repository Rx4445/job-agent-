import argparse
import imaplib
import mimetypes
import os
import re
import smtplib
import time
from email.message import EmailMessage

from dotenv import load_dotenv

load_dotenv()

IMAP_HOST = "imap.gmail.com"
IMAP_PORT = 993
SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 465
DRAFTS_MAILBOX = "[Gmail]/Drafts"


def _get_gmail_credentials(
    gmail_user: str | None = None,
    gmail_password: str | None = None,
) -> tuple[str, str]:
    user = (gmail_user if gmail_user is not None else os.getenv("GMAIL_USER", "")).strip()
    password = (gmail_password if gmail_password is not None else os.getenv("GMAIL_APP_PASSWORD", "")).strip()
    if not user or not password:
        raise ValueError(
            "Missing GMAIL_USER or GMAIL_APP_PASSWORD in .env. "
            "Generate a Gmail App Password and add it to .env."
        )
    return user, password


# Called by: daily_sweep.py, __main__ (this file) | tests: test_mailer.py
def parse_outreach_packet(filepath: str) -> dict:
    """Parses company, role, first recommended subject line, and cold email body from a Stage 11 packet."""
    with open(filepath, "r", encoding="utf-8") as f:
        text = f.read()

    company = ""
    role = ""
    header_match = re.search(r"#\s*Recruiter Cold Outreach Packet:\s*(.+?)\s+at\s+(.+)", text)
    if header_match:
        role = header_match.group(1).strip()
        company = header_match.group(2).strip()

    subject = ""
    subject_section = re.search(r"##\s*.*?Recommended Subject Lines\s*\n(.*?)(?:\n---|\n##|\Z)", text, re.DOTALL)
    if subject_section:
        subj_match = re.search(r"-\s*`([^`]+)`", subject_section.group(1))
        if subj_match:
            subject = subj_match.group(1).strip()

    body = ""
    email_section = re.search(
        r"##\s*.*?Cold Email Draft.*?\n+```(?:text)?\s*\n(.*?)\n```",
        text,
        re.DOTALL,
    )
    if email_section:
        body = email_section.group(1).strip()

    if not subject and role and company:
        subject = f"{role} application — {company}"
    if not body:
        raise ValueError(f"Could not parse cold email body from outreach packet: {filepath}")

    return {"company": company, "role": role, "subject": subject, "body": body}


# Called by: daily_sweep.py, __main__ (this file) | tests: test_mailer.py
def build_email_message(
    subject: str,
    body: str,
    to_addr: str = "",
    from_addr: str = "",
    attachments: list[str] | None = None,
) -> EmailMessage:
    """Builds a MIME EmailMessage with optional PDF/file attachments."""
    msg = EmailMessage()
    if from_addr:
        msg["From"] = from_addr
    if to_addr:
        msg["To"] = to_addr
    msg["Subject"] = subject
    msg.set_content(body)

    for path in attachments or []:
        if not path or not os.path.exists(path):
            raise FileNotFoundError(f"Attachment not found: {path}")
        ctype, encoding = mimetypes.guess_type(path)
        if ctype is None or encoding is not None:
            ctype = "application/octet-stream"
        maintype, subtype = ctype.split("/", 1)
        with open(path, "rb") as f:
            msg.add_attachment(
                f.read(),
                maintype=maintype,
                subtype=subtype,
                filename=os.path.basename(path),
            )

    return msg


# Called by: daily_sweep.py, __main__ (this file) | tests: test_mailer.py
def save_gmail_draft(
    msg: EmailMessage,
    gmail_user: str | None = None,
    gmail_password: str | None = None,
    drafts_mailbox: str = DRAFTS_MAILBOX,
) -> str:
    """Appends an EmailMessage to Gmail Drafts via IMAP SSL (never sends automatically)."""
    user, password = _get_gmail_credentials(gmail_user, gmail_password)
    if not msg.get("From"):
        msg["From"] = user

    raw_bytes = msg.as_bytes()
    with imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT) as mail:
        mail.login(user, password)
        status, _ = mail.append(
            drafts_mailbox,
            "\\Draft",
            imaplib.Time2Internaldate(time.time()),
            raw_bytes,
        )
        if status != "OK":
            raise RuntimeError(f"Gmail IMAP APPEND to '{drafts_mailbox}' failed with status: {status}")
    return drafts_mailbox


# Called by: daily_sweep.py (self-digest only), __main__ (confirmed --send only) | tests: test_mailer.py
def send_email_smtp(
    msg: EmailMessage,
    gmail_user: str | None = None,
    gmail_password: str | None = None,
) -> None:
    """Sends an EmailMessage via Gmail SMTP SSL."""
    user, password = _get_gmail_credentials(gmail_user, gmail_password)
    if not msg.get("From"):
        msg["From"] = user
    if not msg.get("To"):
        raise ValueError("Cannot send email without a 'To' recipient.")

    with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT) as server:
        server.login(user, password)
        server.send_message(msg)


def main():
    parser = argparse.ArgumentParser(description="Stage 15A: Safe Gmail Draft Creator & Confirmed Mailer")
    parser.add_argument("--outreach", default=None, help="Path to Stage 11 outreach Markdown packet")
    parser.add_argument("--to", default="", help="Recipient email address (optional for --draft)")
    parser.add_argument("--subject", default="", help="Email subject (overrides --outreach subject)")
    parser.add_argument("--body", default="", help="Plain-text email body")
    parser.add_argument("--body-file", default=None, help="Path to plain-text body file")
    parser.add_argument("--attach", action="append", default=[], help="Attachment path (repeatable)")
    parser.add_argument("--send", action="store_true", help="Send via SMTP after typing exact recipient to confirm")
    parser.add_argument("--draft", action="store_true", help="Save to Gmail Drafts (default behavior)")
    args = parser.parse_args()

    subject = args.subject
    body = args.body

    if args.outreach:
        parsed = parse_outreach_packet(args.outreach)
        subject = subject or parsed["subject"]
        body = body or parsed["body"]
    elif args.body_file:
        with open(args.body_file, "r", encoding="utf-8") as f:
            body = f.read().strip()

    if not subject or not body:
        parser.error("Provide --outreach <packet.md> or both --subject and --body/--body-file.")

    msg = build_email_message(
        subject=subject,
        body=body,
        to_addr=args.to.strip(),
        attachments=args.attach,
    )

    if args.send:
        recipient = args.to.strip()
        if not recipient:
            parser.error("--send requires --to <recipient_email>.")
        confirm = input(f"Type exact recipient email '{recipient}' to confirm send: ").strip()
        if confirm != recipient:
            print("Confirmation mismatch. Aborted without sending.")
            return
        send_email_smtp(msg)
        print(f"Email sent to {recipient} | Subject: {subject}")
    else:
        mailbox = save_gmail_draft(msg)
        print(f"Draft saved to {mailbox} | To: {args.to or '(fill in before sending)'} | Subject: {subject}")


if __name__ == "__main__":
    main()
