"""Hiring-post fetchers (email-outreach only).

Sources (no auth):
  1. HN "Ask HN: Who is hiring?" monthly thread.
  2. Broader HN full-text scan: any recent comment that shares an email AND explicitly
     invites applications (opt-in, recency-bounded).
Only posts with a usable contact email are kept.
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
URL_RE = re.compile(r"https?://[^\s|)>\]]+")
TAG_RE = re.compile(r"<[^>]+>")

INVITE_RE = re.compile(r"(send|email|shoot|forward|apply)\b.{0,30}\b(resume|cv|application)"
                       r"|(resume|cv)\b.{0,20}\b(to|at)\b", re.I)
INVITE_PHRASES = ["send your resume", "email your resume", "apply by emailing",
                  "email me your resume", "send resume to", "apply by email"]
_BAD_LOCAL = re.compile(r"^[+.\-]|your|example|domain|yourname|firstname\.lastname", re.I)


def _clean(raw: str) -> str:
    if not raw:
        return ""
    return re.sub(r"\s+", " ", _html.unescape(TAG_RE.sub(" ", raw))).strip()


def _valid_email(e: str) -> bool:
    if not e or "@" not in e:
        return False
    local, _, domain = e.partition("@")
    if len(local) < 2 or _BAD_LOCAL.search(local):
        return False
    if any(b in e.lower() for b in ["example.com", "yourdomain", "company.com", "domain.com"]):
        return False
    return "." in domain


def _extract_email(text: str) -> str:
    m = EMAIL_RE.search(text)
    if m and _valid_email(m.group(0)):
        return m.group(0)
    # de-obfuscate only explicit bracketed/parenthesized forms: name [at] co [dot] com
    t = re.sub(r"\s*[\[\(]\s*at\s*[\]\)]\s*", "@", text, flags=re.I)
    t = re.sub(r"\s*[\[\(]\s*dot\s*[\]\)]\s*", ".", t, flags=re.I)
    m = EMAIL_RE.search(t)
    return m.group(0) if (m and _valid_email(m.group(0))) else ""


def _company_url(text: str) -> str:
    for u in URL_RE.findall(text):
        if "ycombinator" not in u and "news.yc" not in u:
            return u.rstrip(".,)")
    return ""


def _build_item(oid, txt, source):
    email = _extract_email(txt)
    if not email:
        return None
    head = txt.split(" | ")
    headline = " | ".join(head[:4])[:180] if len(head) > 1 else txt[:120]
    return {
        "id": f"hn_{oid}", "type": "job", "source": source, "title": headline,
        "email": email, "company_url": _company_url(txt),
        "url": f"https://news.ycombinator.com/item?id={oid}", "text": txt[:1600],
    }


def fetch_company_context(url: str) -> str:
    if not url:
        return ""
    try:
        r = requests.get(url, headers=HEADERS, timeout=12)
        if r.status_code != 200:
            return ""
        return _clean(r.text)[:900]
    except Exception:
        return ""


def _latest_thread_id():
    try:
        r = requests.get(HN_SEARCH, params={"query": "Ask HN: Who is hiring?", "tags": "story",
                         "hitsPerPage": 10}, headers=HEADERS, timeout=20).json()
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
        if len(txt) < 30:
            continue
        it = _build_item(c.get("id"), txt, "hn-whoishiring")
        if it:
            out.append(it)
        if len(out) >= max_posts:
            break
    return out


def fetch_hn_fulltext(days=60, max_posts=60):
    import time as _t
    cutoff = int(_t.time()) - days * 86400
    found = {}
    for q in INVITE_PHRASES:
        try:
            r = requests.get(HN_SEARCH, params={"query": q, "tags": "comment",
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
            if len(txt) < 40 or not INVITE_RE.search(txt):
                continue
            it = _build_item(oid, txt, "hn-fulltext")
            if it:
                found[f"hn_{oid}"] = it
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
