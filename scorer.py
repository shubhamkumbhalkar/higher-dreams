"""Match a hiring post to the candidate and draft a cold outreach email, via local kiro-cli."""
import json
import logging
import re
import subprocess

logger = logging.getLogger(__name__)


def _kiro(prompt: str, timeout: int = 150) -> str:
    try:
        r = subprocess.run(["kiro-cli", "chat", prompt, "--legacy-ui", "--trust-tools=", "--agent", "gpu-minimal"],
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


def score_opportunity(profile_summary: str, resume: str, opp: dict) -> dict:
    prompt = (
        "You are helping a candidate evaluate a job posting and draft a brief cold outreach email "
        "to the hiring contact. Be honest about fit.\n\n"
        f"CANDIDATE PROFILE:\n{profile_summary}\n\n"
        f"JOB POSTING (from Hacker News Who-is-Hiring):\n'''{opp.get('text', '')[:1500]}'''\n\n"
        "Return ONLY a JSON object (no markdown) with these keys:\n"
        '  "score": integer 0-100 for how well the candidate fits this role,\n'
        '  "match_reasoning": one short sentence on why it fits or not,\n'
        '  "how_to_apply": one short line (email the contact, or the apply link),\n'
        '  "draft_message": a short cold outreach email. First line must be "Subject: ...". '
        "Then 3 to 5 sentences: express interest in the specific role, reference one or two concrete "
        "strengths from the candidate profile that match the posting, and ask to connect or apply. "
        "Do NOT include a sign-off or signature. Do NOT claim any attachments. Do NOT use em dashes or en dashes. "
        "The subject must be specific and professional (name the role or company); do NOT start it with 'HN'. "
        "NEVER include placeholders, brackets, or fill-in text such as <your metro>, [name], or {role}; "
        "write the actual content, or leave it out entirely.\n"
        "Lower the score for poor fits (wrong stack, junior-only, non-US-only onsite). JSON only."
    )
    res = _parse_json(_kiro(prompt))
    if not res:
        return {"score": 0, "match_reasoning": "scoring failed", "how_to_apply": "", "draft_message": ""}
    try:
        res["score"] = int(res.get("score", 0))
    except Exception:
        res["score"] = 0
    return res
