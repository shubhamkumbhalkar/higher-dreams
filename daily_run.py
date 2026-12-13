#!/usr/bin/env python3
"""Hiring Finder — matches HN "Who is Hiring?" posts to your resume, drafts outreach,
posts a ✅-to-send card per match to #higher-dreams, and emails the contact on your ✅.

Usage:
  python3 daily_run.py                 # fetch, score, queue drafts, post ✅ cards
  python3 daily_run.py --dry-run       # preview, no posting/saving
  python3 daily_run.py --no-score      # keyword-only (fast)
  python3 daily_run.py --review        # list queued emails
  python3 daily_run.py --send <id|all> # send queued email(s)
  python3 daily_run.py --test-email    # send yourself a test
  python3 daily_run.py --check-slack   # diagnose bot token/channel
  python3 daily_run.py --install-cron  # daily 8:45 AM CT
"""
import argparse
import json
import logging
import os
import re
import time
from pathlib import Path

import requests
import yaml

import fetchers
import scorer
import emailer
import slack_approve
import replies
import drafting_standard as ds

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")
logger = logging.getLogger(__name__)
SCRIPT_DIR = Path(__file__).parent
DATA_DIR = SCRIPT_DIR / "data"
SEEN_FILE = DATA_DIR / "seen_ids.json"
RETRY_FILE = DATA_DIR / "draft_retries.json"
# A match whose draft the standard refused is retried on later runs (the posting usually grows
# through the month), then marked reviewed so the backlog cannot grow without bound.
MAX_DRAFT_RETRIES = 3
BLOCKED_STATUSES = (ds.NEEDS_EDIT, ds.NEEDS_RESEARCH)


def load_seen() -> set:
    return set(json.loads(SEEN_FILE.read_text())) if SEEN_FILE.exists() else set()


def save_seen(seen: set):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SEEN_FILE.write_text(json.dumps(sorted(seen), indent=2))


def load_retries() -> dict:
    """{match id: how many runs its draft has been blocked}. Absent once the match is seen."""
    if not RETRY_FILE.exists():
        return {}
    try:
        data = json.loads(RETRY_FILE.read_text())
    except Exception:
        return {}
    return ({k: int(v) for k, v in data.items() if isinstance(v, int) and not isinstance(v, bool)}
            if isinstance(data, dict) else {})


def save_retries(retries: dict):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    RETRY_FILE.write_text(json.dumps(retries, indent=2, sort_keys=True))


def extract_resume(path: str) -> str:
    try:
        import pdfplumber
        p = Path(path).expanduser()
        if not p.exists():
            return ""
        with pdfplumber.open(p) as pdf:
            return "\n".join((pg.extract_text() or "") for pg in pdf.pages)
    except Exception as e:
        logger.warning("resume extract failed: %s", e)
        return ""


def prescreen(opp, keywords):
    hay = (opp.get("title", "") + " " + opp.get("text", "")).lower()
    return sum(1 for k in keywords if k.lower() in hay)


_US_HINT = re.compile(r"usa|united states|u\.s|, ca|, ny|, wa|, tx|, ma|seattle|san francisco|"
                      r"new york|austin|boston|denver|chicago|remote us", re.I)


def _prefilter(o) -> bool:
    """Drop obvious non-fits before spending LLM calls: intern-only, and non-US onsite."""
    t = (o.get("title", "") + " " + o.get("text", "")).lower()
    if "intern" in t and not re.search(r"senior|staff|principal|sr\.|lead", t):
        return False
    if re.search(r"on-?site", t) and "remote" not in t and not _US_HINT.search(t):
        return False
    return True


def send_slack(webhook_file, message):
    wf = Path(webhook_file).expanduser()
    if not wf.exists():
        return False
    try:
        return requests.post(wf.read_text().strip(), json={"text": message, "mrkdwn": True}, timeout=10).status_code == 200
    except Exception:
        return False


def draft_ready(o) -> bool:
    """Only drafts that passed the drafting standard may be queued for ✅ approval."""
    return o.get("_draft_status") == ds.READY


def draft_blocked(o) -> bool:
    """A high-fit match the standard refused: surfaced on a card, never queued.

    This reads the status, not the draft text. NEEDS_RESEARCH blanks the draft by design, so a
    truthiness check on the draft hid exactly the drafts that most need a human to see them.
    """
    return o.get("_draft_status") in BLOCKED_STATUSES


def update_seen_and_retries(seen: set, candidates, blocked_ids: set, retries: dict) -> dict:
    """Add to `seen` what this run finished with, and return the new retry counts.

    A blocked match is not silently marked seen: it stays unseen so the next run re-scores it
    against a posting that has usually grown, up to MAX_DRAFT_RETRIES runs. On the last attempt
    it becomes terminal (reviewed) and is marked seen, so the candidate set stays bounded.
    Everything else (queued, skipped as a duplicate domain, or below the draft bar) is seen now.
    """
    for o in candidates:
        oid = o.get("id", "")
        if not oid:
            continue
        if oid not in blocked_ids:
            seen.add(oid)
            retries.pop(oid, None)
            continue
        tries = retries.get(oid, 0) + 1
        if tries >= MAX_DRAFT_RETRIES:
            logger.info("draft blocked on %d runs, marking reviewed (terminal): %s", tries, oid)
            seen.add(oid)
            retries.pop(oid, None)
        else:
            logger.info("draft blocked (attempt %d of %d), will retry next run: %s",
                        tries, MAX_DRAFT_RETRIES, oid)
            retries[oid] = tries
    return retries


def format_one(o):
    lines = [f"💼 *{o['_score']}* — {o['title']}", f"✉️ {o.get('email', '')}"]
    reasoning = o.get("_reasoning")
    if isinstance(reasoning, str) and reasoning:
        lines.append(f"✅ {reasoning}")
    if o.get("url"):
        lines.append(f"🔗 {o['url']}")
    if draft_blocked(o):
        issues = [i for i in (o.get("_draft_issues") or []) if isinstance(i, str)]
        lines.append(f"🔎 *{o['_draft_status']}* (not queued, {len(issues)} issue(s)): "
                     + "; ".join(issues[:3]))
    draft = o.get("_draft")
    if isinstance(draft, str) and draft:
        lines.append("✍️ *Draft:*\n> " + draft.replace("\n", "\n> "))
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-score", action="store_true")
    ap.add_argument("--install-cron", action="store_true")
    ap.add_argument("--review", action="store_true")
    ap.add_argument("--send", metavar="ID")
    ap.add_argument("--test-email", action="store_true")
    ap.add_argument("--check-slack", action="store_true")
    ap.add_argument("--check-replies", action="store_true", help="Detect replies + queue follow-ups")
    ap.add_argument("--slack-post", action="store_true")
    args = ap.parse_args()

    if args.install_cron:
        wrapper = SCRIPT_DIR / "run_daily.sh"
        os.system(f'(crontab -l 2>/dev/null | grep -v "hiring-finder/run_daily.sh"; '
                  f'echo "CRON_TZ=America/Chicago"; echo "45 8 * * * {wrapper}") | crontab -')
        print("✅ Cron installed: daily 8:45 AM America/Chicago."); return

    os.chdir(SCRIPT_DIR)
    profile = yaml.safe_load(open("profile.yaml"))
    ecfg = profile.get("email", {})
    scfg = profile.get("slack_bot", {})

    if args.test_email:
        print(emailer.test_send(ecfg, profile.get("resume_path", ""))); return
    if args.check_slack:
        print(slack_approve.check_slack(scfg)); return
    if args.slack_post:
        print(f"Posted {slack_approve.post_pending(scfg, ecfg)} pending card(s)."); return
    if args.review:
        pend = emailer.list_pending()
        if not pend:
            print("No queued emails."); return
        for oid, it in pend.items():
            print(f"\n=== id: {oid}\nTo: {it['to']}\nSubject: {it['subject']}\n\n{it['body']}\n" + "-" * 60)
        return
    if args.send:
        print(emailer.send(["all"] if args.send == "all" else [args.send], ecfg, profile.get("resume_path", ""))); return
    if args.check_replies:
        new = replies.check_replies(ecfg, scfg, profile)
        fu = replies.draft_followups(ecfg, profile.get("followup_days", 4))
        if scfg.get("enabled"):
            slack_approve.post_pending(scfg, ecfg)
        print(f"Replies detected: {len(new)}; follow-ups queued: {fu}."); return

    # Close the loop on every run: detect replies (auto-draft threaded response), queue follow-ups.
    if not args.dry_run:
        try:
            replies.check_replies(ecfg, scfg, profile)
            replies.draft_followups(ecfg, profile.get("followup_days", 4))
            if scfg.get("enabled"):
                slack_approve.post_pending(scfg, ecfg)
        except Exception as e:
            logger.warning("reply/followup step failed: %s", e)

    keywords = profile.get("expertise_keywords", [])
    threshold = profile.get("match_threshold", 70)
    max_to_score = profile.get("max_to_score", 15)
    seen = load_seen()

    t0 = time.time()
    items = fetchers.fetch_all(profile)
    logger.info("Fetched %d hiring posts (with email) in %.1fs", len(items), time.time() - t0)

    new_items = [o for o in items if o["id"] not in seen]
    ranked = sorted([o for o in new_items if _prefilter(o)], key=lambda o: -prescreen(o, keywords))
    candidates = [o for o in ranked if prescreen(o, keywords) >= 1][:max_to_score]
    logger.info("%d new, %d relevant candidates to score", len(new_items), len(candidates))

    if not candidates:
        print("No new matching hiring posts today."); return

    resume = extract_resume(profile.get("resume_path", ""))
    profile_summary = profile.get("profile_summary", "")

    scored = []
    for o in candidates:
        if args.no_score:
            o["_score"] = min(100, 50 + 10 * prescreen(o, keywords))
            o["_reasoning"] = "Keyword match (scoring skipped)."
            o["_draft"] = ""
        else:
            logger.info("Scoring: %s", o["title"][:55])
            ctx = fetchers.fetch_company_context(o.get("company_url", "")) if o.get("company_url") else ""
            res = scorer.score_opportunity(profile_summary, resume, o, ctx, profile.get("evidence_facts"))
            o["_score"] = res.get("score", 0)
            o["_reasoning"] = res.get("match_reasoning", "")
            o["_draft"] = res.get("draft_message", "")
            o["_draft_status"] = res.get("draft_status", "")
            o["_draft_issues"] = res.get("draft_issues", [])
        scored.append(o)

    matches = sorted([o for o in scored if o["_score"] >= threshold], key=lambda o: -o["_score"])
    logger.info("%d posts >= threshold %d", len(matches), threshold)

    if not matches:
        print(f"Scanned {len(candidates)}, none cleared the {threshold} bar today."); return

    queued = 0
    blocked = []
    used_domains = set()
    for _e in emailer._load(emailer.EMAILED, {}):
        used_domains.add(_e.split("@")[-1].lower())
    for _it in emailer._load(emailer.OUTBOX, {}).values():
        _t = _it.get("to", "")
        if "@" in _t:
            used_domains.add(_t.split("@")[-1].lower())
    for o in matches:
        if not o.get("email"):
            continue
        if draft_blocked(o):
            logger.info("blocked (draft %s: %s): %s", o["_draft_status"],
                        "; ".join(o.get("_draft_issues", [])[:3]), o["title"][:45])
            blocked.append(o)
            continue
        if not draft_ready(o):
            logger.info("skip (draft unreviewed): %s", o["title"][:45]); continue
        dom = o["email"].split("@")[-1].lower()
        if dom in used_domains:
            logger.info("skip (company already contacted): %s", dom); continue
        subject, body = emailer.build_email(o, ecfg)
        if re.search(r"<[^>]+>|\[[^\]]+\]|\{[^}]+\}", subject + " " + body):
            logger.warning("skip (placeholder in draft): %s", o["title"][:45]); continue
        emailer.enqueue(o, subject, body, o["email"])
        used_domains.add(dom)
        queued += 1

    if args.dry_run:
        print(f"{len(matches)} matches, {queued} drafts queued, {len(blocked)} blocked\n\n"
              + "\n\n".join(format_one(o) for o in matches))
        return

    if scfg.get("enabled") and (queued or blocked):
        if queued:
            posted = slack_approve.post_pending(scfg, ecfg)
            logger.info("Posted %d job outreach card(s) to #higher-dreams", posted)
        if blocked:
            # Blocked drafts get their own non-actionable cards in the same channel, so a run
            # that queues one READY draft and blocks four does not hide the four.
            posted_blocked = slack_approve.post_blocked(scfg, blocked)
            logger.info("Posted %d blocked-draft card(s) to #higher-dreams", posted_blocked)
    else:
        from datetime import datetime
        digest = f"💼 *{len(matches)} hiring matches — {datetime.now().strftime('%b %d')}*\n\n" + \
                 "\n\n".join(format_one(o) for o in matches)
        send_slack(profile.get("slack_webhook_file", ""), digest)

    # Job-board leads (no email): post as apply-yourself cards — no ✅-to-send path.
    leads = [o for o in matches if not o.get("email") and o.get("apply_url")]
    if leads and scfg.get("enabled"):
        try:
            posted_leads = slack_approve.post_leads(scfg, leads)
            logger.info("Posted %d apply-yourself lead(s) to #higher-dreams", posted_leads)
        except Exception as e:
            logger.warning("lead post failed: %s", e)

    save_retries(update_seen_and_retries(seen, candidates, {o["id"] for o in blocked}, load_retries()))
    save_seen(seen)


if __name__ == "__main__":
    main()
