"""Close the loop: detect replies to sent outreach (Gmail IMAP, read-only) and notify Slack;
draft polite follow-ups for outreach with no reply after N days (approve-then-send).
"""
import datetime as dt
import email as emaillib
import imaplib
import logging
from email.utils import parseaddr
from pathlib import Path

import requests

import emailer

logger = logging.getLogger(__name__)
REPLIED = emailer.DATA / "replied.json"
API = "https://slack.com/api"


def _imap(ecfg):
    pw = emailer.load_app_password(ecfg.get("app_password_file", ""))
    frm = ecfg.get("from", "")
    if not (pw and frm):
        raise RuntimeError("missing from/app_password")
    M = imaplib.IMAP4_SSL("imap.gmail.com", 993)
    M.login(frm, pw)
    return M


def _slack(scfg, text):
    tok_p = Path(scfg.get("token_file", "")).expanduser()
    ch = scfg.get("channel_id", "")
    if not (tok_p.exists() and ch):
        return
    try:
        requests.post(f"{API}/chat.postMessage", headers={"Authorization": f"Bearer {tok_p.read_text().strip()}"},
                      json={"channel": ch, "text": text}, timeout=10)
    except Exception as e:
        logger.warning("slack notify failed: %s", e)


def check_replies(ecfg, scfg, days=30) -> list:
    """Post a Slack ping for any new reply from an address (or domain) we emailed."""
    emailed = emailer._load(emailer.EMAILED, {})
    if not emailed:
        return []
    replied = emailer._load(REPLIED, {})
    domains = {k.split("@")[-1].lower(): k for k in emailed}
    try:
        M = _imap(ecfg)
    except Exception as e:
        logger.warning("IMAP login failed (enable IMAP in Gmail?): %s", e)
        return []
    new = []
    try:
        M.select("INBOX")
        since = (dt.date.today() - dt.timedelta(days=days)).strftime("%d-%b-%Y")
        typ, data = M.search(None, f"(SINCE {since})")
        ids = data[0].split()[-300:] if data and data[0] else []
        for i in ids:
            typ, md = M.fetch(i, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)])")
            if not md or not md[0]:
                continue
            msg = emaillib.message_from_bytes(md[0][1])
            frm_addr = parseaddr(msg.get("From", ""))[1].lower()
            if not frm_addr:
                continue
            dom = frm_addr.split("@")[-1]
            key = frm_addr if frm_addr in emailed else domains.get(dom)
            if key and key not in replied:
                subj = str(msg.get("Subject", ""))[:80]
                replied[key] = {"from": frm_addr, "subject": subj, "seen": dt.datetime.now().isoformat()}
                new.append((key, subj))
    finally:
        try:
            M.logout()
        except Exception:
            pass
    if new:
        emailer._save(REPLIED, replied)
        for key, subj in new:
            title = emailed.get(key, {}).get("title", "")
            _slack(scfg, f"🎉 *Reply from {key}*\n_{title[:70]}_\nSubject: {subj}\nWorth a prompt follow-up.")
    return new


def draft_followups(ecfg, days=4) -> int:
    """Queue a polite follow-up for sent outreach with no reply after `days`. One per contact."""
    emailed = emailer._load(emailer.EMAILED, {})
    replied = emailer._load(REPLIED, {})
    ob = emailer._load(emailer.OUTBOX, {})
    sig = (ecfg.get("signature") or "").strip()
    made = 0
    for to, info in emailed.items():
        if to in replied:
            continue
        try:
            sent_day = dt.date.fromisoformat(info.get("date", ""))
        except Exception:
            continue
        if (dt.date.today() - sent_day).days < days:
            continue
        fu_id = (info.get("oid", "") or to) + "_fu"
        if fu_id in ob:
            continue
        subject = emailer.sanitize(f"Following up: {info.get('title', 'the role')[:50]}")
        body = emailer.sanitize(
            "I wanted to gently follow up on my earlier note about the role below. I remain very "
            "interested and would be glad to share more about how my background fits. Happy to connect "
            "whenever is convenient.")
        if sig:
            body += "\n\n" + sig
        ob[fu_id] = {"to": to, "subject": subject, "body": body, "title": info.get("title", ""),
                     "url": "", "status": "pending", "queued": dt.datetime.now().isoformat()}
        made += 1
    if made:
        emailer._save(emailer.OUTBOX, ob)
    return made
