"""Hiring-post fetcher — the Hacker News "Ask HN: Who is hiring?" monthly thread.

Each top-level comment is a hiring post, usually formatted as
  Company | Role | Location | Comp | ... | contact-email-or-link
We keep posts that include a contact email so we can do approve-then-send outreach.
No auth (Algolia HN API).
"""
import datetime as dt
import html as _html
import logging
import re

import requests

logger = logging.getLogger(__name__)
HEADERS = {"User-Agent": "Mozilla/5.0 (hiring-finder)"}
HN_SEARCH = "http://hn.algolia.com/api/v1/search_by_date"
HN_ITEM = "http://hn.algolia.com/api/v1/items/{}"
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
TAG_RE = re.compile(r"<[^>]+>")

# Only treat a post as actionable if it explicitly invites applications (opt-in signal).
INVITE_RE = re.compile(r"(send|email|shoot|forward|apply)\b.{0,30}\b(resume|cv|application)"
                       r"|(resume|cv)\b.{0,20}\b(to|at)\b", re.I)
INVITE_PHRASES = ["send your resume", "email your resume", "apply by emailing",
                  "email me your resume", "send resume to", "apply by email"]


def _clean(raw: str) -> str:
    if not raw:
        return ""
    t = TAG_RE.sub(" ", raw)
    t = _html.unescape(t)
    return re.sub(r"\s+", " ", t).strip()


def _latest_thread_id():
    try:
        r = requests.get(HN_SEARCH, params={"query": "Ask HN: Who is hiring?",
                         "tags": "story", "hitsPerPage": 10}, headers=HEADERS, timeout=20).json()
        hits = [h for h in r.get("hits", []) if "who is hiring" in (h.get("title") or "").lower()]
        return (hits[0]["objectID"], hits[0].get("title", "")) if hits else (None, "")
    except Exception as e:
        logger.warning("HN thread lookup failed: %s", e)
        return (None, "")


def fetch_hn_hiring(max_posts=80, require_email=True):
    sid, title = _latest_thread_id()
    if not sid:
        return []
    logger.info("HN thread: %s (id %s)", title, sid)
    try:
        item = requests.get(HN_ITEM.format(sid), headers=HEADERS, timeout=30).json()
    except Exception as e:
        logger.warning("HN item fetch failed: %s", e)
        return []
    out = []
    for c in item.get("children", []):
        txt = _clean(c.get("text"))
        if not txt or len(txt) < 30:
            continue
        m = EMAIL_RE.search(txt)
        email = m.group(0) if m else ""
        if require_email and not email:
            continue
        cid = c.get("id")
        head = txt.split(" | ")
        headline = " | ".join(head[:4])[:180] if len(head) > 1 else txt[:120]
        out.append({
            "id": f"hn_{cid}",
            "type": "job",
            "source": "hn-whoishiring",
            "title": headline,
            "email": email,
            "url": f"https://news.ycombinator.com/item?id={cid}",
            "text": txt[:1600],
        })
        if len(out) >= max_posts:
            break
    return out


def fetch_hn_fulltext(days=60, max_posts=60):
    """Broaden beyond the monthly thread: any recent HN comment that shares an email AND
    explicitly invites applications (send/email your resume). Opt-in only, recency-bounded."""
    import time as _t
    cutoff = int(_t.time()) - days * 86400
    found = {}
    for q in INVITE_PHRASES:
        try:
            r = requests.get("http://hn.algolia.com/api/v1/search_by_date",
                             params={"query": q, "tags": "comment",
                                     "numericFilters": f"created_at_i>{cutoff}", "hitsPerPage": 50},
                             headers=HEADERS, timeout=20).json()
        except Exception as e:
            logger.warning("HN fulltext '%s' failed: %s", q, e)
            continue
        for hit in r.get("hits", []):
            oid = hit.get("objectID")
            if not oid or f"hn_{oid}" in found:
                continue
            txt = _clean(hit.get("comment_text"))
            if len(txt) < 40:
                continue
            m = EMAIL_RE.search(txt)
            if not m or not INVITE_RE.search(txt):
                continue  # require both an email and an explicit application invitation
            head = txt.split(" | ")
            headline = " | ".join(head[:4])[:180] if len(head) > 1 else txt[:120]
            found[f"hn_{oid}"] = {
                "id": f"hn_{oid}", "type": "job", "source": "hn-fulltext",
                "title": headline, "email": m.group(0),
                "url": f"https://news.ycombinator.com/item?id={oid}", "text": txt[:1600],
            }
            if len(found) >= max_posts:
                break
    return list(found.values())


def fetch_all(profile: dict):
    merged = {}
    for o in fetch_hn_hiring(profile.get("hn_max_posts", 80), profile.get("require_email", True)):
        merged[o["id"]] = o
    if profile.get("hn_fulltext_enabled", True):
        for o in fetch_hn_fulltext(profile.get("hn_fulltext_days", 60), profile.get("hn_fulltext_max", 60)):
            merged.setdefault(o["id"], o)
    return list(merged.values())
