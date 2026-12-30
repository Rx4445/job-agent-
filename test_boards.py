import unittest
from unittest.mock import AsyncMock, patch
import httpx

from boards import (
    MIDSIZED_WATCHLIST,
    WATCHLIST_PRESETS,
    clean_html_content,
    fetch_ashby_jobs,
    fetch_greenhouse_jobs,
    fetch_lever_jobs,
    fetch_live_jobs,
    filter_relevant_jobs,
    rank_niche_jobs,
    score_job_relevance,
    sweep_watchlist,
)


class TestJobBoards(unittest.IsolatedAsyncioTestCase):
    def test_clean_html_content_strips_tags(self):
        html_input = "<p>We are seeking a <strong>Senior Engineer</strong>.</p><div>Remote</div>"
        cleaned = clean_html_content(html_input)
        self.assertNotIn("<p>", cleaned)
        self.assertNotIn("<strong>", cleaned)
        self.assertIn("Senior Engineer", cleaned)
        self.assertIn("Remote", cleaned)

    def test_clean_html_content_converts_bullets(self):
        html_input = "<ul><li>Python programming</li><li>Vector search with Chroma</li></ul>"
        cleaned = clean_html_content(html_input)
        self.assertIn("- Python programming", cleaned)
        self.assertIn("- Vector search with Chroma", cleaned)

    def test_clean_html_content_unescapes_entities(self):
        html_input = "RAG &amp; Vector DBs &nbsp; &lt;Cloud&gt;"
        cleaned = clean_html_content(html_input)
        self.assertIn("RAG & Vector DBs", cleaned)
        self.assertIn("<Cloud>", cleaned)

    def test_clean_html_content_handles_empty(self):
        self.assertEqual(clean_html_content(""), "")
        self.assertEqual(clean_html_content(None), "")

    def test_filter_relevant_jobs(self):
        jobs = [
            {"title": "Senior AI Systems Engineer", "company": "Anthropic"},
            {"title": "Office Operations Manager", "company": "Anthropic"},
            {"title": "Backend Python Developer", "company": "Anthropic"},
            {"title": "Executive Assistant", "company": "Anthropic"},
        ]
        filtered = filter_relevant_jobs(jobs, keywords=["ai", "engineer", "python"])
        self.assertEqual(len(filtered), 2)
        titles = [j["title"] for j in filtered]
        self.assertIn("Senior AI Systems Engineer", titles)
        self.assertIn("Backend Python Developer", titles)

    @patch("httpx.AsyncClient.get")
    async def test_fetch_greenhouse_jobs_success(self, mock_get):
        mock_response = unittest.mock.MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "jobs": [
                {
                    "id": 101,
                    "title": "AI Systems Engineer",
                    "location": {"name": "San Francisco, CA"},
                    "content": "<p>Build production RAG pipelines.</p>",
                    "absolute_url": "https://boards.greenhouse.io/anthropic/jobs/101",
                }
            ]
        }
        mock_get.return_value = mock_response

        jobs = await fetch_greenhouse_jobs("anthropic")
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["id"], "101")
        self.assertEqual(jobs[0]["title"], "AI Systems Engineer")
        self.assertEqual(jobs[0]["company"], "Anthropic")
        self.assertEqual(jobs[0]["location"], "San Francisco, CA")
        self.assertEqual(jobs[0]["raw_content"], "Build production RAG pipelines.")

    @patch("httpx.AsyncClient.get")
    async def test_fetch_greenhouse_jobs_not_found_404(self, mock_get):
        mock_response = unittest.mock.MagicMock()
        mock_response.status_code = 404
        mock_get.return_value = mock_response

        with self.assertRaises(ValueError) as ctx:
            await fetch_greenhouse_jobs("non_existent_company_xyz123")
        self.assertIn("not found on Greenhouse", str(ctx.exception))

    @patch("httpx.AsyncClient.get", side_effect=httpx.ConnectTimeout("Connection timed out"))
    async def test_fetch_greenhouse_jobs_network_timeout(self, mock_get):
        with self.assertRaises(ConnectionError):
            await fetch_greenhouse_jobs("anthropic")

    @patch("boards.generate_batch_applications", new_callable=AsyncMock)
    @patch("boards.save_job")
    @patch("boards.async_extract_job", new_callable=AsyncMock)
    @patch("boards.get_existing_job", return_value=None)
    @patch("boards.get_candidate_profile")
    @patch("boards.load_resume_text", return_value="Resume text...")
    @patch("boards.fetch_greenhouse_jobs")
    async def test_ingest_live_board_and_rank_success(
        self, mock_fetch, mock_load_resume, mock_get_profile, mock_get_existing, mock_extract_job, mock_save_job, mock_generate_apps
    ):
        from boards import ingest_live_board_and_rank
        from extract import JobPosting

        mock_fetch.return_value = [
            {"id": "1", "title": "AI Systems Engineer", "company": "Cloudflare", "raw_content": "Python, RAG", "url": "url1"},
            {"id": "2", "title": "Executive Assistant", "company": "Cloudflare", "raw_content": "Calendar", "url": "url2"},
        ]
        mock_get_profile.return_value = {
            "name": "Aarya Pradhan",
            "experience_years": 2,
            "field": "AI Engineering",
            "skills": ["Python", "RAG"],
        }
        mock_extract_job.return_value = JobPosting(
            title="AI Systems Engineer", company="Cloudflare", skills=["Python", "RAG"]
        )

        results = await ingest_live_board_and_rank(
            company_slug="cloudflare",
            limit=5,
            auto_generate_approved=True,
        )

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].job.title, "AI Systems Engineer")
        self.assertEqual(results[0].decision, "APPROVED")
        self.assertEqual(results[0].match.match_score, 100.0)

    @patch("builtins.input", return_value="3")
    @patch("boards.async_extract_job", new_callable=AsyncMock)
    @patch("boards.get_existing_job")
    @patch("boards.get_candidate_profile")
    @patch("boards.load_resume_text", return_value="Resume text...")
    @patch("boards.fetch_greenhouse_jobs")
    async def test_ingest_live_board_deduplication_skips_llm(
        self, mock_fetch, mock_load_resume, mock_get_profile, mock_get_existing, mock_extract_job, mock_input
    ):
        from boards import ingest_live_board_and_rank

        mock_fetch.return_value = [
            {"id": "1", "title": "AI Systems Engineer", "company": "Cloudflare", "raw_content": "Python, RAG", "url": "url1"},
        ]
        mock_get_profile.return_value = {
            "name": "Aarya Pradhan",
            "experience_years": 2,
            "field": "AI Engineering",
            "skills": ["Python", "RAG"],
        }
        # Simulate SQLite cache hit for this job
        mock_get_existing.return_value = {
            "id": 1,
            "title": "AI Systems Engineer",
            "company": "Cloudflare",
            "skills": ["Python", "RAG"],
        }

        results = await ingest_live_board_and_rank(
            company_slug="cloudflare",
            limit=1,
            auto_generate_approved=False,
        )

        self.assertEqual(len(results), 1)
        # CRITICAL ASSERTION: LLM extraction was bypassed because job was in SQLite!
        mock_extract_job.assert_not_called()

    @patch("httpx.AsyncClient.get")
    async def test_fetch_lever_jobs_success(self, mock_get):
        mock_response = unittest.mock.MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = [
            {
                "id": "lever-123",
                "text": "Forward Deployed Engineer",
                "categories": {"location": "San Francisco, CA"},
                "descriptionPlain": "Build production AI applications with clients.",
                "lists": [
                    {"text": "Requirements", "content": "<li>Strong Python</li><li>Vector databases</li>"}
                ],
                "additionalPlain": "Competitive equity package.",
                "hostedUrl": "https://jobs.lever.co/palantir/lever-123",
            }
        ]
        mock_get.return_value = mock_response

        jobs = await fetch_lever_jobs("palantir")
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["id"], "lever-123")
        self.assertEqual(jobs[0]["title"], "Forward Deployed Engineer")
        self.assertEqual(jobs[0]["company"], "Palantir")
        self.assertEqual(jobs[0]["location"], "San Francisco, CA")
        self.assertIn("Build production AI applications", jobs[0]["raw_content"])
        self.assertIn("Requirements:", jobs[0]["raw_content"])
        self.assertIn("- Strong Python", jobs[0]["raw_content"])
        self.assertIn("Competitive equity package.", jobs[0]["raw_content"])
        self.assertEqual(jobs[0]["url"], "https://jobs.lever.co/palantir/lever-123")

    @patch("httpx.AsyncClient.get")
    async def test_fetch_lever_jobs_not_found_404(self, mock_get):
        mock_response = unittest.mock.MagicMock()
        mock_response.status_code = 404
        mock_get.return_value = mock_response

        with self.assertRaises(ValueError) as ctx:
            await fetch_lever_jobs("non_existent_company_xyz123")
        self.assertIn("not found on Lever", str(ctx.exception))

    @patch("httpx.AsyncClient.get", side_effect=httpx.ConnectTimeout("Connection timed out"))
    async def test_fetch_lever_jobs_network_timeout(self, mock_get):
        with self.assertRaises(ConnectionError):
            await fetch_lever_jobs("palantir")

    @patch("boards.fetch_greenhouse_jobs", new_callable=AsyncMock)
    @patch("boards.fetch_lever_jobs", new_callable=AsyncMock)
    async def test_fetch_live_jobs_explicit_platforms(self, mock_lever, mock_gh):
        mock_gh.return_value = [{"id": "gh-1", "title": "AI Eng"}]
        mock_lever.return_value = [{"id": "lev-1", "title": "Forward Deployed Eng"}]

        # Explicit greenhouse
        jobs_gh, platform_gh = await fetch_live_jobs("cloudflare", platform="greenhouse")
        self.assertEqual(platform_gh, "greenhouse")
        self.assertEqual(jobs_gh[0]["id"], "gh-1")
        mock_gh.assert_called_once_with("cloudflare", timeout=15.0)

        # Explicit lever
        jobs_lev, platform_lev = await fetch_live_jobs("palantir", platform="lever")
        self.assertEqual(platform_lev, "lever")
        self.assertEqual(jobs_lev[0]["id"], "lev-1")
        mock_lever.assert_called_once_with("palantir", timeout=15.0)

    @patch("boards.fetch_greenhouse_jobs", new_callable=AsyncMock)
    @patch("boards.fetch_lever_jobs", new_callable=AsyncMock)
    async def test_fetch_live_jobs_auto_fallback_to_lever(self, mock_lever, mock_gh):
        # Greenhouse fails with 404
        mock_gh.side_effect = ValueError("Company not found on Greenhouse")
        mock_lever.return_value = [{"id": "lev-1", "title": "Forward Deployed Eng"}]

        jobs, platform = await fetch_live_jobs("palantir", platform="auto")
        self.assertEqual(platform, "lever")
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["id"], "lev-1")
        mock_gh.assert_called_once()
        mock_lever.assert_called_once()

    @patch("boards.fetch_ashby_jobs", new_callable=AsyncMock)
    @patch("boards.fetch_greenhouse_jobs", new_callable=AsyncMock)
    @patch("boards.fetch_lever_jobs", new_callable=AsyncMock)
    async def test_fetch_live_jobs_auto_all_fail_raises_value_error(self, mock_lever, mock_gh, mock_ashby):
        mock_gh.side_effect = ValueError("Company not found on Greenhouse")
        mock_lever.side_effect = ValueError("Company not found on Lever")
        mock_ashby.side_effect = ValueError("Company not found on Ashby")

        with self.assertRaises(ValueError) as ctx:
            await fetch_live_jobs("completely_unknown_company", platform="auto")
        self.assertIn("not found on either Greenhouse, Lever, or Ashby", str(ctx.exception))

    @patch("httpx.AsyncClient.get")
    async def test_fetch_ashby_jobs_success(self, mock_get):
        mock_response = unittest.mock.MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "apiVersion": "1",
            "jobs": [
                {
                    "id": "ashby-1",
                    "title": "Applied AI Engineer",
                    "location": "Bengaluru, India",
                    "isRemote": False,
                    "isListed": True,
                    "descriptionHtml": "<p>Build LLM agents.</p><ul><li>Python</li></ul>",
                    "jobUrl": "https://jobs.ashbyhq.com/hasura/ashby-1",
                },
                {
                    "id": "ashby-hidden",
                    "title": "Secret Unlisted Role",
                    "location": "Remote",
                    "isListed": False,
                    "descriptionPlain": "Hidden",
                    "jobUrl": "https://jobs.ashbyhq.com/hasura/ashby-hidden",
                },
            ],
        }
        mock_get.return_value = mock_response

        jobs = await fetch_ashby_jobs("hasura")
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["id"], "ashby-1")
        self.assertEqual(jobs[0]["title"], "Applied AI Engineer")
        self.assertEqual(jobs[0]["company"], "Hasura")
        self.assertEqual(jobs[0]["location"], "Bengaluru, India")
        self.assertIn("Build LLM agents.", jobs[0]["raw_content"])
        self.assertIn("- Python", jobs[0]["raw_content"])
        self.assertEqual(jobs[0]["url"], "https://jobs.ashbyhq.com/hasura/ashby-1")

    @patch("httpx.AsyncClient.get")
    async def test_fetch_ashby_jobs_not_found_404(self, mock_get):
        mock_response = unittest.mock.MagicMock()
        mock_response.status_code = 404
        mock_get.return_value = mock_response

        with self.assertRaises(ValueError) as ctx:
            await fetch_ashby_jobs("non_existent_company_xyz123")
        self.assertIn("not found on Ashby", str(ctx.exception))

    @patch("httpx.AsyncClient.get", side_effect=httpx.ConnectTimeout("Connection timed out"))
    async def test_fetch_ashby_jobs_network_timeout(self, mock_get):
        with self.assertRaises(ConnectionError):
            await fetch_ashby_jobs("hasura")

    @patch("boards.fetch_ashby_jobs", new_callable=AsyncMock)
    @patch("boards.fetch_greenhouse_jobs", new_callable=AsyncMock)
    @patch("boards.fetch_lever_jobs", new_callable=AsyncMock)
    async def test_fetch_live_jobs_auto_fallback_to_ashby(self, mock_lever, mock_gh, mock_ashby):
        mock_gh.side_effect = ValueError("Company not found on Greenhouse")
        mock_lever.side_effect = ValueError("Company not found on Lever")
        mock_ashby.return_value = [{"id": "ash-1", "title": "AI Agent Engineer"}]

        jobs, platform = await fetch_live_jobs("hasura", platform="auto")
        self.assertEqual(platform, "ashby")
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["id"], "ash-1")
        mock_gh.assert_called_once()
        mock_lever.assert_called_once()
        mock_ashby.assert_called_once()

    @patch("boards.fetch_ashby_jobs", new_callable=AsyncMock)
    async def test_fetch_live_jobs_explicit_ashby(self, mock_ashby):
        mock_ashby.return_value = [{"id": "ash-2", "title": "Solutions Engineer"}]

        jobs, platform = await fetch_live_jobs("hasura", platform="ashby")
        self.assertEqual(platform, "ashby")
        self.assertEqual(jobs[0]["id"], "ash-2")
        mock_ashby.assert_called_once_with("hasura", timeout=15.0)

    def test_score_job_relevance_prioritizes_niche_india_early_career(self):
        niche_india = score_job_relevance(
            {
                "title": "Associate Forward Deployed Engineer",
                "location": "Bengaluru, India",
                "raw_content": "Build Python, SQL, and LLM agent workflows for enterprise fintech clients. 1-3 years of experience. 15-20 LPA.",
            }
        )
        senior_us = score_job_relevance(
            {
                "title": "Senior Software Engineer",
                "location": "San Francisco, CA",
                "raw_content": "Requires 7+ years of experience building distributed systems.",
            }
        )

        self.assertGreater(niche_india["discovery_score"], senior_us["discovery_score"])
        self.assertIn("TIER-1-NICHE", niche_india["discovery_tags"])
        self.assertIn("INDIA", niche_india["discovery_tags"])
        self.assertIn("EARLY-CAREER", niche_india["discovery_tags"])
        self.assertIn("0-3 YOE", niche_india["discovery_tags"])
        self.assertIn("14-25 LPA", niche_india["discovery_tags"])
        self.assertIn("SENIOR", senior_us["discovery_tags"])
        self.assertIn("5+ YOE", senior_us["discovery_tags"])

    def test_score_job_relevance_detects_india_in_body_despite_hybrid_tag(self):
        job = score_job_relevance(
            {
                "title": "Solutions Engineer",
                "location": "Hybrid",
                "raw_content": "Based in Bangalore with Python API integrations and customer walkthroughs.",
            }
        )
        self.assertIn("INDIA", job["discovery_tags"])
        self.assertIn("TIER-1-NICHE", job["discovery_tags"])

    def test_rank_niche_jobs_drops_noise_but_keeps_stretch_roles_ranked(self):
        jobs = [
            {"title": "Account Executive", "location": "India", "raw_content": "Enterprise sales"},
            {"title": "Executive Assistant", "location": "Remote", "raw_content": "Scheduling"},
            {"title": "Engineering Manager", "location": "In-Office", "raw_content": "Bengaluru Python SQL"},
            {"title": "Senior Software Engineer", "location": "New York, NY", "raw_content": "6+ years of experience in Go"},
            {"title": "AI Solutions Engineer", "location": "Hybrid", "raw_content": "Bengaluru role with Python, SQL, and LLM agents. 1-2 years of experience."},
        ]

        ranked_all = rank_niche_jobs(jobs, india_only=False)
        self.assertEqual(len(ranked_all), 3)
        self.assertEqual(ranked_all[0]["title"], "AI Solutions Engineer")
        self.assertIn("SENIOR", ranked_all[1]["discovery_tags"])
        self.assertEqual(ranked_all[2]["title"], "Senior Software Engineer")

        ranked_india = rank_niche_jobs(jobs, india_only=True)
        self.assertEqual(len(ranked_india), 2)
        self.assertEqual(ranked_india[0]["title"], "AI Solutions Engineer")

    @patch("boards.generate_batch_applications", new_callable=AsyncMock)
    @patch("boards.save_job")
    @patch("boards.async_extract_job", new_callable=AsyncMock)
    @patch("boards.get_existing_job", return_value=None)
    @patch("boards.get_candidate_profile")
    @patch("boards.load_resume_text", return_value="Resume text...")
    @patch("boards.fetch_live_jobs", new_callable=AsyncMock)
    async def test_sweep_watchlist_concurrent_skips_errors_and_evaluates_top_india(
        self, mock_fetch_live, mock_load_resume, mock_get_profile, mock_get_existing, mock_extract_job, mock_save_job, mock_gen
    ):
        from extract import JobPosting

        async def fake_fetch(slug, platform="auto"):
            if slug == "badcorp":
                raise ValueError("Not found")
            if slug == "sarvam":
                return (
                    [
                        {
                            "id": "s1",
                            "title": "AI Solutions Engineer",
                            "company": "Sarvam",
                            "location": "Bengaluru, India",
                            "raw_content": "Python SQL LLM agent workflows 1-2 years of experience",
                            "url": "https://jobs.ashbyhq.com/sarvam/s1",
                        }
                    ],
                    "ashby",
                )
            return (
                [
                    {
                        "id": "u1",
                        "title": "Senior Backend Engineer",
                        "company": "UsCorp",
                        "location": "San Francisco, CA",
                        "raw_content": "7+ years of experience",
                        "url": "https://boards.greenhouse.io/uscorp/jobs/u1",
                    }
                ],
                "greenhouse",
            )

        mock_fetch_live.side_effect = fake_fetch
        mock_get_profile.return_value = {
            "name": "Aarya Pradhan",
            "experience_years": 1,
            "field": "AI Engineering",
            "skills": ["Python", "SQL"],
        }
        mock_extract_job.return_value = JobPosting(
            title="AI Solutions Engineer", company="Sarvam", skills=["Python", "SQL"]
        )

        results = await sweep_watchlist(
            companies=["sarvam", "badcorp", "uscorp"],
            india_only=True,
            limit=3,
            auto_generate_approved=True,
        )

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].job.company, "Sarvam")
        self.assertEqual(results[0].decision, "APPROVED")
        mock_extract_job.assert_called_once()

    @patch("boards.async_extract_job", new_callable=AsyncMock)
    @patch("boards.fetch_live_jobs", new_callable=AsyncMock)
    async def test_sweep_watchlist_discover_only_uses_zero_llm_tokens(self, mock_fetch_live, mock_extract_job):
        mock_fetch_live.return_value = (
            [
                {
                    "id": "c1",
                    "title": "Forward Deployed Engineer",
                    "company": "Composio",
                    "location": "Bengaluru, India",
                    "raw_content": "Python APIs agents",
                    "url": "https://jobs.ashbyhq.com/composio/c1",
                }
            ],
            "ashby",
        )

        results = await sweep_watchlist(companies=["composio"], discover_only=True)
        self.assertEqual(results, [])
        mock_extract_job.assert_not_called()

    def test_score_job_relevance_uses_max_body_yoe_not_min(self):
        job = score_job_relevance(
            {
                "title": "Solutions Architect",
                "location": "Bengaluru, India",
                "raw_content": "Requires 12+ years building distributed systems and 2+ years of Python experience.",
            }
        )
        self.assertEqual(job["required_min_yoe"], 12)
        self.assertIn("5+ YOE", job["discovery_tags"])
        self.assertNotIn("0-3 YOE", job["discovery_tags"])

    def test_rank_niche_jobs_max_yoe_filters_out_senior_and_high_yoe(self):
        jobs = [
            {
                "title": "Applied AI Architect",
                "location": "Bengaluru, India",
                "raw_content": "7-10 years of software engineering experience.",
            },
            {
                "title": "Staff Forward Deployed Engineer",
                "location": "Remote - India",
                "raw_content": "1-2 years Python experience.",
            },
            {
                "title": "Strategic Deployment Engineer",
                "location": "Delhi, India",
                "raw_content": "3-6 years of experience deploying AI systems.",
            },
            {
                "title": "Associate AI Engineer",
                "location": "Bengaluru, India",
                "raw_content": "1-2 years of experience in Python and APIs.",
            },
        ]
        filtered = rank_niche_jobs(jobs, india_only=True, max_yoe=2)
        self.assertEqual([j["title"] for j in filtered], ["Associate AI Engineer"])

    def test_exp_prefix_pattern_filters_cloudflare_format(self):
        jobs = [
            {
                "title": "Software Engineer",
                "location": "Hybrid",
                "raw_content": "Location: Bengaluru (Hybrid mode)\nExp: 3-15yrs\nPython backend APIs.",
            },
            {
                "title": "Associate Backend Engineer",
                "location": "Bengaluru, India",
                "raw_content": "Exp: 0-2yrs\nPython REST APIs.",
            },
        ]
        filtered = rank_niche_jobs(jobs, india_only=True, max_yoe=2)
        self.assertEqual([j["title"] for j in filtered], ["Associate Backend Engineer"])

    @patch("httpx.AsyncClient.get")
    async def test_fetch_greenhouse_unescapes_double_escaped_html(self, mock_get):
        mock_response = unittest.mock.MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "jobs": [
                {
                    "id": 202,
                    "title": "Software Engineer",
                    "location": {"name": "Hybrid"},
                    "content": "&lt;p&gt;&lt;strong&gt;Location: Bengaluru&lt;br&gt;Exp: 3-15yrs&lt;/strong&gt;&lt;/p&gt;",
                    "absolute_url": "https://boards.greenhouse.io/cloudflare/jobs/202",
                }
            ]
        }
        mock_get.return_value = mock_response

        jobs = await fetch_greenhouse_jobs("cloudflare")
        self.assertNotIn("<p>", jobs[0]["raw_content"])
        self.assertIn("Exp: 3-15yrs", jobs[0]["raw_content"])
        self.assertEqual(rank_niche_jobs(jobs, india_only=True, max_yoe=1), [])

    @patch("boards.fetch_live_jobs", new_callable=AsyncMock)
    async def test_sweep_watchlist_discover_only_return_ranked(self, mock_fetch_live):
        mock_fetch_live.return_value = (
            [
                {
                    "id": "s1",
                    "title": "Deployment Engineer",
                    "company": "Sarvam",
                    "location": "Bengaluru, India",
                    "raw_content": "Python APIs agents",
                    "url": "https://jobs.ashbyhq.com/sarvam/s1",
                }
            ],
            "ashby",
        )
        results = await sweep_watchlist(
            companies=["sarvam"], discover_only=True, return_ranked=True
        )
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["url"], "https://jobs.ashbyhq.com/sarvam/s1")
        self.assertIn("midsized", WATCHLIST_PRESETS)
        self.assertIn("sarvam", MIDSIZED_WATCHLIST)


if __name__ == "__main__":
    unittest.main()

