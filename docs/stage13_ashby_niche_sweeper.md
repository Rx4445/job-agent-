# Stage 13: Ashby ATS, Weighted Niche Scorer & Concurrent Watchlist Sweeper

## Overview
Stage 13 expands job discovery across modern AI startups and fixes real-world bottlenecks uncovered during live sweeps:
1. **Ashby ATS Support (`fetch_ashby_jobs`):** Many AI startups (Cohere, Perplexity, Linear, Pinecone, Sarvam, Composio) host boards on Ashby rather than Greenhouse or Lever.
2. **Non-Exclusive Weighted Scorer (`score_job_relevance`, `rank_niche_jobs`):** Replaces blind first-`N` API slicing with a zero-token scoring system tailored to candidate strengths (`Forward Deployed`, `Solutions`, `Applied AI`, `Python/SQL/HITL`, India/Remote detection even inside `"Hybrid"` descriptions, and `0–3 YoE` / `14–25 LPA` fit).
3. **Concurrent Watchlist Sweeper (`sweep_watchlist`):** Sweeps multiple company boards in parallel using `asyncio.Semaphore`, prints a 0-token discovery preview (`--discover-only`), and reuses `_evaluate_and_dispatch_jobs` for SQLite-deduped Gemini matching and PDF/Markdown packet generation.

---

## Architectural Workflow

```mermaid
flowchart TD
    CLI["boards.py (--company / --watchlist default --india-only --discover-only)"] --> Gather["sweep_watchlist: Semaphore Concurrent Fetch"]
    Gather --> Router["fetch_live_jobs: Greenhouse -> Lever -> Ashby"]
    Router --> Ranker["rank_niche_jobs (0 Tokens): Niche Tiers + Resume Signals + India/Remote + YoE/LPA"]
    Ranker --> Preview["Top 15 Discovery Matches"]
    Preview -- "--discover-only" --> Done[Exit with 0 Gemini Tokens]
    Preview -- "Evaluate [:limit]" --> Shared["_evaluate_and_dispatch_jobs (SQLite Cache -> Match -> Packets + PDF)"]
```

---

## Key Components

### 1. Ashby Public API Connector (`fetch_ashby_jobs`)
* **Endpoint:** `GET https://api.ashbyhq.com/posting-api/job-board/{company_slug}`
* Skips unlisted roles (`isListed is False`), normalizes `title`, `location` (with `isRemote` fallback), `descriptionPlain` / HTML-cleaned `descriptionHtml`, and `jobUrl`.
* Wired into `fetch_live_jobs` as explicit `platform="ashby"` and the 3rd fallback in `platform="auto"`.

### 2. Non-Exclusive Weighted Job Discovery (`score_job_relevance`, `rank_niche_jobs`)
* Drops only non-tech noise (`Account Executive`, `Recruiter`, `Executive Assistant`, etc.) and non-engineering titles.
* Scores roles across:
  * **Role Tiers:** Tier 1 Niche (`+30`), Tier 2 Core (`+20`), Tier 3 General (`+10`).
  * **Resume Signals:** `+3` per resume/domain keyword hit (capped at `+24` so buzzwords don't overpower location or seniority).
  * **Location:** `+25` (`INDIA` scanned across `location + title + body`), `+10` (`REMOTE/APAC` in `location + title`), `-15` (`GLOBAL/ONSITE`).
  * **Seniority & Comp:** `+20` (`EARLY-CAREER` / `0-3 YOE`), `+15` (`14-25 LPA`), `-25` (`SENIOR` / `manager` / `5+ YOE`).

### 3. Concurrent Watchlist Sweeper (`sweep_watchlist`)
* Sweeps `DEFAULT_WATCHLIST` (or custom `--watchlist a,b,c`) concurrently via `asyncio.Semaphore`.
* Isolates single-board `404` or network errors with `[SKIP]` so the sweep continues cleanly.
* Supports `--discover-only` (0 Gemini tokens) and `--india-only`.

---

## How to Test

```powershell
# Run job board tests (26 tests)
.\.venv\Scripts\python.exe -m unittest test_boards.py -v

# Run full project test suite (108 tests)
.\.venv\Scripts\python.exe -m unittest discover

# Live 0-token India discovery sweep across 12 AI/SaaS companies
.\.venv\Scripts\python.exe boards.py --watchlist default --india-only --discover-only
```
