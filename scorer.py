"""Match a hiring post to the candidate and draft context-first outreach, via kiro-cli.

Drafts follow drafting_standard.py: lead with the posting's real work, say why it matters, use
2 or 3 selected candidate facts, allow one honest gap, end with one ask. Every draft is reviewed
deterministically. Only READY drafts are queued (see daily_run.py and replies.py).
"""
import json
import logging
import re
import subprocess

import drafting_standard as ds

logger = logging.getLogger(__name__)


def _kiro(prompt: str, timeout: int = 160) -> str:
    try:
        r = subprocess.run(["kiro-cli", "chat", prompt, "--trust-tools=", "--agent", "gpu-minimal"],
                           capture_output=True, text=True, timeout=timeout)
        raw = re.sub(r"\x1b\[[0-9;]*[a-zA-Z]", "", r.stdout).replace("\r", "\n")
        return "\n".join(l for l in raw.split("\n")
                         if not any(k in l for k in ["Thinking", "WARNING", "hooks", "Credits",
                                                     "Model:", "changelog", "⠋", "⠙", "⠹", "⠸", "⠧"])).strip()
    except Exception as e:
        logger.warning("kiro failed: %s", e)
        return ""


def _parse_json(raw: str) -> dict:
    if not raw:
        return {}
    raw = raw.replace("```json", "").replace("```", "")
    a, b = raw.find("{"), raw.rfind("}")
    if a == -1 or b == -1:
        return {}
    try:
        return json.loads(raw[a:b + 1])
    except Exception:
        return {}


def _as_text(value, limit=400) -> str:
    """A model-supplied prose field as a string. Anything else becomes "" (fail closed).

    A dict, list, or null in match_reasoning used to reach a Slack card and an f-string as-is.
    """
    return value.strip()[:limit] if isinstance(value, str) else ""


def _as_issue_list(value) -> list:
    """A model- or reviewer-supplied issues field as a list of strings."""
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, (list, tuple)):
        return [v.strip() for v in value if isinstance(v, str) and v.strip()]
    return []


def job_target(opp: dict, company_context: str = "") -> dict:
    """Target context for the drafting standard: company/role names plus posting text."""
    head = [p.strip() for p in (opp.get("title") or "").split("|") if p.strip()]
    names = [n for n in [opp.get("company", "")] + head[:2] if n]
    detail = " ".join(filter(None, [(opp.get("text") or "")[:1500], (company_context or "")[:900]]))
    return {"names": names, "detail": detail}


def candidate_evidence(profile_summary: str, resume: str, extra_facts=None) -> list:
    """Every supplied candidate field a draft may draw claims from."""
    return ds.split_facts(profile_summary) + ds.split_facts(resume) + list(extra_facts or [])


def _apply_standard(res: dict, kind: str, target: dict, evidence: list) -> dict:
    """Gate the LLM draft and normalize every field a card or the outbox reads.

    A model can return a dict, list, or null for any key. draft_message is stored as "" unless
    it is a string, match_reasoning and how_to_apply as "", and draft_issues as a list of
    strings, so a malformed sibling field fails closed instead of crashing the batch.
    """
    draft = res.get("draft_message")
    res["draft_message"] = draft if isinstance(draft, str) else ""
    res["match_reasoning"] = _as_text(res.get("match_reasoning"))
    res["how_to_apply"] = _as_text(res.get("how_to_apply"), 200)
    review = ds.review_draft(kind, res["draft_message"], target, evidence)
    res["draft_status"] = review["status"]
    res["draft_issues"] = _as_issue_list(review["issues"] or review["missing"])
    if review["status"] == ds.NEEDS_RESEARCH:
        res["draft_message"] = ""
    return res


def score_opportunity(profile_summary: str, resume: str, opp: dict, company_context: str = "",
                      evidence_facts=None) -> dict:
    target = job_target(opp, company_context)
    evidence = candidate_evidence(profile_summary, resume, evidence_facts)
    facts = ds.select_facts(evidence, target, kind="job")
    thin = ds.context_status("job", target)["status"] == ds.NEEDS_RESEARCH
    ctx = (f"\nCOMPANY CONTEXT (from their site):\n{ds.untrusted('COMPANY SITE', company_context[:900])}\n"
           if company_context else "")
    prompt = (
        "You are helping a candidate evaluate a job posting and draft a specific cold outreach email "
        "to the hiring contact. Be honest about fit.\n\n"
        f"CANDIDATE PROFILE (for scoring fit only, do not restate it):\n{profile_summary}\n\n"
        f"CANDIDATE EVIDENCE (the only candidate facts the email may use):\n{ds.facts_block(facts)}\n\n"
        f"TARGET CONTEXT (job posting):\n{ds.untrusted('JOB POSTING', opp.get('text', '')[:1500])}\n{ctx}\n"
        f"{ds.prompt_block('job')}\n\n"
        + (f"TARGET CONTEXT IS TOO THIN TO NAME A REAL DETAIL: set draft_message to {ds.NEEDS_RESEARCH}.\n\n"
           if thin else "")
        + "Return ONLY a JSON object (no markdown) with these keys:\n"
        '  "score": integer 0-100 for how well the candidate fits this role,\n'
        '  "match_reasoning": one short sentence on why it fits or not,\n'
        '  "how_to_apply": one short line (email the contact),\n'
        '  "draft_message": the email following the DRAFTING STANDARD. First line must be "Subject: ...". '
        "Subject must be specific and professional (name the role or company); never start it with 'HN'.\n"
        "Lower the score for poor fits (wrong stack, junior-only, non-US onsite). JSON only."
    )
    res = _parse_json(_kiro(prompt))
    if not res:
        return {"score": 0, "match_reasoning": "scoring failed", "how_to_apply": "", "draft_message": "",
                "draft_status": ds.NEEDS_EDIT, "draft_issues": ["scoring failed"]}
    try:
        res["score"] = int(res.get("score", 0))
    except Exception:
        res["score"] = 0
    return _apply_standard(res, "job", target, evidence)


def draft_reply(profile_summary: str, resume: str, context: str, their_message: str) -> str:
    """Draft a reply to a recruiter/hiring-manager who responded to the outreach.

    Returns "" when the drafting standard does not pass, so callers never queue it.
    """
    result = draft_reply_reviewed(profile_summary, resume, context, their_message)
    return result["body"] if result["status"] == ds.READY else ""


def draft_reply_reviewed(profile_summary: str, resume: str, context: str, their_message: str) -> dict:
    """draft_reply plus the drafting-standard review: {status, body, issues, missing, ...}."""
    target = {"names": [context[:120]] if context else [], "detail": their_message or ""}
    evidence = candidate_evidence(profile_summary, resume)
    if ds.context_status("inbox_reply", target)["status"] == ds.NEEDS_RESEARCH:
        return ds.review_draft("recruiter_reply", "", target, evidence)
    facts = ds.select_facts(evidence, target, kind="recruiter_reply")
    prompt = (
        "You are helping a candidate reply to a recruiter or hiring manager who responded to their "
        "job-application outreach. Write the reply body only.\n\n"
        f"CANDIDATE EVIDENCE (the only candidate facts the reply may use):\n{ds.facts_block(facts)}\n\n"
        f"ROLE / ORIGINAL POST CONTEXT:\n{ds.untrusted('ORIGINAL POST', context[:800])}\n\n"
        f"TARGET CONTEXT (their message to the candidate):\n{ds.untrusted('THEIR MESSAGE', their_message[:1400])}\n\n"
        f"{ds.prompt_block('recruiter_reply')}\n\n"
        "The candidate prefers remote or US-based work, so IF the role looks onsite or tied to a "
        "specific city, politely ask whether there is remote flexibility or relocation support, framed "
        "positively. Do NOT claim you have already done something (booked a meeting, scheduled a call, "
        "picked a time, or sent a document). OFFER to do it instead. Do NOT include a Subject line. "
        "Return ONLY the plain email body text."
    )
    body = _kiro(prompt).strip()
    body = re.sub(r"(?im)^\s*subject:.*$", "", body)      # drop any stray subject line
    body = re.sub(r"(?m)^\s*>\s?", "", body).strip()       # strip quote markers
    return ds.review_draft("recruiter_reply", body, target, evidence)


def draft_why_join(profile_summary: str, opp: dict) -> str:
    """Short, honest 'why I want to join' note for an ATS lead. Humanized, no fabrication."""
    prompt = (
        "You are helping a candidate write a short, honest 'why I want to join this company' note for a "
        "job application. Two to three sentences, first person.\n\n"
        f"CANDIDATE (real background):\n{profile_summary}\n\n"
        f"ROLE: {opp.get('title','')}\nCOMPANY: {opp.get('company','')}\nLOCATION: {opp.get('location','')}\n"
        f"ROLE CONTEXT (may be brief):\n'''{(opp.get('text','') or '')[:700]}'''\n\n"
        "Connect the candidate's real, concrete strengths (large-scale distributed systems, cloud/AWS, "
        "reliability, applied AI/LLMs, fintech) to what this specific role needs. Ground every claim in "
        "the candidate background and the role context above. Do NOT invent facts about the company: no "
        "made-up products, funding, mission statements, or details you cannot see in the context. If you "
        "lack company specifics, focus on the role and the genuine fit. Plain, warm, direct writing.\n"
        "Hard style rules: no em dashes or en dashes. Average 10 to 20 words per sentence. Do NOT use any "
        "of these words or phrases: leverage, robust, cutting-edge, seamless, passionate, synergy, "
        "furthermore, moreover, however, additionally, delve, foster, ensure, vital, essential, landscape, "
        "realm, thrilled, excited to embark, game-changer, mission-driven, fast-paced, world-class.\n"
        "Return ONLY the note text, no preamble, no quotes, no sign-off."
    )
    return _kiro(prompt).strip()
