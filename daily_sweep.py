import argparse
import asyncio
import csv
import os
import traceback
from datetime import datetime

from agent import AgentState, load_resume_text, save_application_packet
from auditor import async_generate_audited_cover_letter
from boards import MIDSIZED_WATCHLIST, sweep_watchlist
from db import (
    DB_FILE,
    compute_resume_hash,
    count_packets_prepared_today,
    get_applications,
    get_candidate_profile,
    get_existing_job,
    get_todo_items,
    init_db,
    reconcile_todos_with_applications,
    save_candidate_profile,
    save_job,
    upsert_todo_item,
)
from extract import JobPosting, async_extract_job
from mailer import build_email_message, parse_outreach_packet, save_gmail_draft, send_email_smtp
from matcher import match_job_and_resume
from outreach import async_generate_outreach, save_outreach_packet
from resume import Resume, async_extract_resume
from tracker import async_sync_email_tracker

DEFAULT_TODO_CSV = os.path.join("applications", "todo_queue.csv")
DEFAULT_BRIEF_MD = os.path.join("reports", "todo_today.md")
DEFAULT_TELEMETRY_CSV = os.path.join("reports", "sweep_telemetry.csv")
DEFAULT_LOG_FILE = os.path.join("reports", "daily_sweep.log")
DEFAULT_RESUME_MD = "resume.md"
DEFAULT_RESUME_PDF = os.path.join("applications", "Aarya_Pradhan_Resume.pdf")


def _log_line(message: str, log_path: str = DEFAULT_LOG_FILE) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(log_path)), exist_ok=True)
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {message}"
    print(line)
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def _compute_priority(job: dict) -> str:
    score = job.get("discovery_score", 0)
    tags = job.get("discovery_tags", [])
    if score >= 55 or "TIER-1-NICHE" in tags:
        return "P1"
    if score >= 45:
        return "P2"
    return "P3"


def _format_yoe(job: dict) -> str:
    req = job.get("required_min_yoe")
    if req is None:
        return "Not stated"
    return f"0-{req}" if req <= 2 else str(req)


def _sync_action_items_from_applications(today: str, db_path: str = DB_FILE) -> int:
    """Surfaces pending Assessment follow-ups and incomplete-application reminders as todo items."""
    added = 0
    for app in get_applications(db_path=db_path):
        company = app.get("company", "").strip()
        role = app.get("role", "").strip()
        status = app.get("status", "").strip()
        notes = app.get("notes", "")
        notes_l = notes.lower()

        if status == "Assessment":
            res = upsert_todo_item(
                item_key=f"followup:{company.lower()}:{role.lower()}",
                company=company,
                role=role,
                added_date=app.get("last_email_date") or today,
                priority="P1",
                action_type="FOLLOW_UP",
                status="TODO",
                portal_url=app.get("portal_url", ""),
                contact_hint=f"Recruiter / hiring contact at {company}",
                notes=notes or "Assessment pending response — follow up if >5 days quiet.",
                db_path=db_path,
            )
            if res == "inserted":
                added += 1
        elif "complete your" in notes_l or "in-progress" in notes_l:
            res = upsert_todo_item(
                item_key=f"complete:{company.lower()}:{role.lower()}",
                company=company,
                role=role,
                added_date=app.get("last_email_date") or today,
                priority="P1",
                action_type="COMPLETE_APP",
                status="TODO",
                portal_url=app.get("portal_url", ""),
                contact_hint=app.get("sender", ""),
                notes=notes,
                db_path=db_path,
            )
            if res == "inserted":
                added += 1
    return added


# Called by: run_daily_sweep (this file) | tests: test_daily_sweep.py
def export_todo_csv(output_path: str = DEFAULT_TODO_CSV, db_path: str = DB_FILE) -> str:
    """Exports the SQLite todo_items table to an Excel-ready UTF-8-BOM CSV."""
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    rows = get_todo_items(db_path=db_path)
    fieldnames = [
        "ID",
        "Priority",
        "Action Type",
        "Status",
        "Added Date",
        "Company",
        "Role",
        "Location",
        "YoE",
        "Score",
        "Portal URL",
        "Cover Letter PDF",
        "Resume PDF",
        "Outreach Packet",
        "Gmail Draft",
        "Contact Hint",
        "Notes",
    ]
    with open(output_path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for r in rows:
            writer.writerow(
                {
                    "ID": r["id"],
                    "Priority": r["priority"],
                    "Action Type": r["action_type"],
                    "Status": r["status"],
                    "Added Date": r["added_date"],
                    "Company": r["company"],
                    "Role": r["role"],
                    "Location": r["location"],
                    "YoE": r["yoe"],
                    "Score": r["score"],
                    "Portal URL": r["portal_url"],
                    "Cover Letter PDF": r["cover_letter_pdf"],
                    "Resume PDF": r["resume_pdf"],
                    "Outreach Packet": r["outreach_packet"],
                    "Gmail Draft": r["gmail_draft"],
                    "Contact Hint": r["contact_hint"],
                    "Notes": r["notes"],
                }
            )
    return output_path


def _write_telemetry_row(
    telemetry_path: str,
    ranked_count: int,
    new_count: int,
    prepared_count: int,
    reconciled_count: int,
    tracker_summary: str,
) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(telemetry_path)), exist_ok=True)
    exists = os.path.exists(telemetry_path)
    with open(telemetry_path, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if not exists:
            writer.writerow(
                ["timestamp", "ranked_matches", "new_inserted", "packets_prepared", "reconciled", "tracker_status"]
            )
        writer.writerow(
            [
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                ranked_count,
                new_count,
                prepared_count,
                reconciled_count,
                tracker_summary,
            ]
        )


def _write_today_brief(
    brief_path: str,
    db_path: str = DB_FILE,
    tracker_summary: str = "",
) -> str:
    os.makedirs(os.path.dirname(os.path.abspath(brief_path)), exist_ok=True)
    items = get_todo_items(db_path=db_path)
    ready = [i for i in items if i["status"] == "READY"]
    action_items = [i for i in items if i["status"] == "TODO"]
    discovered = [i for i in items if i["status"] == "DISCOVERED"]

    lines = [
        f"# Daily Job Action Brief ({datetime.now().strftime('%Y-%m-%d %H:%M')})",
        "",
        f"- **Tracker sync:** {tracker_summary or 'skipped'}",
        f"- **Ready to apply (PDF + Draft):** {len(ready)}",
        f"- **Pending action items / follow-ups:** {len(action_items)}",
        f"- **Discovered backlog (0-token queue):** {len(discovered)}",
        "",
        "## 1. Ready to Apply Now",
    ]
    if not ready:
        lines.append("_No pre-built packets waiting right now._")
    else:
        for i in ready:
            lines.append(
                f"- **[{i['priority']}] {i['company']} — {i['role']}** ({i['location']}, Score: {i['score']}, Gmail Draft: {i['gmail_draft']})"
            )
            lines.append(f"  - Portal: {i['portal_url']}")
            if i["cover_letter_pdf"]:
                lines.append(f"  - Cover Letter PDF: `{i['cover_letter_pdf']}`")
            if i["outreach_packet"]:
                lines.append(f"  - Outreach: `{i['outreach_packet']}`")
            if i["contact_hint"]:
                lines.append(f"  - Contact Hint: {i['contact_hint']}")

    lines.extend(["", "## 2. Follow-ups & Reminders"])
    if not action_items:
        lines.append("_No pending follow-ups or incomplete-application reminders._")
    else:
        for i in action_items:
            lines.append(f"- **[{i['action_type']}] {i['company']} — {i['role']}**: {i['notes']}")

    lines.extend(["", "## 3. Discovered Backlog (Top 10)"])
    if not discovered:
        lines.append("_Backlog empty._")
    else:
        for i in discovered[:10]:
            lines.append(
                f"- **[{i['priority']}] {i['company']} — {i['role']}** ({i['location']}, Score: {i['score']}) — {i['portal_url']}"
            )

    content = "\n".join(lines) + "\n"
    with open(brief_path, "w", encoding="utf-8") as f:
        f.write(content)
    return content


async def _prepare_single_job_packet(
    job_dict: dict,
    resume_path: str = DEFAULT_RESUME_MD,
    resume_pdf_path: str = DEFAULT_RESUME_PDF,
    output_dir: str = "applications",
    db_path: str = DB_FILE,
    create_draft: bool = True,
) -> dict:
    """Runs extract -> match -> audited cover letter PDF -> outreach -> Gmail Draft for one job."""
    resume_text = load_resume_text(resume_path)
    resume_hash = compute_resume_hash(resume_text)
    cached_profile = get_candidate_profile(resume_hash, db_path=db_path)

    if cached_profile:
        candidate = Resume(
            name=cached_profile["name"],
            experience_years=cached_profile["experience_years"],
            field=cached_profile["field"],
            skills=cached_profile["skills"],
        )
    else:
        candidate = await async_extract_resume(resume_text)
        save_candidate_profile(
            resume_hash, candidate.name, candidate.experience_years, candidate.field, candidate.skills, db_path=db_path
        )

    title = job_dict["title"]
    company = job_dict["company"]
    existing = get_existing_job(title, company, db_path=db_path)
    if existing:
        job = JobPosting(title=existing["title"], company=existing["company"], skills=existing["skills"])
    else:
        job = await async_extract_job(job_dict["raw_content"])
        if not job.title or job.title.lower() == "not specified":
            job.title = title
        if not job.company or job.company.lower() == "not specified":
            job.company = company
        save_job(job.title, job.company, job.skills, db_path=db_path)

    match = match_job_and_resume(job, candidate)
    cover_letter, audit_history = await async_generate_audited_cover_letter(
        job=job,
        match=match,
        resume_text=resume_text,
    )
    outreach_draft = await async_generate_outreach(
        job=job,
        match=match,
        resume_text=resume_text,
    )
    outreach_path = save_outreach_packet(outreach_draft, output_dir=output_dir)

    state = AgentState(
        posting_text=job_dict.get("raw_content", ""),
        resume_text=resume_text,
        candidate=candidate,
        job=job,
        match=match,
        decision="APPROVED",
        cover_letter=cover_letter,
        audit_history=audit_history,
        outreach_draft=outreach_draft,
        outreach_path=outreach_path,
        logs=[
            f"Auto-prepared by daily_sweep.py for {job_dict.get('url', '')}",
            f"Match score: {match.match_score}% | Audit: {audit_history[-1].score}/10",
        ],
    )
    save_application_packet(state, output_dir=output_dir)

    draft_status = "No"
    if create_draft:
        try:
            parsed = parse_outreach_packet(outreach_path)
            attachments = []
            if os.path.exists(resume_pdf_path):
                attachments.append(resume_pdf_path)
            if state.cover_letter_pdf_path and os.path.exists(state.cover_letter_pdf_path):
                attachments.append(state.cover_letter_pdf_path)
            msg = build_email_message(
                subject=parsed["subject"],
                body=parsed["body"],
                to_addr="",
                attachments=attachments,
            )
            save_gmail_draft(msg)
            draft_status = "Yes"
        except Exception as e:
            _log_line(f"[WARN] Gmail Draft skipped for {company} - {title}: {e}")

    audit_score = f"{audit_history[-1].score}/10" if audit_history else "n/a"
    return {
        "score": f"{match.match_score}%",
        "cover_letter_pdf": state.cover_letter_pdf_path or "",
        "resume_pdf": resume_pdf_path if os.path.exists(resume_pdf_path) else "",
        "outreach_packet": outreach_path,
        "gmail_draft": draft_status,
        "notes": f"Auditor {audit_score}; auto-prepared {datetime.now().strftime('%Y-%m-%d %H:%M')}",
    }


# Called by: main (this file) | tests: test_daily_sweep.py
async def run_daily_sweep(
    companies: list[str] | tuple[str, ...] = MIDSIZED_WATCHLIST,
    max_yoe: int = 2,
    max_prep: int = 3,
    no_prep: bool = False,
    create_drafts: bool = True,
    email_digest: bool = False,
    db_path: str = DB_FILE,
    todo_csv: str = DEFAULT_TODO_CSV,
    brief_md: str = DEFAULT_BRIEF_MD,
    telemetry_csv: str = DEFAULT_TELEMETRY_CSV,
    log_file: str = DEFAULT_LOG_FILE,
    output_dir: str = "applications",
) -> dict:
    """Runs email sync, todo reconciliation, mid-size discovery, capped auto-prep, and exports."""
    init_db(db_path=db_path)
    today = datetime.now().strftime("%Y-%m-%d")
    tracker_summary = "error"

    # 1. Sync Gmail inbox -> applications + job_tracker.csv
    try:
        stats = await async_sync_email_tracker(db_path=db_path)
        tracker_summary = (
            f"fetched={stats['fetched']} classified={stats['classified']} "
            f"inserted={stats['inserted']} updated={stats['updated']}"
        )
        _log_line(f"[1/5] Tracker sync OK | {tracker_summary}", log_file)
    except Exception as e:
        tracker_summary = f"failed: {type(e).__name__}"
        _log_line(f"[1/5] Tracker sync FAILED (continuing): {e}", log_file)

    # 2. Reconcile open APPLY items against applications + add follow-up/reminder items
    reconciled = reconcile_todos_with_applications(db_path=db_path)
    action_added = _sync_action_items_from_applications(today, db_path=db_path)
    _log_line(f"[2/5] Reconciled={reconciled} | New action items={action_added}", log_file)

    # 3. Sweep mid-size watchlist (0 Gemini tokens)
    ranked_jobs: list[dict] = []
    try:
        ranked_jobs = await sweep_watchlist(
            companies=companies,
            india_only=True,
            max_yoe=max_yoe,
            discover_only=True,
            return_ranked=True,
        )
    except Exception as e:
        _log_line(f"[3/5] Watchlist sweep FAILED: {e}", log_file)

    applied_pairs = {
        (a["company"].strip().lower(), a["role"].strip().lower())
        for a in get_applications(db_path=db_path)
    }

    jobs_by_url: dict[str, dict] = {}
    new_inserted = 0
    for job in ranked_jobs:
        url = job.get("url") or f"ats:{job.get('company')}:{job.get('id', job.get('title'))}"
        jobs_by_url[url] = job
        initial_status = (
            "APPLIED"
            if (job.get("company", "").strip().lower(), job.get("title", "").strip().lower()) in applied_pairs
            else "DISCOVERED"
        )
        res = upsert_todo_item(
            item_key=url,
            company=job.get("company", ""),
            role=job.get("title", ""),
            added_date=today,
            priority=_compute_priority(job),
            action_type="APPLY",
            status=initial_status,
            location=job.get("location", ""),
            yoe=_format_yoe(job),
            score=str(job.get("discovery_score", 0)),
            portal_url=url,
            resume_pdf=DEFAULT_RESUME_PDF if os.path.exists(DEFAULT_RESUME_PDF) else "",
            contact_hint=f"Recruiter / Eng Lead at {job.get('company', '')} on LinkedIn",
            notes=f"Tags: {', '.join(job.get('discovery_tags', []))}",
            db_path=db_path,
        )
        if res == "inserted" and initial_status == "DISCOVERED":
            new_inserted += 1
    _log_line(f"[3/5] Discovery OK | ranked={len(ranked_jobs)} new_inserted={new_inserted}", log_file)

    # 4. Auto-prepare up to daily cap of highest-priority DISCOVERED jobs
    already_prepared = count_packets_prepared_today(today, db_path=db_path)
    remaining_budget = 0 if no_prep else max(0, max_prep - already_prepared)
    prepared_now = 0

    if remaining_budget > 0:
        candidates = [
            item
            for item in get_todo_items(db_path=db_path)
            if item["action_type"] == "APPLY"
            and item["status"] == "DISCOVERED"
            and item["item_key"] in jobs_by_url
        ]
        # Prep highest-scoring discovery matches first, not newest-inserted row
        candidates.sort(
            key=lambda item: jobs_by_url[item["item_key"]].get("discovery_score", 0),
            reverse=True,
        )
        for item in candidates[:remaining_budget]:
            try:
                _log_line(f"[4/5] Preparing packet: {item['company']} — {item['role']}...", log_file)
                enriched = await _prepare_single_job_packet(
                    jobs_by_url[item["item_key"]],
                    output_dir=output_dir,
                    db_path=db_path,
                    create_draft=create_drafts,
                )
                upsert_todo_item(
                    item_key=item["item_key"],
                    company=item["company"],
                    role=item["role"],
                    added_date=item["added_date"],
                    priority=item["priority"],
                    action_type="APPLY",
                    status="READY",
                    location=item["location"],
                    yoe=item["yoe"],
                    score=enriched["score"],
                    portal_url=item["portal_url"],
                    cover_letter_pdf=enriched["cover_letter_pdf"],
                    resume_pdf=enriched["resume_pdf"],
                    outreach_packet=enriched["outreach_packet"],
                    gmail_draft=enriched["gmail_draft"],
                    contact_hint=item["contact_hint"],
                    notes=enriched["notes"],
                    prepared_date=today,
                    db_path=db_path,
                )
                prepared_now += 1
            except Exception as e:
                _log_line(
                    f"[4/5] Packet prep stopped for {item['company']} — {item['role']}: {e}",
                    log_file,
                )
                if "429" in str(e):
                    _log_line("[4/5] Hit Gemini 429 quota limit; stopping auto-prep for this run.", log_file)
                    break
    else:
        _log_line(
            f"[4/5] Auto-prep skipped (no_prep={no_prep}, already_today={already_prepared}, cap={max_prep})",
            log_file,
        )

    # 5. Export Excel-ready CSV, action brief, and posting-frequency telemetry
    export_todo_csv(output_path=todo_csv, db_path=db_path)
    brief_content = _write_today_brief(brief_path=brief_md, db_path=db_path, tracker_summary=tracker_summary)
    _write_telemetry_row(telemetry_csv, len(ranked_jobs), new_inserted, prepared_now, reconciled, tracker_summary)
    _log_line(f"[5/5] Exported {todo_csv}, {brief_md}, {telemetry_csv}", log_file)

    # Optional self-to-self digest (never emails recruiters unattended)
    if email_digest and (prepared_now > 0 or action_added > 0):
        gmail_user = os.getenv("GMAIL_USER", "").strip()
        if gmail_user:
            try:
                msg = build_email_message(
                    subject=f"[Job Agent] {prepared_now} ready to apply ({today})",
                    body=brief_content,
                    to_addr=gmail_user,
                )
                send_email_smtp(msg)
                _log_line(f"[DIGEST] Sent self-digest to {gmail_user}", log_file)
            except Exception as e:
                _log_line(f"[DIGEST] Failed to send self-digest: {e}", log_file)

    return {
        "tracker_summary": tracker_summary,
        "reconciled": reconciled,
        "action_added": action_added,
        "ranked": len(ranked_jobs),
        "new_inserted": new_inserted,
        "packets_prepared": prepared_now,
        "todo_csv": todo_csv,
        "brief_md": brief_md,
    }


def main():
    parser = argparse.ArgumentParser(description="Unattended 4x/day Job Agent Sweep & Action Queue Builder")
    parser.add_argument("--max-yoe", type=int, default=2, help="Max required YoE for mid-size sweep (default: 2)")
    parser.add_argument("--max-prep", type=int, default=3, help="Max full packets auto-built per day (default: 3)")
    parser.add_argument("--no-prep", action="store_true", help="Discovery + tracker only (0 Gemini tokens for prep)")
    parser.add_argument("--no-drafts", action="store_true", help="Skip creating Gmail Drafts during auto-prep")
    parser.add_argument("--email-digest", action="store_true", help="Email brief to GMAIL_USER when new items exist")
    args = parser.parse_args()

    try:
        result = asyncio.run(
            run_daily_sweep(
                max_yoe=args.max_yoe,
                max_prep=args.max_prep,
                no_prep=args.no_prep,
                create_drafts=not args.no_drafts,
                email_digest=args.email_digest,
            )
        )
        print(f"\nSweep done | {result}")
    except Exception:
        _log_line(f"[FATAL]\n{traceback.format_exc()}")
        raise


if __name__ == "__main__":
    main()
