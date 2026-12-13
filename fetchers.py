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


def _kw_hit(text: str, keywords) -> bool:
    t = (text or "").lower()
    return any(k.lower() in t for k in (keywords or []))


_LEAD_REMOTE_OK = re.compile(r"remote|anywhere|worldwide|us[\s-]?remote|united states", re.I)


def _lead_item(oid, title, company, apply_url, text, source):
    """A job-board lead (no contact email — user applies via the URL)."""
    title = _clean(title)[:180]
    company = _clean(company)[:80]
    label = f"{title} | {company}" if company else title
    return {
        "id": f"{source}_{oid}", "type": "lead", "source": source,
        "title": label, "company": company, "email": "",
        "apply_url": apply_url, "company_url": apply_url,
        "url": apply_url, "text": (_clean(text)[:1600] or label),
    }


def fetch_remoteok(keywords, max_posts=60):
    """RemoteOK public JSON feed (no auth). Remote roles, apply via URL."""
    out = []
    try:
        data = requests.get("https://remoteok.com/api", headers=HEADERS, timeout=20).json()
    except Exception as e:
        logger.warning("RemoteOK fetch failed: %s", e)
        return out
    for j in data:
        if not isinstance(j, dict) or not j.get("id"):
            continue
        blob = " ".join(str(j.get(k, "")) for k in ("position", "description", "tags", "company"))
        if keywords and not _kw_hit(blob, keywords):
            continue
        it = _lead_item(j.get("id"), j.get("position", ""), j.get("company", ""),
                        j.get("url", ""), j.get("description", "") or blob, "remoteok")
        if it["apply_url"]:
            out.append(it)
        if len(out) >= max_posts:
            break
    return out


def fetch_remotive(keywords, max_posts=60):
    """Remotive public JSON API (no auth)."""
    out = []
    try:
        data = requests.get("https://remotive.com/api/remote-jobs", params={"limit": 200},
                            headers=HEADERS, timeout=20).json()
    except Exception as e:
        logger.warning("Remotive fetch failed: %s", e)
        return out
    for j in data.get("jobs", []):
        blob = " ".join(str(j.get(k, "")) for k in ("title", "description", "category", "company_name"))
        if keywords and not _kw_hit(blob, keywords):
            continue
        loc = str(j.get("candidate_required_location", ""))
        if loc and not _LEAD_REMOTE_OK.search(loc) and "worldwide" not in loc.lower():
            continue
        it = _lead_item(j.get("id"), j.get("title", ""), j.get("company_name", ""),
                        j.get("url", ""), j.get("description", "") or blob, "remotive")
        if it["apply_url"]:
            out.append(it)
        if len(out) >= max_posts:
            break
    return out


def fetch_arbeitnow(keywords, max_posts=60):
    """Arbeitnow free job-board API (no auth)."""
    out = []
    try:
        data = requests.get("https://www.arbeitnow.com/api/job-board-api",
                            headers=HEADERS, timeout=20).json()
    except Exception as e:
        logger.warning("Arbeitnow fetch failed: %s", e)
        return out
    for j in data.get("data", []):
        blob = " ".join(str(j.get(k, "")) for k in ("title", "description", "tags", "company_name"))
        if keywords and not _kw_hit(blob, keywords):
            continue
        slug = j.get("slug") or j.get("url", "")
        it = _lead_item(slug, j.get("title", ""), j.get("company_name", ""),
                        j.get("url", ""), j.get("description", "") or blob, "arbeitnow")
        if it["apply_url"]:
            out.append(it)
        if len(out) >= max_posts:
            break
    return out


def fetch_jobicy(keywords, max_posts=60):
    """Jobicy public JSON API (no auth). Remote jobs; apply via URL."""
    out = []
    try:
        data = requests.get("https://jobicy.com/api/v2/remote-jobs",
                            params={"count": 100}, headers=HEADERS, timeout=20).json()
    except Exception as e:
        logger.warning("Jobicy fetch failed: %s", e)
        return out
    for j in data.get("jobs", []):
        blob = " ".join(str(j.get(k, "")) for k in ("jobTitle", "jobExcerpt", "jobIndustry", "companyName"))
        if keywords and not _kw_hit(blob, keywords):
            continue
        it = _lead_item(j.get("id"), j.get("jobTitle", ""), j.get("companyName", ""),
                        j.get("url", ""), j.get("jobExcerpt", "") or blob, "jobicy")
        if it["apply_url"]:
            out.append(it)
        if len(out) >= max_posts:
            break
    return out


def fetch_workingnomads(keywords, max_posts=60):
    """Working Nomads public JSON API (no auth)."""
    out = []
    try:
        data = requests.get("https://www.workingnomads.com/api/exposed_jobs/",
                            headers=HEADERS, timeout=20).json()
    except Exception as e:
        logger.warning("Working Nomads fetch failed: %s", e)
        return out
    rows = data if isinstance(data, list) else data.get("jobs", [])
    for j in rows:
        blob = " ".join(str(j.get(k, "")) for k in ("title", "description", "category_name", "tags", "company_name"))
        if keywords and not _kw_hit(blob, keywords):
            continue
        it = _lead_item(j.get("url", ""), j.get("title", ""), j.get("company_name", ""),
                        j.get("url", ""), j.get("description", "") or blob, "workingnomads")
        if it["apply_url"]:
            out.append(it)
        if len(out) >= max_posts:
            break
    return out


def fetch_weworkremotely(keywords, max_posts=60):
    """We Work Remotely public RSS (no auth). Parse the programming category feed."""
    out = []
    try:
        r = requests.get("https://weworkremotely.com/categories/remote-programming-jobs.rss",
                         headers=HEADERS, timeout=20)
        if r.status_code != 200:
            return out
        import xml.etree.ElementTree as ET
        root = ET.fromstring(r.content)
        for item in root.iter("item"):
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            desc = (item.findtext("description") or "")
            # WWR titles are "Company: Role"
            company, _, role = title.partition(":")
            role = (role or title).strip()
            blob = f"{title} {desc}"
            if keywords and not _kw_hit(blob, keywords):
                continue
            it = _lead_item(link or title, role, company.strip(), link, desc or blob, "weworkremotely")
            if it["apply_url"]:
                out.append(it)
            if len(out) >= max_posts:
                break
    except Exception as e:
        logger.warning("WeWorkRemotely fetch failed: %s", e)
    return out


# ---- Direct ATS boards (Greenhouse / Ashby): curated companies, apply-yourself leads ----
_US_STATES = ("AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO "
              "MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC").split()
_US_STRONG = re.compile(r"united states|\bu\.?s\.?a?\b|,\s*(" + "|".join(_US_STATES) + r")\b"
                        r"|new york|san francisco|seattle|boston|austin|chicago|los angeles|denver|"
                        r"atlanta|washington|portland|dallas|houston|miami|bay area|mountain view|"
                        r"palo alto|sunnyvale|san jose|bellevue|redmond|menlo park", re.I)
_NON_US = re.compile(r"\b(india|mexico|canada|united kingdom|u\.?k\.?|england|london|ireland|dublin|"
                     r"germany|berlin|munich|france|paris|spain|madrid|barcelona|poland|warsaw|krakow|"
                     r"brazil|australia|singapore|japan|tokyo|netherlands|amsterdam|portugal|lisbon|"
                     r"israel|tel aviv|bangalore|bengaluru|hyderabad|pune|gurgaon|toronto|vancouver|"
                     r"emea|apac|latam|romania|bucharest|ukraine|philippines|argentina|colombia|"
                     r"new zealand|south africa|sweden|stockholm|switzerland|zurich|italy|norway|"
                     r"denmark|finland|austria|belgium|czech|hungary|greece|turkey|uae|dubai|korea|"
                     r"seoul|china|shanghai|taiwan|vietnam|indonesia|malaysia|thailand|hong kong)\b", re.I)
_JUNIOR_RE = re.compile(r"\b(intern|internship|new[\s-]?grad|university grad|co-?op|apprentice|"
                        r"entry[\s-]?level|early career|graduate program|working student)\b", re.I)
# Precise, senior/relevant role match (word-boundary; avoids substring noise like 'go' in Chicago)
_ROLE_RE = re.compile(r"\b(software engineer|software development engineer|software developer|"
                      r"backend|back[\s-]?end|distributed systems|platform engineer|infrastructure engineer|"
                      r"systems engineer|site reliability|sre|cloud engineer|principal engineer|"
                      r"staff engineer|senior engineer|senior software|lead engineer|engineering lead|"
                      r"machine learning engineer|ml engineer|ai engineer|applied scientist|"
                      r"data engineer|security engineer|fullstack|full[\s-]?stack)\b", re.I)
# Exclude go-to-market / non-engineering titles that can slip through (e.g. "Solutions Architect").
_NONENG_RE = re.compile(r"\b(solutions? architect|\bsales\b|account executive|customer success|recruit|"
                        r"marketing|designer|product manager|program manager|developer advocate|"
                        r"people partner|\btalent\b|go[\s-]?to[\s-]?market|forward deployed)\b", re.I)


def _us_or_remote(loc: str, is_remote: bool = False) -> bool:
    l = (loc or "").lower()
    if _NON_US.search(l) and not _US_STRONG.search(l):   # e.g. "Remote - India"
        return False
    if is_remote:
        return True
    return bool(_US_STRONG.search(l) or "remote" in l or "anywhere" in l)


def fetch_greenhouse(companies, max_per=15):
    """Public Greenhouse board API per company. Apply-yourself leads (no email)."""
    out = []
    for token in companies or []:
        try:
            data = requests.get(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs",
                                headers=HEADERS, timeout=20).json()
        except Exception as e:
            logger.warning("Greenhouse %s failed: %s", token, e)
            continue
        n = 0
        for j in data.get("jobs", []):
            title = j.get("title", "")
            if not _ROLE_RE.search(title) or _JUNIOR_RE.search(title) or _NONENG_RE.search(title):
                continue
            loc = (j.get("location") or {}).get("name", "")
            if not _us_or_remote(loc):
                continue
            url = j.get("absolute_url", "")
            if not url:
                continue
            company = j.get("company_name") or token.replace("-", " ").title()
            it = _lead_item(j.get("id"), title, company, url, f"{title} at {company}. Location: {loc}", "greenhouse")
            it["location"] = loc
            it["posted_at"] = (j.get("updated_at") or j.get("first_published") or "")[:10]
            out.append(it)
            n += 1
            if n >= max_per:
                break
    return out


def fetch_ashby(companies, max_per=15):
    """Public Ashby posting API per company. Apply-yourself leads (no email)."""
    out = []
    for name in companies or []:
        try:
            data = requests.get(f"https://api.ashbyhq.com/posting-api/job-board/{name}",
                                headers=HEADERS, timeout=20).json()
        except Exception as e:
            logger.warning("Ashby %s failed: %s", name, e)
            continue
        if not isinstance(data, dict):
            continue
        n = 0
        for j in data.get("jobs", []):
            title = j.get("title", "")
            if not _ROLE_RE.search(title) or _JUNIOR_RE.search(title) or _NONENG_RE.search(title):
                continue
            loc = j.get("location", "") or ""
            if not _us_or_remote(loc, bool(j.get("isRemote"))):
                continue
            url = j.get("applyUrl") or j.get("jobUrl", "")
            if not url:
                continue
            company = name.replace("-", " ").title()
            snippet = _clean(j.get("descriptionPlain", ""))[:600] or f"{title} at {company}"
            it = _lead_item(j.get("id"), title, company, url, snippet, "ashby")
            it["location"] = loc
            it["posted_at"] = (j.get("publishedAt") or "")[:10]
            out.append(it)
            n += 1
            if n >= max_per:
                break
    return out


def fetch_all(profile: dict):
    merged = {}
    for o in fetch_hn_hiring(profile.get("hn_max_posts", 80), profile.get("require_email", True)):
        merged[o["id"]] = o
    if profile.get("hn_fulltext_enabled", True):
        for o in fetch_hn_fulltext(profile.get("hn_fulltext_days", 60), profile.get("hn_fulltext_max", 60)):
            merged.setdefault(o["id"], o)
    kw = profile.get("expertise_keywords", [])
    src = profile.get("job_boards", {}) or {}
    cap = profile.get("job_board_max", 60)
    if src.get("remoteok"):
        for o in fetch_remoteok(kw, cap):
            merged.setdefault(o["id"], o)
    if src.get("remotive"):
        for o in fetch_remotive(kw, cap):
            merged.setdefault(o["id"], o)
    if src.get("arbeitnow"):
        for o in fetch_arbeitnow(kw, cap):
            merged.setdefault(o["id"], o)
    if src.get("jobicy"):
        for o in fetch_jobicy(kw, cap):
            merged.setdefault(o["id"], o)
    if src.get("workingnomads"):
        for o in fetch_workingnomads(kw, cap):
            merged.setdefault(o["id"], o)
    if src.get("weworkremotely"):
        for o in fetch_weworkremotely(kw, cap):
            merged.setdefault(o["id"], o)
    return list(merged.values())
