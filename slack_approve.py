"""Slack ✅-to-send for job outreach: post a rich card per pending outreach email,
then send the email when you react ✅ on that message.
"""
import json
import logging
from pathlib import Path

import requests

import emailer

logger = logging.getLogger(__name__)

MSGS = emailer.DATA / "slack_msgs.json"
CHECK = {"white_check_mark", "heavy_check_mark", "ballot_box_with_check", "+1"}
API = "https://slack.com/api"


def _load(p, d):
    return json.loads(p.read_text()) if p.exists() else d


def _save(p, o):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(o, indent=2))


def _token(scfg):
    p = Path(scfg.get("token_file", "")).expanduser()
    return p.read_text().strip() if p.exists() else ""


def _hdr(tok):
    return {"Authorization": f"Bearer {tok}"}


def check_slack(scfg) -> str:
    tok = _token(scfg)
    if not tok:
        return f"❌ No bot token at {scfg.get('token_file')}"
    a = requests.get(f"{API}/auth.test", headers=_hdr(tok), timeout=10).json()
    if not a.get("ok"):
        return f"❌ auth.test failed: {a.get('error')}"
    out = [f"✓ bot authed as '{a.get('user')}' in team '{a.get('team')}'"]
    ch = scfg.get("channel_id", "")
    if not ch:
        return "\n".join(out) + "\n❌ channel_id not set in profile.yaml"
    info = requests.get(f"{API}/conversations.info", headers=_hdr(tok), params={"channel": ch}, timeout=10).json()
    if info.get("ok"):
        out.append(f"✓ channel #{info['channel'].get('name')} reachable, member={info['channel'].get('is_member')}")
    else:
        out.append(f"❌ channel access: {info.get('error')}")
    return "\n".join(out)


def post_pending(scfg, ecfg) -> int:
    tok = _token(scfg)
    ch = scfg.get("channel_id", "")
    if not (tok and ch):
        logger.warning("slack_bot not fully configured (token/channel)"); return 0
    msgs = _load(MSGS, {})
    posted = {v["oid"] for v in msgs.values()}
    ob = _load(emailer.OUTBOX, {})
    n = 0
    for oid, item in ob.items():
        if item.get("status") != "pending" or oid in posted:
            continue
        kind = item.get("kind", "job")
        body_q = "\n".join("> " + l for l in item.get("body", "").splitlines())
        if kind == "reply":
            head = "↩️ *Reply ready — react :white_check_mark: to send*"
        elif kind == "followup":
            head = "🔁 *Follow-up ready — react :white_check_mark: to send*"
        else:
            head = "💼 *Job outreach ready — react :white_check_mark: to send*"
        text = (f"{head}\n"
                f"✉️ To: `{item['to']}`\n"
                f"📝 *Subject:* {item['subject']}\n"
                + (f"🔗 {item.get('url','')}\n" if item.get("url") else "")
                + f"\n{body_q}\n\n_(id: {oid})_")
        r = requests.post(f"{API}/chat.postMessage", headers=_hdr(tok),
                          json={"channel": ch, "text": text}, timeout=10).json()
        if r.get("ok"):
            msgs[r["ts"]] = {"oid": oid, "to": item["to"]}
            n += 1
        else:
            logger.warning("chat.postMessage failed: %s", r.get("error"))
    _save(MSGS, msgs)
    return n


def poll_once(scfg, ecfg, resume_path="") -> list:
    tok = _token(scfg)
    ch = scfg.get("channel_id", "")
    if not (tok and ch):
        return []
    msgs = _load(MSGS, {})
    ob = _load(emailer.OUTBOX, {})
    sent = []
    for ts, info in msgs.items():
        oid = info["oid"]
        item = ob.get(oid)
        if not item or item.get("status") != "pending":
            continue
        r = requests.get(f"{API}/reactions.get", headers=_hdr(tok),
                         params={"channel": ch, "timestamp": ts}, timeout=10).json()
        if not r.get("ok"):
            continue
        names = {x["name"] for x in (r.get("message", {}).get("reactions") or [])}
        if names & CHECK:
            result = emailer.send([oid], ecfg, resume_path)
            if "SENT to" in result:
                requests.post(f"{API}/chat.postMessage", headers=_hdr(tok),
                              json={"channel": ch, "thread_ts": ts, "text": f"📤 Sent to {item['to']} ✅"}, timeout=10)
                sent.append(oid)
            else:
                reason = result.strip() or "unknown"
                if info.get("note") != reason:  # avoid repeating the same failure each poll
                    requests.post(f"{API}/chat.postMessage", headers=_hdr(tok),
                                  json={"channel": ch, "thread_ts": ts,
                                        "text": f"⚠️ Not sent to {item['to']}: {reason}"}, timeout=10)
                    info["note"] = reason
                    _save(MSGS, msgs)
    return sent


LEADS_POSTED = emailer.DATA / "leads_posted.json"
BLOCKED_POSTED = emailer.DATA / "blocked_posted.json"


def post_blocked(scfg, items) -> int:
    """Post one non-actionable card per high-fit match whose draft the standard refused.

    There is no ✅-to-send path here and nothing is enqueued. The card exists so a
    NEEDS_EDIT or NEEDS_RESEARCH match stays visible on a run that also queued READY drafts,
    instead of only appearing in the log. Deduped by match id, so a match that is retried on
    later runs is surfaced once.
    """
    tok = _token(scfg)
    ch = scfg.get("channel_id", "")
    if not (tok and ch):
        logger.warning("slack_bot not fully configured (token/channel)"); return 0
    done = set(_load(BLOCKED_POSTED, []))
    n = 0
    for o in items:
        oid = o.get("id", "")
        if not oid or oid in done:
            continue
        issues = [i for i in (o.get("_draft_issues") or []) if isinstance(i, str)]
        draft = o.get("_draft") if isinstance(o.get("_draft"), str) else ""
        text = ("\U0001f50e *Draft blocked \u2014 review and send it yourself (no :white_check_mark: path)*\n"
                f"*{o.get('title', '(role)')}*  \u00b7  fit {o.get('_score', '?')}/100\n"
                + (f"\u2709\ufe0f To: `{o['email']}`\n" if o.get("email") else "")
                + f"\U0001f6ab *{o.get('_draft_status') or 'no draft'}* \u00b7 {len(issues)} issue(s): "
                + ("; ".join(issues[:5]) if issues else "(none recorded)") + "\n"
                + (f"\U0001f517 {o['url']}\n" if o.get("url") else "")
                + ("\n\u270d\ufe0f *Draft (not sendable):*\n"
                   + "\n".join("> " + l for l in draft[:1200].splitlines()) if draft else ""))
        r = requests.post(f"{API}/chat.postMessage", headers=_hdr(tok),
                          json={"channel": ch, "text": text, "unfurl_links": False}, timeout=10).json()
        if r.get("ok"):
            done.add(oid)
            n += 1
        else:
            logger.warning("blocked-draft post failed: %s", r.get("error"))
    _save(BLOCKED_POSTED, sorted(done))
    return n


def post_leads(scfg, leads) -> int:
    """Post apply-yourself job-board leads (no email, no check-to-send). Deduped by lead id."""
    tok = _token(scfg)
    ch = scfg.get("channel_id", "")
    if not (tok and ch):
        return 0
    done = set(_load(LEADS_POSTED, []))
    n = 0
    for o in leads:
        lid = o.get("id", "")
        if not lid or lid in done:
            continue
        why = (o.get("_reasoning", "") or "").strip()
        why = (why[:240] + "\u2026") if len(why) > 240 else why
        text = ("\U0001f517 *Job lead \u2014 apply directly (no email on file)*\n"
                f"*{o.get('title','(role)')}*  \u00b7  fit {o.get('_score','?')}/100  \u00b7  _{o.get('source','')}_\n"
                + (f"_{why}_\n" if why else "")
                + f"\U0001f449 Apply: {o.get('apply_url','')}")
        r = requests.post(f"{API}/chat.postMessage", headers=_hdr(tok),
                          json={"channel": ch, "text": text, "unfurl_links": False}, timeout=10).json()
        if r.get("ok"):
            done.add(lid); n += 1
        else:
            logger.warning("lead post failed: %s", r.get("error"))
    _save(LEADS_POSTED, sorted(done))
    return n
