import asyncio
import html
import re
import sys
import httpx

from agent import load_resume_text
from batch import BatchJobResult, classify_batch_decision, generate_batch_applications, render_leaderboard
from db import (
    compute_resume_hash,
    get_candidate_profile,
    get_existing_job,
    init_db,
    save_candidate_profile,
    save_job,
)
from extract import JobPosting, async_extract_job
from matcher import match_job_and_resume
from resume import Resume, async_extract_resume


# Called by: fetch_greenhouse_jobs, fetch_lever_jobs, fetch_ashby_jobs (this file) | tests: test_boards.py
def clean_html_content(raw_html: str) -> str:
    """Converts raw job posting HTML from Greenhouse/Lever into clean, readable text."""
    if not raw_html:
        return ""

    text = raw_html

    # 1. Convert bullet points <li> to Markdown list items
    text = re.sub(r"<li[^>]*>", "\n- ", text, flags=re.IGNORECASE)

    # 2. Convert block boundaries to newlines
    text = re.sub(r"<(?:/p|br\s*/?|/div|/tr|/h[1-6])>", "\n", text, flags=re.IGNORECASE)

    # 3. Strip all remaining HTML tags (<span ...>, <strong>, etc.)
    text = re.sub(r"<[^>]+>", "", text)

    # 4. Unescape HTML entities (&amp; -> &, &nbsp; -> ' ', &lt; -> <)
    text = html.unescape(text)

    # 5. Clean up excessive whitespace and blank lines
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n\s*\n+", "\n\n", text)

    return text.strip()


# Called by: fetch_live_jobs (this file) | tests: test_boards.py
async def fetch_greenhouse_jobs(
    company_slug: str,
    timeout: float = 15.0,
) -> list[dict]:
    """Fetches all live open jobs for a company from Greenhouse's public API."""
    url = f"https://boards-api.greenhouse.io/v1/boards/{company_slug}/jobs?content=true"

    async with httpx.AsyncClient(timeout=timeout) as client:
        try:
            response = await client.get(url)
        except httpx.RequestError as e:
            raise ConnectionError(f"Failed to connect to Greenhouse for '{company_slug}': {e}")

        if response.status_code == 404:
            raise ValueError(f"Company board '{company_slug}' not found on Greenhouse.")

        if response.status_code != 200:
            raise RuntimeError(
                f"Greenhouse API returned HTTP {response.status_code} for '{company_slug}'."
            )

        data = response.json()
        raw_jobs = data.get("jobs", [])

        parsed_jobs = []
        for j in raw_jobs:
            job_id = str(j.get("id", ""))
            title = j.get("title", "").strip()
            location = j.get("location", {}).get("name", "Remote / Not Specified").strip()
            raw_content = j.get("content", "") or ""
            # Greenhouse often double-escapes HTML tags (&lt;p&gt;); unescape once when markup tags are escaped
            if re.search(r"&lt;/?(?:p|div|ul|ol|li|strong|em|br|h[1-6])\b", raw_content, re.IGNORECASE):
                raw_content = html.unescape(raw_content)
            clean_text = clean_html_content(raw_content)

            parsed_jobs.append(
                {
                    "id": job_id,
                    "title": title,
                    "company": company_slug.capitalize(),
                    "location": location,
                    "raw_content": clean_text,
                    "url": j.get("absolute_url", ""),
                }
            )

        return parsed_jobs


# Called by: fetch_live_jobs (this file) | tests: test_boards.py
async def fetch_lever_jobs(
    company_slug: str,
    timeout: float = 15.0,
) -> list[dict]:
    """Fetches all live open jobs for a company from Lever's public API."""
    url = f"https://api.lever.co/v0/postings/{company_slug}?mode=json"

    async with httpx.AsyncClient(timeout=timeout) as client:
        try:
            response = await client.get(url)
        except httpx.RequestError as e:
            raise ConnectionError(f"Failed to connect to Lever for '{company_slug}': {e}")

        if response.status_code == 404:
            raise ValueError(f"Company board '{company_slug}' not found on Lever.")

        if response.status_code != 200:
            raise RuntimeError(
                f"Lever API returned HTTP {response.status_code} for '{company_slug}'."
            )

        raw_jobs = response.json()
        if not isinstance(raw_jobs, list):
            error_msg = raw_jobs.get("error", f"Unexpected response from Lever for '{company_slug}'")
            raise ValueError(f"Lever error for '{company_slug}': {error_msg}")

        parsed_jobs = []
        for j in raw_jobs:
            job_id = str(j.get("id", ""))
            title = j.get("text", "").strip()
            categories = j.get("categories", {}) or {}
            location = categories.get("location", "Remote / Not Specified").strip()

            parts = []
            if j.get("descriptionPlain"):
                parts.append(j["descriptionPlain"].strip())

            for item in j.get("lists", []) or []:
                header = item.get("text", "").strip()
                content = clean_html_content(item.get("content", ""))
                if header and content:
                    parts.append(f"{header}:\n{content}")
                elif content:
                    parts.append(content)

            if j.get("additionalPlain"):
                parts.append(j["additionalPlain"].strip())

            full_text = "\n\n".join(parts) if parts else clean_html_content(j.get("description", ""))

            parsed_jobs.append(
                {
                    "id": job_id,
                    "title": title,
                    "company": company_slug.capitalize(),
                    "location": location,
                    "raw_content": full_text,
                    "url": j.get("hostedUrl", ""),
                }
            )

        return parsed_jobs


# Called by: fetch_live_jobs (this file) | tests: test_boards.py
async def fetch_ashby_jobs(
    company_slug: str,
    timeout: float = 15.0,
) -> list[dict]:
    """Fetches all live open jobs for a company from Ashby's public API."""
    url = f"https://api.ashbyhq.com/posting-api/job-board/{company_slug}"

    async with httpx.AsyncClient(timeout=timeout) as client:
        try:
            response = await client.get(url)
        except httpx.RequestError as e:
            raise ConnectionError(f"Failed to connect to Ashby for '{company_slug}': {e}")

        if response.status_code == 404:
            raise ValueError(f"Company board '{company_slug}' not found on Ashby.")

        if response.status_code != 200:
            raise RuntimeError(
                f"Ashby API returned HTTP {response.status_code} for '{company_slug}'."
            )

        data = response.json()
        if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
            error_msg = (
                data.get("error", f"Unexpected response from Ashby for '{company_slug}'")
                if isinstance(data, dict)
                else f"Unexpected response from Ashby for '{company_slug}'"
            )
            raise ValueError(f"Ashby error for '{company_slug}': {error_msg}")

        parsed_jobs = []
        for j in data["jobs"]:
            if j.get("isListed") is False:
                continue

            job_id = str(j.get("id", ""))
            title = (j.get("title") or "").strip()
            location = (j.get("location") or "").strip()
            if not location:
                location = "Remote" if j.get("isRemote") else "Remote / Not Specified"

            plain_desc = (j.get("descriptionPlain") or "").strip()
            full_text = plain_desc if plain_desc else clean_html_content(j.get("descriptionHtml", ""))

            parsed_jobs.append(
                {
                    "id": job_id,
                    "title": title,
                    "company": company_slug.capitalize(),
                    "location": location,
                    "raw_content": full_text,
                    "url": j.get("jobUrl", ""),
                }
            )

        return parsed_jobs


# Called by: ingest_live_board_and_rank (this file) | tests: test_boards.py
async def fetch_live_jobs(
    company_slug: str,
    platform: str = "auto",
    timeout: float = 15.0,
) -> tuple[list[dict], str]:
    """Unified ATS router: fetches jobs from Greenhouse, Lever, Ashby, or auto-detects."""
    platform_clean = platform.lower().strip()

    if platform_clean == "greenhouse":
        jobs = await fetch_greenhouse_jobs(company_slug, timeout=timeout)
        return jobs, "greenhouse"

    if platform_clean == "lever":
        jobs = await fetch_lever_jobs(company_slug, timeout=timeout)
        return jobs, "lever"

    if platform_clean == "ashby":
        jobs = await fetch_ashby_jobs(company_slug, timeout=timeout)
        return jobs, "ashby"

    if platform_clean == "auto":
        # 1. Probe Greenhouse first
        try:
            jobs = await fetch_greenhouse_jobs(company_slug, timeout=timeout)
            return jobs, "greenhouse"
        except (ValueError, RuntimeError):
            pass

        # 2. Fallback to Lever
        try:
            jobs = await fetch_lever_jobs(company_slug, timeout=timeout)
            return jobs, "lever"
        except (ValueError, RuntimeError):
            pass

        # 3. Fallback to Ashby
        try:
            jobs = await fetch_ashby_jobs(company_slug, timeout=timeout)
            return jobs, "ashby"
        except (ValueError, RuntimeError):
            pass

        raise ValueError(
            f"Company board '{company_slug}' not found on either Greenhouse, Lever, or Ashby."
        )

    raise ValueError(f"Unsupported ATS platform '{platform}'. Supported: 'greenhouse', 'lever', 'ashby', 'auto'.")


# Called by: standalone (no core callers) | tests: test_boards.py
def filter_relevant_jobs(
    jobs: list[dict],
    keywords: list[str] = ["ai", "engineer", "machine learning", "backend", "software", "python"],
) -> list[dict]:
    """Filters a list of jobs by matching keywords against the role title."""
    if not keywords:
        return jobs

    lower_keywords = [kw.lower() for kw in keywords]
    relevant = []

    for job in jobs:
        title_lower = job.get("title", "").lower()
        if any(kw in title_lower for kw in lower_keywords):
            relevant.append(job)

    return relevant


NON_TECH_NOISE = (
    "account executive",
    "recruiter",
    "talent",
    "counsel",
    "legal",
    "people ops",
    "finance",
    "payroll",
    "marketing",
    "executive assistant",
    "office operations",
)

ROLE_TIERS = (
    (
        30,
        (
            "forward deployed",
            "solutions engineer",
            "field engineer",
            "implementation",
            "integration",
            "applied ai",
            "ai agent",
            "demo engineer",
        ),
        "TIER-1-NICHE",
    ),
    (
        20,
        (
            "ai engineer",
            "ai systems",
            "backend",
            "python",
            "product engineer",
            "developer advocate",
            "solutions architect",
        ),
        "TIER-2-CORE",
    ),
    (
        10,
        ("software engineer", "ml engineer", "machine learning", "full stack", "engineer", "developer"),
        "TIER-3-GENERAL",
    ),
)

RESUME_SIGNALS = (
    "python",
    "sql",
    "rest",
    "api",
    "node",
    "agent",
    "llm",
    "hitl",
    "human-in-the-loop",
    "enterprise",
    "workflow",
    "fintech",
    "healthcare",
)

INDIA_PATTERN = re.compile(
    r"\b(india|bangalore|bengaluru|hyderabad|pune|mumbai|delhi|gurgaon|gurugram|noida|chennai)\b",
    re.IGNORECASE,
)
REMOTE_PATTERN = re.compile(r"\b(remote|distributed|apac|singapore|dubai)\b", re.IGNORECASE)
EARLY_TITLE_KEYWORDS = ("junior", "associate", "early career", "new grad", "entry")
SENIOR_TITLE_KEYWORDS = ("staff", "principal", "director", "vp", "head of", "senior", "manager")
YOE_PATTERN = re.compile(
    r"\b(\d{1,2})\s*(?:\+|[-–—]\s*\d{1,2}|\s+to\s+\d{1,2})?\s*(?:years?|yrs?)\b(?:\s+of\b)?(?:\s+[a-z/+-]+){0,3}\s+(?:experience|exp|in|building|working|leading|shipping|designing|developing)\b",
    re.IGNORECASE,
)
EXP_PREFIX_PATTERN = re.compile(
    r"\b(?:exp|experience)\s*[:\-]\s*(\d{1,2})\s*(?:\+|[-–—]\s*\d{1,2}|\s+to\s+\d{1,2})?\s*(?:years?|yrs?)\b",
    re.IGNORECASE,
)
LPA_PATTERN = re.compile(r"(\d+(?:\.\d+)?)\s*(?:[-–to]+\s*(\d+(?:\.\d+)?))?\s*lpa\b", re.IGNORECASE)


# Called by: score_job_relevance (this file)
def _score_role_tier(title_l: str) -> tuple[int, str | None]:
    for points, keywords, tag in ROLE_TIERS:
        if any(kw in title_l for kw in keywords):
            return points, tag
    return 0, None


# Called by: score_job_relevance (this file)
def _score_location(location: str, title: str, body: str) -> tuple[int, str]:
    if INDIA_PATTERN.search(f"{location} {title} {body}"):
        return 25, "INDIA"
    if REMOTE_PATTERN.search(f"{location} {title}"):
        return 10, "REMOTE/APAC"
    return -15, "GLOBAL/ONSITE"


# Called by: score_job_relevance (this file)
def _score_seniority_and_comp(title_l: str, body: str) -> tuple[int, list[str], int | None]:
    score = 0
    tags: list[str] = []

    if any(kw in title_l for kw in EARLY_TITLE_KEYWORDS):
        score += 20
        tags.append("EARLY-CAREER")
    elif any(kw in title_l for kw in SENIOR_TITLE_KEYWORDS):
        score -= 25
        tags.append("SENIOR")

    # Use max plausible lower-bound YoE so "12+ years exp + 2+ years Python" isn't misread as 0-3 YoE
    raw_yoe_matches = YOE_PATTERN.findall(body) + EXP_PREFIX_PATTERN.findall(body)
    yoe_values = [int(y) for y in raw_yoe_matches if 1 <= int(y) <= 20]
    required_min_yoe = max(yoe_values) if yoe_values else None
    if required_min_yoe is not None:
        if required_min_yoe <= 3:
            score += 20
            tags.append("0-3 YOE")
        elif required_min_yoe == 4:
            score -= 10
            tags.append("4 YOE")
        else:
            score -= 30
            tags.append("5+ YOE")

    for low_str, high_str in LPA_PATTERN.findall(body):
        low = float(low_str)
        high = float(high_str) if high_str else low
        if high >= 14.0 and low <= 25.0:
            score += 15
            tags.append("14-25 LPA")
            break

    return score, tags, required_min_yoe


# Called by: rank_niche_jobs (this file) | tests: test_boards.py
def score_job_relevance(job: dict) -> dict:
    """Scores a normalized job posting across role niche, resume overlap, location, and seniority."""
    title = job.get("title") or ""
    title_l = title.lower()
    location = job.get("location") or ""
    body = job.get("raw_content") or ""
    body_l = body.lower()

    score = 0
    tags: list[str] = []

    role_pts, role_tag = _score_role_tier(title_l)
    score += role_pts
    if role_tag:
        tags.append(role_tag)

    signal_hits = sum(1 for sig in RESUME_SIGNALS if sig in body_l)
    if signal_hits:
        score += min(signal_hits * 3, 24)
        tags.append(f"SIGNALS:{signal_hits}")

    loc_pts, loc_tag = _score_location(location, title, body)
    score += loc_pts
    tags.append(loc_tag)

    sen_pts, sen_tags, required_min_yoe = _score_seniority_and_comp(title_l, body)
    score += sen_pts
    tags.extend(sen_tags)

    return {
        **job,
        "discovery_score": score,
        "discovery_tags": tags,
        "required_min_yoe": required_min_yoe,
    }


# Called by: ingest_live_board_and_rank, sweep_watchlist (this file) | tests: test_boards.py
def rank_niche_jobs(
    jobs: list[dict],
    india_only: bool = False,
    max_yoe: int | None = None,
) -> list[dict]:
    """Filters out non-technical noise and ranks technical jobs by candidate fit descending."""
    ranked: list[dict] = []
    for job in jobs:
        title_l = (job.get("title") or "").lower()
        if any(noise in title_l for noise in NON_TECH_NOISE):
            continue

        scored = score_job_relevance(job)
        if not any(tag.startswith("TIER-") for tag in scored["discovery_tags"]):
            continue
        if india_only and "INDIA" not in scored["discovery_tags"]:
            continue
        if max_yoe is not None:
            if "SENIOR" in scored["discovery_tags"]:
                continue
            req_yoe = scored.get("required_min_yoe")
            if req_yoe is not None and req_yoe > max_yoe:
                continue

        ranked.append(scored)

    ranked.sort(key=lambda j: j["discovery_score"], reverse=True)
    return ranked


DEFAULT_WATCHLIST = (
    "sarvam",
    "composio",
    "anthropic",
    "databricks",
    "druva",
    "rubrik",
    "zscaler",
    "cloudflare",
    "observeai",
    "assemblyai",
    "linear",
    "cohere",
)

# Verified live mid-size & startup boards (Greenhouse / Lever / Ashby) for early-career India/Remote focus
MIDSIZED_WATCHLIST = (
    "sarvam",
    "composio",
    "truefoundry",
    "signoz",
    "headout",
    "cred",
    "observeai",
    "assemblyai",
    "druva",
    "linear",
    "atlan",
    "devrev",
    "nurix",
    "meesho",
    "groww",
    "slice",
    "fi",
)

WATCHLIST_PRESETS = {
    "default": DEFAULT_WATCHLIST,
    "midsized": MIDSIZED_WATCHLIST,
}


# Called by: ingest_live_board_and_rank, sweep_watchlist (this file)
async def _evaluate_and_dispatch_jobs(
    target_jobs: list[dict],
    resume_path: str = "resume.md",
    auto_generate_approved: bool = False,
    output_dir: str = "applications",
) -> list[BatchJobResult]:
    """Loads cached resume, deduplicates and extracts target jobs, ranks fit, and dispatches packets."""
    # Ingest Candidate Profile (from 0ms SQLite Cache)
    resume_text = load_resume_text(resume_path)
    resume_hash = compute_resume_hash(resume_text)
    cached_profile = get_candidate_profile(resume_hash)

    if cached_profile:
        candidate = Resume(
            name=cached_profile["name"],
            experience_years=cached_profile["experience_years"],
            field=cached_profile["field"],
            skills=cached_profile["skills"],
        )
        print(f"[2/4] Loaded candidate profile from cache (0ms): '{candidate.name}'")
    else:
        print("[2/4] Extracting candidate profile via Gemini...")
        candidate = await async_extract_resume(resume_text)
        save_candidate_profile(
            resume_hash, candidate.name, candidate.experience_years, candidate.field, candidate.skills
        )

    # Process Each Job (Deduplicated against SQLite)
    print(f"\n[3/4] Processing and scoring {len(target_jobs)} jobs against resume...")
    results: list[BatchJobResult] = []

    for i, j in enumerate(target_jobs, 1):
        title = j["title"]
        company = j["company"]
        existing = get_existing_job(title, company)

        if existing:
            job = JobPosting(title=existing["title"], company=existing["company"], skills=existing["skills"])
            print(f"  [{i}/{len(target_jobs)}] Loaded '{title}' from SQLite cache (0ms).")
        else:
            print(f"  [{i}/{len(target_jobs)}] Extracting requirements for '{title}' via Gemini...")
            job = await async_extract_job(j["raw_content"])
            if not job.title or job.title.lower() == "not specified":
                job.title = title
            if not job.company or job.company.lower() == "not specified":
                job.company = company
            save_job(job.title, job.company, job.skills)

        match = match_job_and_resume(job, candidate)
        decision = classify_batch_decision(match.match_score)

        results.append(
            BatchJobResult(
                source_file=j.get("url", f"ats:{j.get('id', '')}"),
                job=job,
                match=match,
                decision=decision,
            )
        )

    # Rank by Match Score Descending & Render
    results.sort(key=lambda r: r.match.match_score, reverse=True)
    render_leaderboard(results)

    # Application Dispatch Gate
    if auto_generate_approved:
        approved = [r for r in results if r.decision == "APPROVED"]
        if approved:
            await generate_batch_applications(approved, resume_text, candidate, output_dir)
        return results

    print("\nBatch Actions:")
    print("  [1] Auto-generate applications for all APPROVED jobs (Score >= 70%)")
    print("  [2] Select specific job rank numbers (e.g. '1, 2')")
    print("  [3] Exit without generating")

    choice = input("\nEnter choice (1/2/3, default: 1): ").strip()

    if choice == "2":
        selection = input("Enter job rank numbers separated by commas (e.g. 1, 3): ").strip()
        selected = []
        for s in selection.split(","):
            s_clean = s.strip()
            if s_clean.isdigit():
                idx = int(s_clean) - 1
                if 0 <= idx < len(results):
                    selected.append(results[idx])
        if selected:
            await generate_batch_applications(selected, resume_text, candidate, output_dir)
    elif choice in ("", "1"):
        approved = [r for r in results if r.decision == "APPROVED"]
        if approved:
            await generate_batch_applications(approved, resume_text, candidate, output_dir)
        else:
            print("\nNo approved jobs (>= 70%) found to generate.")
    else:
        print("\nExiting without generating application packets.")

    return results


# Called by: __main__ (this file) | tests: test_boards.py
async def ingest_live_board_and_rank(
    company_slug: str,
    platform: str = "auto",
    limit: int = 5,
    resume_path: str = "resume.md",
    auto_generate_approved: bool = False,
    output_dir: str = "applications",
    india_only: bool = False,
) -> list[BatchJobResult]:
    """Fetches real jobs from Greenhouse/Lever/Ashby, ranks niche fit, scores, and dispatches packets."""
    init_db()
    print("=" * 80)
    print(f"      LIVE BOARD INGESTION: '{company_slug.upper()}' (PLATFORM: {platform.upper()})      ")
    print("=" * 80)

    # 1. Fetch & Rank Live Postings via Unified Router
    print(f"\n[1/4] Querying {platform.capitalize()} ATS for '{company_slug}' open positions...")
    all_jobs, detected_platform = await fetch_live_jobs(company_slug, platform=platform)
    print(f"      Connected via: {detected_platform.upper()} (Found {len(all_jobs)} total open positions).")

    relevant_jobs = rank_niche_jobs(all_jobs, india_only=india_only)
    print(f"      Ranked {len(relevant_jobs)} relevant engineering/technical roles by niche & resume fit.")

    if not relevant_jobs:
        print("\nNo matching technical jobs found for this company.")
        return []

    target_jobs = relevant_jobs[:limit]
    print(f"      Evaluating top {len(target_jobs)} roles (limit={limit})...\n")

    return await _evaluate_and_dispatch_jobs(
        target_jobs,
        resume_path=resume_path,
        auto_generate_approved=auto_generate_approved,
        output_dir=output_dir,
    )


# Called by: __main__ (this file) | tests: test_boards.py
async def sweep_watchlist(
    companies: list[str] | tuple[str, ...] = DEFAULT_WATCHLIST,
    india_only: bool = False,
    limit: int = 5,
    max_concurrency: int = 5,
    resume_path: str = "resume.md",
    auto_generate_approved: bool = False,
    output_dir: str = "applications",
    discover_only: bool = False,
    max_yoe: int | None = None,
    return_ranked: bool = False,
) -> list:
    """Concurrently sweeps multiple company ATS boards, ranks niche fit (0 tokens), and evaluates top matches."""
    init_db()
    clean_companies = [c.strip().lower() for c in companies if c.strip()]
    print("=" * 85)
    print(
        f"      CONCURRENT WATCHLIST SWEEP ({len(clean_companies)} COMPANIES | INDIA_ONLY={india_only} | MAX_YOE={max_yoe})      "
    )
    print("=" * 85)

    sem = asyncio.Semaphore(max_concurrency)

    async def _fetch_one(slug: str) -> list[dict]:
        async with sem:
            try:
                jobs, plat = await fetch_live_jobs(slug, platform="auto")
                print(f"  [OK]   {slug:<14} ({plat:<10}) -> {len(jobs)} jobs")
                return [{**j, "ats_platform": plat} for j in jobs]
            except Exception as e:
                print(f"  [SKIP] {slug:<14} -> {e}")
                return []

    print("\n[1/4] Fetching ATS boards concurrently...")
    per_company_jobs = await asyncio.gather(*(_fetch_one(slug) for slug in clean_companies))
    all_jobs = [job for company_jobs in per_company_jobs for job in company_jobs]

    ranked = rank_niche_jobs(all_jobs, india_only=india_only, max_yoe=max_yoe)
    print(f"\n      Total fetched: {len(all_jobs)} | Technical ranked: {len(ranked)}")

    if not ranked:
        print("\nNo matching technical jobs found across watchlist.")
        return []

    preview_count = min(15, len(ranked))
    print(f"\n--- TOP {preview_count} DISCOVERY MATCHES (0 GEMINI TOKENS) ---")
    for rank, j in enumerate(ranked[:preview_count], 1):
        tags = ", ".join(j["discovery_tags"])
        plat = j.get("ats_platform", "ats")
        print(f"  {rank:2d}. [{j['discovery_score']:3d} pts] {j['company']} ({plat}) - {j['title']}")
        print(f"      Loc: {j['location']} | Tags: [{tags}]")
        print(f"      URL: {j['url']}")

    if discover_only:
        print("\n[DISCOVER-ONLY] Skipping Gemini extraction (0 tokens consumed).")
        return ranked if return_ranked else []

    target_jobs = ranked[:limit]
    print(f"\n      Sending top {len(target_jobs)} roles (limit={limit}) to Gemini evaluation...\n")

    return await _evaluate_and_dispatch_jobs(
        target_jobs,
        resume_path=resume_path,
        auto_generate_approved=auto_generate_approved,
        output_dir=output_dir,
    )


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="Multi-Platform Live Job Board Ingestion Agent (Greenhouse, Lever & Ashby)"
    )
    parser.add_argument(
        "--company", "-c", default=None, help="Single company slug (e.g. cloudflare, sarvam, palantir)"
    )
    parser.add_argument(
        "--watchlist",
        "-w",
        default=None,
        help="Comma-separated company slugs, 'default', or 'midsized'",
    )
    parser.add_argument(
        "--platform",
        "-p",
        default="auto",
        choices=["auto", "greenhouse", "lever", "ashby"],
        help="ATS platform for single-company mode (default: auto)",
    )
    parser.add_argument("--limit", "-l", type=int, default=3, help="Max number of jobs to evaluate (default: 3)")
    parser.add_argument("--india-only", action="store_true", help="Filter strictly to India-tagged roles")
    parser.add_argument(
        "--max-yoe",
        type=int,
        default=None,
        help="Exclude SENIOR titles and roles requiring more than N years of experience in body text",
    )
    parser.add_argument(
        "--discover-only",
        action="store_true",
        help="Watchlist mode: rank & print top matches with 0 Gemini tokens (skip extraction)",
    )
    parser.add_argument("--auto-generate", action="store_true", help="Auto-generate packets for approved jobs")
    args = parser.parse_args()

    if not args.company and not args.watchlist:
        parser.error("Provide either --company (-c) or --watchlist (-w).")

    if args.watchlist:
        preset_key = args.watchlist.strip().lower()
        target_list = (
            list(WATCHLIST_PRESETS[preset_key])
            if preset_key in WATCHLIST_PRESETS
            else [s.strip() for s in args.watchlist.split(",") if s.strip()]
        )
        asyncio.run(
            sweep_watchlist(
                companies=target_list,
                india_only=args.india_only,
                limit=args.limit,
                auto_generate_approved=args.auto_generate,
                discover_only=args.discover_only,
                max_yoe=args.max_yoe,
            )
        )
    else:
        asyncio.run(
            ingest_live_board_and_rank(
                company_slug=args.company,
                platform=args.platform,
                limit=args.limit,
                auto_generate_approved=args.auto_generate,
                india_only=args.india_only,
            )
        )

