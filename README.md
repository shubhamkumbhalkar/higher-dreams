# Hiring Finder

Matches **hiring posts** to your resume, drafts a tailored cold-outreach email, posts a
✅-to-send card per match to a dedicated Slack channel (`#higher-dreams`), and emails the
hiring contact when you react ✅. Same approve-then-send safety as opportunity-finder.

## Source
- **Hacker News "Ask HN: Who is hiring?"** monthly thread (free Algolia API, no auth). Each
  top-level comment is a hiring post; we keep the ones that include a **contact email** so
  outreach is possible. The thread grows through the month, so a daily run catches new posts.
- LinkedIn / X "who's hiring" are intentionally NOT used: they require authenticated scraping
  that violates ToS. HN is the legit, email-rich equivalent.

## Flow
1. Fetch the current HN Who-is-Hiring thread and keep posts with a contact email.
2. Keyword prescreen, then LLM match-scoring (local kiro-cli) against your profile.
3. For matches >= `match_threshold`, draft a short cold outreach email (Subject + body).
4. Post a ✅-to-send card per match to `#higher-dreams` (role, target email, subject, link).
5. React ✅ -> the email sends via Gmail SMTP (resume attached, em dashes stripped).

## Usage
```bash
python3 daily_run.py            # fetch, score, queue drafts, post ✅ cards
python3 daily_run.py --dry-run  # preview
python3 daily_run.py --review   # list queued emails
python3 daily_run.py --send all # send queued email(s) from the CLI
python3 daily_run.py --test-email
python3 daily_run.py --check-slack
python3 daily_run.py --install-cron
```

## Scheduling (required)
This tool does NOT post until a cron entry is added:
```
CRON_TZ=America/Chicago
45 8 * * * /local/home/shoobham/hiring-finder/run_daily.sh
```
`CRON_TZ` is positional (applies to entries below it until the next `CRON_TZ`). `run_daily.sh`
also revives the ✅ reaction poller if it is not running.

## Safety
- Approve-then-send: the daily run only QUEUES emails. Nothing sends until you react ✅ (or run `--send`).
- Per-recipient dedupe, a daily cap (`email.max_per_day`), and an explicit `email.enabled` flag.
- Reuses the shared Slack bot token and Gmail app password (local chmod-600 files, not in git).
- `data/` (outbox, seen, message map) is gitignored.

## Drafting standard

Drafts follow `drafting_standard.py`, a stamped copy of `~/outreach-standard/drafting_standard.py`
(see that README for the full rules and why each tool vendors a copy). `outreach_testkit.py` is
the vendored test sandbox and parity check. Do not edit either copy here. Edit the canonical
files and run `python3 ~/outreach-standard/sync.py`.

- Job emails lead with the posting's actual work, use 2 or 3 facts selected from `profile_summary`,
  the resume, and optional `evidence_facts`, allow one honest gap, and end with one ask.
- Only `READY` drafts are queued. A `NEEDS_RESEARCH` (thin posting) or `NEEDS_EDIT` (for example a
  stack list or an ungrounded name) match is never queued, and is posted to `#higher-dreams` as a
  non-actionable 🔎 card with its status, issue count, and draft, so a run that queues one good
  draft and blocks four still shows the four. The branch reads the draft *status*: `NEEDS_RESEARCH`
  blanks the draft text by design, so a truthiness check on the draft hid exactly those matches.
- A blocked match is not marked seen. It is re-scored on the next `MAX_DRAFT_RETRIES` runs (HN
  postings grow through the month), counted in gitignored `data/draft_retries.json`, then marked
  reviewed so the candidate set stays bounded. Each blocked match is carded once
  (`data/blocked_posted.json`).
- Recruiter replies use the inbox-reply shape. A reply that fails the standard is not queued.
- Unchanged: the static follow-up template, signatures, subjects, attachments, domain dedupe, caps.

Tests (LLM, SMTP, Slack, and subprocess mocked, every `data/` path redirected to a temp dir, the real `data/` checked with `stat` only):

```bash
python3 -m unittest test_drafting_standard
```
