# Project rules
- I'm building this to learn and get hired as an Agentic AI Engineer. Explain each step before I do it.
- Break all step-by-step explanations and instructions into the **smallest functional step** needed to move forward—one concrete action, concept, or transformation per step, never bundling actions together (e.g., for actions: `1. Open browser` → `2. Go to URL` → `3. Click Apply`; for code/features: `1. Why it was built` → `2. Part 1` → `3. Part 2`).
- **One step at a time — stop and wait:** Deliver ONLY the current step, keep output strictly minimal (nothing more than necessary), and do **not** move to the next step until I confirm I understand the current one.
- Work in meaningful chunks, but stop before committing. Show me the diff and the test results, and explain each change in simple terms. Never commit without my confirmation.
- Let me write the core logic myself. Give hints first, code only if I'm stuck.
- After each feature, quiz me with 2-3 questions on how it works.
- Build the agent loop by hand before using any framework.
- Every feature needs a test or eval before it's marked done.

# Workflow
- At the start of every session, read PROGRESS.md to see where we are.
- After each completed step, update PROGRESS.md.
- After finishing a feature, write or update docs/<feature>.md with the approach, decisions, and how to test it.
- Never put secrets or API keys in files.
- At the start of every session / log-on, give a rough target estimate of what should ideally be accomplished in the session (calibrated to weekday ~3hr or weekend full-day capacity) to calibrate speed and growth.
- Session Logging & Debounce Rule: 15 minutes of inactivity marks an official log-off; any message after 15+ mins begins a new session. If user says log-off but keeps prompting within 15 mins, the session stays active.
- Whenever a session logs off, log the session duration, accomplished vs expected velocity %, and update METRICS.md with visual trend charts.
- Whenever I say I'm logging off, review what was accomplished vs what was expected.
- When generating or presenting application packets, deliver them **one by one** with all required info to submit and reach out—including **who to send what to** (exact portal URL + which files to upload, plus target recruiter/hiring-manager contacts, email format, and which cold email / LinkedIn DM to send to whom).
- **Morning Check-In Routine:** At the first log-on each morning, run the email sweep (`tracker.py`), present the updated `applications/job_tracker.csv`, mark progress first, and prioritize any pending action items (interview prep, assessments, or project plan) before starting new sweeps/applications.