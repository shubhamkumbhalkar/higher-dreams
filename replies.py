"""Close the loop: detect replies to sent outreach (Gmail IMAP), auto-draft a threaded
response as a ✅-to-send card, notify Slack, and draft follow-ups for non-responders.
"""
import datetime as dt
import email as emaillib
import imaplib
import logging
import re
from email.utils import parseaddr
from pathlib import Path

import requests

import emailer
import scorer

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


def _resume_text(path):
    try:
        import pdfplumber
        p = Path(path).expanduser()
        if not p.exists():
            return ""
        with pdfplumber.open(p) as pdf:
            return "\n".join((pg.extract_text() or "") for pg in pdf.pages)
    except Exception:
        return ""


def _get_body(msg) -> str:
    try:
        if msg.is_multipart():
            for part in msg.walk():
                if part.get_content_type() == "text/plain" and "attachment" not in str(part.get("Content-Disposition", "")):
                    return (part.get_payload(decode=True) or b"").decode(part.get_content_charset() or "utf-8", "ignore")
        else:
            return (msg.get_payload(decode=True) or b"").decode(msg.get_content_charset() or "utf-8", "ignore")
    except Exception:
        return ""
    return ""


def _their_new_text(body: str) -> str:
    """Trim quoted history so the model sees just their new message."""
    lines = []
    for ln in body.splitlines():
        if re.match(r"^\s*On .*wrote:\s*$", ln) or ln.strip().startswith(">"):
            break
        lines.append(ln)
    return re.sub(r"\s+\n", "\n", "\n".join(lines)).strip()[:1500]


def _queue_reply_draft(ecfg, profile, key, their_from, their_subject, their_body, msgid) -> bool:
    ob = emailer._load(emailer.OUTBOX, {})
    rid = key + "_reply"
    if rid in ob:
        return False
    emailed = emailer._load(emailer.EMAILED, {})
    context = emailed.get(key, {}).get("title", "")
    resume = _resume_text(profile.get("resume_path", ""))
    body = scorer.draft_reply(profile.get("profile_summary", ""), resume, context, their_body)
    if not body or re.search(r"<[^>]+>|\[[^\]]+\]|\{[^}]+\}", body):
        logger.warning("reply draft empty/placeholder for %s; skipping", key)
        return False
    sig = (ecfg.get("signature") or "").strip()
    body = emailer.sanitize(body) + (("\n\n" + sig) if sig else "")
    subj = their_subject if their_subject.lower().startswith("re:") else "Re: " + (context[:60] or "your message")
    ob[rid] = {"to": their_from, "subject": emailer.sanitize(subj), "body": body, "title": context,
               "url": "", "status": "pending", "kind": "reply", "no_attach": True,
               "in_reply_to": msgid, "queued": dt.datetime.now().isoformat()}
    emailer._save(emailer.OUTBOX, ob)
    return True


def check_replies(ecfg, scfg, profile=None, days=30) -> list:
    """Detect new replies from emailed contacts; notify Slack and auto-draft a threaded reply."""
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
            typ, md = M.fetch(i, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT MESSAGE-ID)])")
            if not md or not md[0]:
                continue
            hdr = emaillib.message_from_bytes(md[0][1])
            frm_addr = parseaddr(hdr.get("From", ""))[1].lower()
            if not frm_addr:
                continue
            dom = frm_addr.split("@")[-1]
            key = frm_addr if frm_addr in emailed else domains.get(dom)
            if not key or key in replied:
                continue
            subj = str(hdr.get("Subject", ""))[:80]
            msgid = str(hdr.get("Message-ID", "")).strip()
            # fetch body for drafting
            their_body = ""
            try:
                t2, full = M.fetch(i, "(BODY.PEEK[])")
                if full and full[0]:
                    their_body = _their_new_text(_get_body(emaillib.message_from_bytes(full[0][1])))
            except Exception:
                pass
            replied[key] = {"from": frm_addr, "subject": subj, "seen": dt.datetime.now().isoformat()}
            drafted = False
            if profile:
                try:
                    drafted = _queue_reply_draft(ecfg, profile, key, frm_addr, subj, their_body, msgid)
                except Exception as e:
                    logger.warning("reply draft failed for %s: %s", key, e)
            new.append((key, subj, drafted))
    finally:
        try:
            M.logout()
        except Exception:
            pass
    if new:
        emailer._save(REPLIED, replied)
        for key, subj, drafted in new:
            title = emailed.get(key, {}).get("title", "")
            tail = "A reply draft is ready below (react to send)." if drafted else "Worth a prompt reply."
            _slack(scfg, f"🎉 *Reply from {key}*\n_{title[:70]}_\nSubject: {subj}\n{tail}")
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
                     "url": "", "status": "pending", "kind": "followup", "no_attach": True,
                     "queued": dt.datetime.now().isoformat()}
        made += 1
    if made:
        emailer._save(emailer.OUTBOX, ob)
    return made
