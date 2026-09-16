"""Approve-then-send outreach emailer (Gmail SMTP over SSL:465).

Nothing sends until send() is called explicitly (via --send or the ✅ reaction poller).
Guardrails: per-recipient dedupe, daily cap, explicit `enabled` flag.
"""
import datetime as dt
import json
import logging
import re
import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path

logger = logging.getLogger(__name__)

DATA = Path(__file__).parent / "data"
OUTBOX = DATA / "outbox.json"
EMAILED = DATA / "emailed.json"


def _load(p, default):
    return json.loads(p.read_text()) if p.exists() else default


def _save(p, obj):
    DATA.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, indent=2))


def _today() -> str:
    return dt.date.today().isoformat()


def sanitize(text: str) -> str:
    if not text:
        return text
    return (text.replace(" — ", ", ").replace(" – ", ", ").replace("—", "-").replace("–", "-"))


def load_app_password(path: str) -> str:
    p = Path(path).expanduser()
    if not p.exists():
        return ""
    return "".join(p.read_text().split())


def build_email(opp: dict, ecfg: dict) -> tuple[str, str]:
    draft = (opp.get("_draft") or "").strip()
    subject, body = "", draft
    for line in draft.splitlines():
        if line.lower().startswith("subject:"):
            subject = line.split(":", 1)[1].strip()
            body = draft.replace(line, "", 1).strip()
            break
    if not subject:
        subject = f"Interested in your role — {opp.get('title', '')[:50]}"
    m = re.search(r"(?im)^\s*(best|best regards|regards|thanks|thank you|sincerely|cheers)\b", body)
    if m:
        body = body[:m.start()].rstrip()
    extras = []
    if ecfg.get("attach_resume"):
        extras.append("My resume is attached.")
    if ecfg.get("ssrn_url"):
        extras.append(f"Recent research (SSRN): {ecfg['ssrn_url']}")
    if extras:
        body = body.rstrip() + "\n\n" + " ".join(extras)
    sig = (ecfg.get("signature") or "").strip()
    if sig and sig not in body:
        body = body.rstrip() + "\n\n" + sig
    return sanitize(subject), sanitize(body)


def enqueue(opp: dict, subject: str, body: str, to_email: str):
    ob = _load(OUTBOX, {})
    ob[opp["id"]] = {
        "to": to_email, "subject": subject, "body": body,
        "title": opp.get("title", ""), "url": opp.get("url", ""),
        "status": "pending", "queued": dt.datetime.now().isoformat(),
    }
    _save(OUTBOX, ob)


def list_pending() -> dict:
    return {k: v for k, v in _load(OUTBOX, {}).items() if v.get("status") == "pending"}


def _sent_today(emailed: dict) -> int:
    return sum(1 for v in emailed.values() if v.get("date") == _today())


def _smtp_send(frm, pw, to, subject, body, attachment_path="", in_reply_to=""):
    msg = EmailMessage()
    msg["From"] = frm
    msg["To"] = to
    msg["Subject"] = sanitize(subject)
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = in_reply_to
    msg.set_content(sanitize(body))
    if attachment_path:
        ap = Path(attachment_path).expanduser()
        if ap.exists():
            msg.add_attachment(ap.read_bytes(), maintype="application", subtype="pdf", filename=ap.name)
    ctx = ssl.create_default_context()
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ctx, timeout=30) as s:
        s.login(frm, pw)
        s.send_message(msg)


def send(ids, ecfg: dict, resume_path: str = "") -> str:
    if not ecfg.get("enabled"):
        return "❌ Email disabled (set email.enabled: true in profile.yaml)."
    pw = load_app_password(ecfg.get("app_password_file", ""))
    if not pw:
        return f"❌ No app password at {ecfg.get('app_password_file')} — create it first (chmod 600)."
    frm = ecfg.get("from", "")
    maxday = int(ecfg.get("max_per_day", 5))
    attach = resume_path if ecfg.get("attach_resume") else ""
    ob = _load(OUTBOX, {})
    emailed = _load(EMAILED, {})
    targets = list(ob.keys()) if ids == ["all"] else ids
    out = []
    for oid in targets:
        item = ob.get(oid)
        if not item or item.get("status") != "pending":
            out.append(f"  {oid}: skipped (not pending)"); continue
        to = item["to"]
        if to in emailed:
            item["status"] = "skipped-dupe"; out.append(f"  {oid}: skip — {to} already emailed"); continue
        if _sent_today(emailed) >= maxday:
            out.append(f"  {oid}: skip — daily cap ({maxday}) reached"); continue
        try:
            attach_this = "" if item.get("no_attach") else attach
            _smtp_send(frm, pw, to, item["subject"], item["body"], attach_this, item.get("in_reply_to", ""))
            item["status"] = "sent"; item["sent"] = dt.datetime.now().isoformat()
            emailed[to] = {"date": _today(), "title": item["title"], "oid": oid}
            out.append(f"  {oid}: ✅ SENT to {to}")
        except Exception as e:
            item["status"] = "error"; out.append(f"  {oid}: ❌ ERROR {e}")
    _save(OUTBOX, ob)
    _save(EMAILED, emailed)
    return "\n".join(out) or "  (nothing to send)"


def test_send(ecfg: dict, resume_path: str = "") -> str:
    if not ecfg.get("enabled"):
        return "❌ Email disabled."
    pw = load_app_password(ecfg.get("app_password_file", ""))
    if not pw:
        return f"❌ No app password at {ecfg.get('app_password_file')}."
    frm = ecfg.get("from", "")
    attach = resume_path if ecfg.get("attach_resume") else ""
    try:
        _smtp_send(frm, pw, frm, "✅ Hiring Finder — test email",
                   "Test from your hiring-finder outreach setup. If you see this with the resume attached, "
                   "SMTP + app password + attachment all work.\n\n" + (ecfg.get("signature") or "").strip(), attach)
        note = " (resume attached)" if attach and Path(attach).expanduser().exists() else " (no resume found)"
        return f"✅ Test email sent to {frm}{note}. Check your inbox."
    except Exception as e:
        return f"❌ Test failed: {e}"
