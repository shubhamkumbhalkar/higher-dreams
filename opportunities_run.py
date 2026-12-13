#!/usr/bin/env python3
"""Fetch Greenhouse/Ashby roles from curated companies and post apply-yourself cards to
#opportunities, each with a short humanized "why I want to join" note.

These are apply-yourself leads (no email is sent). Posting to Slack is the deliverable.

Usage:
  python3 opportunities_run.py --dry-run     # show what would post, send nothing
  python3 opportunities_run.py               # post new cards to #opportunities
  python3 opportunities_run.py --no-why      # skip the LLM why-join note (faster)
"""
import argparse
import json
import logging
from pathlib import Path

import requests
import yaml

import fetchers
import scorer

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger("opportunities")

HERE = Path(__file__).resolve().parent
PROFILE = HERE / "profile.yaml"
POSTED = HERE / "data" / "opps_posted.json"
API = "https://slack.com/api"


def _load_posted():
    try:
        return set(json.loads(POSTED.read_text()))
    except Exception:
        return set()


def _save_posted(ids):
    POSTED.parent.mkdir(parents=True, exist_ok=True)
    POSTED.write_text(json.dumps(sorted(ids)))


def _token(scfg):
    p = Path(scfg.get("token_file", "")).expanduser()
    try:
        return p.read_text().strip()
    except Exception:
        return ""


def _card(o, why):
    lines = [
        "\U0001f4bc *New role \u2014 apply directly*",
        f"*{o.get('title','(role)')}*  \u00b7  {o.get('company','')}"
        + (f"  \u00b7  {o.get('location','')}" if o.get("location") else "")
        + f"  \u00b7  _{o.get('source','')}_",
    ]
    if why:
        lines.append(f"_{why}_")
    lines.append(f"\U0001f449 Apply: {o.get('apply_url','')}")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="print cards, send nothing")
    ap.add_argument("--no-why", action="store_true", help="skip the why-join note")
    ap.add_argument("--since-days", type=int, default=0,
                    help="only roles posted/updated within N days (0 = no date filter)")
    args = ap.parse_args()

    profile = yaml.safe_load(PROFILE.read_text())
    cfg = profile.get("ats_boards", {}) or {}
    if not cfg.get("enabled"):
        logger.info("ats_boards disabled in profile.yaml"); return

    gh = fetchers.fetch_greenhouse(cfg.get("greenhouse", []), cfg.get("max_per_company", 12))
    ash = fetchers.fetch_ashby(cfg.get("ashby", []), cfg.get("max_per_company", 12))
    leads = list({o["id"]: o for o in (gh + ash)}.values())
    logger.info("fetched %d Greenhouse + %d Ashby = %d unique role leads", len(gh), len(ash), len(leads))

    if args.since_days:
        import datetime as _dt
        cutoff = (_dt.date.today() - _dt.timedelta(days=args.since_days)).isoformat()
        before = len(leads)
        # keep roles whose posted_at is on/after cutoff; keep undated ones only if they slip through
        leads = [o for o in leads if (o.get("posted_at") or "") >= cutoff]
        logger.info("recency filter: %d -> %d roles posted since %s (last %d days)",
                    before, len(leads), cutoff, args.since_days)

    posted = _load_posted()
    fresh = [o for o in leads if o["id"] not in posted]

    # Collapse near-identical titles (e.g. "Architect, Commercial" vs ", Public Sector")
    # to one per company, then interleave across companies so no single one floods a run.
    import re as _re
    seen_stem = set()
    by_company = {}
    for o in fresh:
        stem = _re.split(r"[,(|\-]", o.get("title", ""))[0].strip().lower()
        key = (o.get("company", ""), stem)
        if key in seen_stem:
            continue
        seen_stem.add(key)
        by_company.setdefault(o.get("company", ""), []).append(o)
    interleaved = []
    queues = list(by_company.values())
    while queues:
        for q in list(queues):
            if q:
                interleaved.append(q.pop(0))
            if not q:
                queues.remove(q)

    cap = cfg.get("max_post_per_run", 12)
    fresh = interleaved[:cap]
    logger.info("%d companies, %d new unique roles (posting up to %d)", len(by_company), len(interleaved), cap)
    if not fresh:
        logger.info("nothing new to post"); return

    want_why = cfg.get("why_join", True) and not args.no_why
    psummary = profile.get("profile_summary", "")

    scfg = profile.get("slack_bot", {})
    tok = _token(scfg)
    ch = cfg.get("channel_id", "")
    newly = set()
    for o in fresh:
        why = scorer.draft_why_join(psummary, o) if want_why else ""
        card = _card(o, why)
        if args.dry_run:
            print("\n" + "-" * 70 + "\n" + card)
            continue
        if not (tok and ch):
            logger.warning("no slack token/channel; cannot post"); break
        r = requests.post(f"{API}/chat.postMessage",
                          headers={"Authorization": "Bearer " + tok},
                          json={"channel": ch, "text": card, "unfurl_links": False}, timeout=15).json()
        if r.get("ok"):
            newly.add(o["id"])
            _save_posted(posted | newly)   # persist after each post (crash/timeout safe)
        else:
            logger.warning("post failed for %s: %s", o.get("title"), r.get("error"))

    if newly and not args.dry_run:
        logger.info("posted %d new card(s) to %s", len(newly), ch)


if __name__ == "__main__":
    main()
