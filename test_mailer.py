import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from mailer import (
    build_email_message,
    parse_outreach_packet,
    save_gmail_draft,
    send_email_smtp,
)

SAMPLE_OUTREACH_MD = """# Recruiter Cold Outreach Packet: Deployment Engineer at Sarvam
**Generated:** 2026-12-31 08:30:00  
**Target Company:** Sarvam | **Role:** Deployment Engineer

---

## 📧 Recommended Subject Lines
- `Deployment Engineer / Aarya Pradhan`
- `Shipping Python + SQL agent workflows at Sarvam`

---

## ✉️ Cold Email Draft (<120 words)

```text
Hi Sarvam team,

I built an autonomous multi-agent system in Python with SQLite caching and a 108-test suite.

Open to a quick 10-minute chat?

Best,
Aarya
```

---

## 💬 LinkedIn InMail / Direct Message (<75 words)

```text
Hi, I would love to chat about Deployment Engineer at Sarvam.
```
"""


class TestMailer(unittest.TestCase):
    def test_parse_outreach_packet_extracts_fields(self):
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as tmp:
            tmp.write(SAMPLE_OUTREACH_MD)
            tmp_path = tmp.name
        try:
            parsed = parse_outreach_packet(tmp_path)
            self.assertEqual(parsed["company"], "Sarvam")
            self.assertEqual(parsed["role"], "Deployment Engineer")
            self.assertEqual(parsed["subject"], "Deployment Engineer / Aarya Pradhan")
            self.assertIn("108-test suite", parsed["body"])
            self.assertNotIn("LinkedIn", parsed["body"])
        finally:
            os.remove(tmp_path)

    def test_build_email_message_attaches_pdf(self):
        with tempfile.NamedTemporaryFile("wb", suffix=".pdf", delete=False) as tmp:
            tmp.write(b"%PDF-1.4 fake pdf bytes")
            pdf_path = tmp.name
        try:
            msg = build_email_message(
                subject="Hello",
                body="Body text",
                to_addr="recruiter@example.com",
                attachments=[pdf_path],
            )
            self.assertEqual(msg["To"], "recruiter@example.com")
            self.assertEqual(msg["Subject"], "Hello")
            attachments = list(msg.iter_attachments())
            self.assertEqual(len(attachments), 1)
            self.assertEqual(attachments[0].get_content_type(), "application/pdf")
            self.assertEqual(attachments[0].get_filename(), os.path.basename(pdf_path))
        finally:
            os.remove(pdf_path)

    def test_build_email_message_missing_attachment_raises(self):
        with self.assertRaises(FileNotFoundError):
            build_email_message(subject="Hi", body="Test", attachments=["does_not_exist.pdf"])

    @patch("mailer.imaplib.IMAP4_SSL")
    def test_save_gmail_draft_appends_to_drafts(self, mock_imap_cls):
        mock_mail = MagicMock()
        mock_mail.append.return_value = ("OK", [b"[APPENDUID 1 2]"])
        mock_imap_cls.return_value.__enter__.return_value = mock_mail

        msg = build_email_message(subject="Draft Test", body="Hello world")
        mailbox = save_gmail_draft(msg, gmail_user="me@gmail.com", gmail_password="app-password")

        self.assertEqual(mailbox, "[Gmail]/Drafts")
        mock_mail.login.assert_called_once_with("me@gmail.com", "app-password")
        mock_mail.append.assert_called_once()
        append_args = mock_mail.append.call_args[0]
        self.assertEqual(append_args[0], "[Gmail]/Drafts")
        self.assertEqual(append_args[1], "\\Draft")
        self.assertIn(b"Subject: Draft Test", append_args[3])

    @patch("mailer.smtplib.SMTP_SSL")
    def test_send_email_smtp_requires_recipient(self, mock_smtp_cls):
        msg = build_email_message(subject="No To", body="Hello")
        with self.assertRaises(ValueError):
            send_email_smtp(msg, gmail_user="me@gmail.com", gmail_password="app-password")
        mock_smtp_cls.assert_not_called()

    @patch("mailer.smtplib.SMTP_SSL")
    def test_send_email_smtp_sends_when_valid(self, mock_smtp_cls):
        mock_server = MagicMock()
        mock_smtp_cls.return_value.__enter__.return_value = mock_server

        msg = build_email_message(subject="Hi", body="Hello", to_addr="target@example.com")
        send_email_smtp(msg, gmail_user="me@gmail.com", gmail_password="app-password")

        mock_server.login.assert_called_once_with("me@gmail.com", "app-password")
        mock_server.send_message.assert_called_once_with(msg)


if __name__ == "__main__":
    unittest.main()
