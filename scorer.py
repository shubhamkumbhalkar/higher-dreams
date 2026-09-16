"""Match a hiring post to the candidate and draft a warm, specific outreach email, via kiro-cli.
The draft references the company's product/mission (genuine enthusiasm) and the candidate's
concrete strengths from their resume/bio.
"""
import json
import logging
import re
import subprocess

logger = logging.getLogger(__name__)


def _kiro(prompt: str, timeout: int = 160) -> str:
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


def score_opportunity(profile_summary: str, resume: str, opp: dict, company_context: str = "") -> dict:
    resume_snip = (resume or "")[:1800]
    ctx = f"\nCOMPANY CONTEXT (from their site):\n'''{company_context[:900]}'''\n" if company_context else ""
    prompt = (
        "You are helping a candidate evaluate a job posting and draft a warm, genuine cold outreach email "
        "to the hiring contact. Be honest about fit.\n\n"
        f"CANDIDATE PROFILE (bio):\n{profile_summary}\n\n"
        f"CANDIDATE RESUME (use concrete achievements, numbers, and technologies from here):\n'''{resume_snip}'''\n\n"
        f"JOB POSTING:\n'''{opp.get('text', '')[:1500]}'''\n{ctx}\n"
        "Return ONLY a JSON object (no markdown) with these keys:\n"
        '  "score": integer 0-100 for how well the candidate fits this role,\n'
        '  "match_reasoning": one short sentence on why it fits or not,\n'
        '  "how_to_apply": one short line (email the contact),\n'
        '  "draft_message": a warm, specific cold outreach email. First line must be "Subject: ...". '
        "Then 4 to 6 sentences that: (1) open with GENUINE, SPECIFIC enthusiasm for what this company "
        "builds and where it is heading (name their actual product/mission from the posting or company "
        "context, not generic praise); (2) connect that mission to why the candidate is excited to "
        "contribute; (3) cite one or two CONCRETE strengths from the candidate's resume/bio that match "
        "the role (real projects, scale, technologies, numbers); (4) ask to connect or apply.\n"
        "Tone: authentic and warm, like someone who actually researched the company, not salesy. "
        "Do NOT include a sign-off or signature. Do NOT claim any attachments. Do NOT use em dashes or "
        "en dashes. Subject must be specific and professional (name the role or company); never start it "
        "with 'HN'. NEVER include placeholders, brackets, or fill-in text such as <your metro> or [name]; "
        "write real content or leave it out. Lower the score for poor fits (wrong stack, junior-only, "
        "non-US onsite). JSON only."
    )
    res = _parse_json(_kiro(prompt))
    if not res:
        return {"score": 0, "match_reasoning": "scoring failed", "how_to_apply": "", "draft_message": ""}
    try:
        res["score"] = int(res.get("score", 0))
    except Exception:
        res["score"] = 0
    return res
