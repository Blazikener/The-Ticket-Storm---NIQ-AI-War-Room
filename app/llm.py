"""Ticket classification.

Two interchangeable backends behind one interface:

  live     - any OpenAI-compatible chat endpoint (OpenAI, Groq, Ollama, vLLM)
  offline  - a deterministic weighted-signal classifier, no network at all

Offline mode is deliberate, not a stub. A demo that dies because venue wifi
dropped or a rate limit hit is a demo that scores zero, so the same pipeline
runs either way and the UI always states which backend produced the answer.
"""
import json
import re

import httpx

from . import config

CATEGORIES = [
    "account_lockout", "password_reset", "mfa_reset", "vpn_cert",
    "access_request", "software_install", "mail_sync", "printing",
    "device_performance", "unknown",
]

SYSTEM = """You triage IT service desk tickets for a large enterprise.
Return STRICT JSON only, no prose, with exactly these keys:
  category        one of: {cats}
  confidence      float 0..1, your calibrated probability that the category is correct
  user_email      the affected user's email if present in the ticket, else ""
  summary         one short sentence, neutral tone
  missing_fields  array of strings naming information a technician would still need

Be honest with confidence. If the ticket does not clearly fit a category, return
"unknown" with a low confidence. Do not guess in order to appear useful.""".replace(
    "{cats}", ", ".join(CATEGORIES)
)


# --------------------------------------------------------------------------
# Offline backend
# --------------------------------------------------------------------------
# Weighted signals per category. The weight reflects how diagnostic a phrase is:
# "account is locked" is decisive, the bare word "password" is not.

_SIGNALS = {
    "account_lockout": [
        (r"account is locked|locked out|lock(ed)? out of my account", 3.0),
        (r"can'?t (log|sign) ?in|cannot (log|sign) ?in|unable to (log|sign) ?in", 2.0),
        (r"unlock", 2.0),
        (r"too many attempts|failed attempts", 1.5),
    ],
    "password_reset": [
        (r"reset my password|password reset|need a new password", 3.0),
        (r"password (has )?expired|expired password", 2.5),
        (r"forgot my password", 2.5),
        (r"password", 0.6),
    ],
    "mfa_reset": [
        (r"\bmfa\b|multi.?factor|two.?factor|\b2fa\b", 3.0),
        (r"authenticator", 2.5),
        (r"(lost|new|replaced) (my )?phone", 2.0),
        (r"verification code|no prompt", 1.5),
    ],
    "vpn_cert": [
        (r"\bvpn\b", 2.5),
        (r"certificate (has )?expired|cert (has )?expired|expired certificate", 3.0),
        (r"can'?t connect|won'?t connect|stopped connecting|remote access", 1.5),
        (r"anyconnect|globalprotect", 2.0),
    ],
    "access_request": [
        (r"need access to|request access|grant me access", 3.0),
        (r"permission denied|access denied|no permission", 2.0),
        (r"add me to|shared? (drive|folder)|file share|reporting share", 1.4),
        (r"entitlement|security group", 2.0),
    ],
    "software_install": [
        (r"\binstall(ed|ation)?\b", 2.0),
        (r"licen[sc]e", 2.0),
        (r"software request", 2.5),
    ],
    "mail_sync": [
        (r"outlook|mailbox|inbox", 2.0),
        (r"emails? (are )?not (coming|syncing|arriving)|not receiving email", 3.0),
        (r"calendar (is )?(not|out of)", 2.0),
        (r"stuck on updating", 2.0),
    ],
    "printing": [
        (r"\bprint(er|ers|ing)?\b", 2.5),
        (r"print queue|spooler", 2.5),
        (r"can'?t print|won'?t print|wont print", 3.0),
    ],
    "device_performance": [
        (r"(laptop|machine|computer) is (very |really )?slow|running slow", 3.0),
        (r"freezing|hangs|unresponsive", 2.0),
        (r"overheat|fan is loud", 1.5),
    ],
}

# Prior mass reserved for "none of these". Without it, a single weak keyword
# would score 1.0 confidence, which is exactly the dishonesty we are avoiding.
_UNKNOWN_PRIOR = 1.4

# Below this share of total evidence we decline to name a category at all.
_MIN_SHARE = 0.34

_EMAIL = re.compile(r"[\w.\-]+@[\w.\-]+")


def _score_categories(text):
    """Total weighted evidence per category. Never returns zero-score entries."""
    low = text.lower()
    scores = {}
    for cat, patterns in _SIGNALS.items():
        total = 0.0
        for pattern, weight in patterns:
            if re.search(pattern, low):
                total += weight
        if total > 0:
            scores[cat] = total
    return scores


def _offline_classify(text):
    """Deterministic classifier with a graded confidence.

    Confidence is the top category's share of all evidence, including the
    unknown prior. One decisive match scores high. Two categories firing
    together pull each other down - which is what we want, because an
    ambiguous ticket must not be resolved autonomously.
    """
    found = _EMAIL.search(text)
    email = found.group(0) if found else ""
    summary = text.strip()[:140]

    scores = _score_categories(text)
    if not scores:
        return {"category": "unknown", "confidence": 0.15, "user_email": email,
                "summary": summary, "missing_fields": []}

    top_cat, top_score = max(scores.items(), key=lambda kv: kv[1])
    confidence = top_score / (sum(scores.values()) + _UNKNOWN_PRIOR)

    if confidence < _MIN_SHARE:
        return {"category": "unknown", "confidence": round(confidence, 2), "user_email": email,
                "summary": summary, "missing_fields": []}

    return {"category": top_cat, "confidence": round(min(confidence, 0.97), 2),
            "user_email": email, "summary": summary, "missing_fields": []}


# --------------------------------------------------------------------------
# Public interface
# --------------------------------------------------------------------------

async def classify(text):
    """Returns (result, tokens_in, tokens_out, backend_name)."""
    if not config.LIVE_LLM:
        return _offline_classify(text), max(1, len(text) // 4), 40, "offline"

    payload = {
        "model": config.LLM_MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": text},
        ],
        "temperature": 0,
        "response_format": {"type": "json_object"},
    }
    try:
        async with httpx.AsyncClient(timeout=25) as client:
            response = await client.post(
                config.LLM_BASE_URL + "/chat/completions",
                headers={"Authorization": "Bearer " + config.LLM_API_KEY},
                json=payload,
            )
            response.raise_for_status()
            data = response.json()

        result = json.loads(data["choices"][0]["message"]["content"])
        usage = data.get("usage", {})

        result.setdefault("category", "unknown")
        result.setdefault("confidence", 0.3)
        result.setdefault("user_email", "")
        result.setdefault("summary", text[:140])
        result.setdefault("missing_fields", [])
        result["confidence"] = float(result["confidence"])
        if result["category"] not in CATEGORIES:
            result["category"] = "unknown"

        return (result,
                int(usage.get("prompt_tokens", 0)),
                int(usage.get("completion_tokens", 0)),
                "live")
    except Exception:
        # Degrade, never crash. Every downstream policy gate still applies.
        return _offline_classify(text), max(1, len(text) // 4), 40, "offline-fallback"


async def draft_sop(text, category):
    """The flywheel: an escalation with no matching runbook drafts the missing one."""
    label = category.replace("_", " ").title() if category != "unknown" else "Unclassified issue"
    title = "SOP-DRAFT: " + label

    fallback = """# {title}
Category: {category}

## Symptoms
{symptoms}

## Draft resolution (written by the agent, pending human approval)
1. Reproduce the failure and capture the exact error text.
2. Identify the team that owns the affected system.
3. Record the working fix here so the next occurrence is answerable.

## Reversibility
Unknown until a human confirms the resolution.

## Autonomy
None. Not eligible until a human approves this runbook and the category
clears shadow mode.
""".format(title=title, category=category, symptoms=text.strip()[:400])

    if not config.LIVE_LLM:
        return fallback, 0, 0

    payload = {
        "model": config.LLM_MODEL,
        "messages": [
            {"role": "system", "content":
                "Write a short IT runbook in markdown for the issue described. "
                "Use these sections: Symptoms, Cause, Resolution as numbered steps, "
                "Reversibility, Autonomy. Be concrete. Do not invent internal system names."},
            {"role": "user", "content": text},
        ],
        "temperature": 0.2,
    }
    try:
        async with httpx.AsyncClient(timeout=25) as client:
            response = await client.post(
                config.LLM_BASE_URL + "/chat/completions",
                headers={"Authorization": "Bearer " + config.LLM_API_KEY},
                json=payload,
            )
            response.raise_for_status()
            data = response.json()
        usage = data.get("usage", {})
        body = data["choices"][0]["message"]["content"]
        return ("# {0}\nCategory: {1}\n\n{2}".format(title, category, body),
                int(usage.get("prompt_tokens", 0)),
                int(usage.get("completion_tokens", 0)))
    except Exception:
        return fallback, 0, 0
