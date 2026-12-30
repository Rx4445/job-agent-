# Stage 15: Mid-Size Watchlist, Automated Action Queue & Safe Gmail Drafts

## Overview
Stage 15 shifts the job search pipeline toward **mid-size India/Remote startups (0–2 YoE)** and turns `job-agent` into an unattended **Ready-to-Apply Action Queue**:
1. **Verified Mid-Size Watchlist (`MIDSIZED_WATCHLIST` in `boards.py`):** 17 live-verified Greenhouse/Lever/Ashby boards (`sarvam`, `composio`, `truefoundry`, `signoz`, `headout`, `cred`, `observeai`, `assemblyai`, `druva`, `linear`, `atlan`, `devrev`, `nurix`, `meesho`, `groww`, `slice`, `fi`).
2. **Parsing Bug Fixes (`boards.py`):**
   - Double-escaped Greenhouse HTML (`&lt;p&gt;`) is unescaped once inside `fetch_greenhouse_jobs` before stripping tags.
   - `EXP_PREFIX_PATTERN` catches prefix formats like `Exp: 3-15yrs` so `--max-yoe` filters them cleanly.
3. **Excel-Ready Action Queue (`todo_items` in `db.py`, `applications/todo_queue.csv`):**
   - Tracks `APPLY`, `FOLLOW_UP`, and `COMPLETE_APP` action items.
   - Auto-reconciles `READY` / `DISCOVERED` / `TODO` items to `APPLIED` when confirmation emails land in `applications`.
   - Enforces a daily auto-prep cap (`count_packets_prepared_today`) to respect Gemini free-tier quotas.
4. **Safe Gmail Draft Creator (`mailer.py`):**
   - Builds MIME emails with PDF attachments (`Aarya_Pradhan_Resume.pdf` + cover letter PDF).
   - Default mode appends drafts to `[Gmail]/Drafts` over IMAP SSL using existing `GMAIL_USER` / `GMAIL_APP_PASSWORD` — **never sends cold emails unattended**.
   - Optional `--send` requires typing the exact recipient email address to confirm.
5. **Unattended 4×/day Runner (`daily_sweep.py` + `scripts/setup_daily_sweep.ps1`):**
   - Scheduled at **08:30, 12:30, 16:30, 20:30 IST** via Windows Task Scheduler (`StartWhenAvailable` enabled).
   - Logs posting-frequency telemetry to `reports/sweep_telemetry.csv` and errors to `reports/daily_sweep.log`.
   - Writes `applications/todo_queue.csv` and `reports/todo_today.md` on every run.

---

## Automated vs. Human-in-the-Loop Boundary
- **100% Automated:** Inbox sync, mid-size discovery sweeps, YoE filtering, URL dedupe, capped packet + audited PDF generation, outreach generation, Gmail Draft creation with PDFs attached, `todo_queue.csv` export, and auto-checking off confirmed applications.
- **Last 60 Seconds (You):** Verify the recipient address & click **Send** in Gmail Drafts; open the portal URL, complete custom questions / CAPTCHA, and click **Submit**.

---

## How to Test & Use

```powershell
# Run Stage 15 tests
.\.venv\Scripts\python.exe -m unittest test_boards.py test_db.py test_mailer.py test_daily_sweep.py -v

# Run full project test suite
.\.venv\Scripts\python.exe -m unittest discover

# 0-token mid-size discovery preview
.\.venv\Scripts\python.exe boards.py --watchlist midsized --india-only --max-yoe 2 --discover-only

# Run one full daily sweep manually (discovery + tracker only)
.\.venv\Scripts\python.exe daily_sweep.py --no-prep

# Run one full sweep preparing up to 1 ready-to-apply packet + Gmail Draft
.\.venv\Scripts\python.exe daily_sweep.py --max-prep 1

# Create a Gmail Draft manually from any Stage 11 outreach packet
.\.venv\Scripts\python.exe mailer.py --outreach applications\<outreach>.md --attach applications\Aarya_Pradhan_Resume.pdf --draft

# Register / remove 4x/day Windows Task Scheduler job
.\scripts\setup_daily_sweep.ps1
.\scripts\setup_daily_sweep.ps1 -Remove
```
