"""In-memory enterprise state, standing in for Entra ID + an entitlement system.

Three things here are not just demo scaffolding:

  AUDIT     append-only, mirrored to disk, and each entry carries the
            compensating action needed to undo it
  CONTACTS  contact history, so a repeat report can invalidate a resolution
            we previously claimed as a success
  BREAKER   an operational circuit breaker - a kill switch and a rate cap that
            bound blast radius independently of the policy gates
"""
import json
import threading
import time
import uuid
from pathlib import Path

TIER_STANDARD = "standard"
TIER_PRIVILEGED = "privileged"

AUDIT_LOG = Path(__file__).parent / "data" / "audit.jsonl"

USERS = {}
AUDIT = []
CONTACTS = []

# Blast-radius controls. These sit outside the policy gates on purpose: a gate
# reasons about one ticket, a breaker reasons about the system as a whole.
BREAKER = {
    "enabled": True,          # False = kill switch pulled, nothing acts autonomously
    "max_per_minute": 10,     # token cap on autonomous actions
    "window_start": 0.0,
    "count": 0,
    "reason": "",
}

# Window in which a second report of the same problem invalidates our fix.
REPEAT_WINDOW_SECONDS = 48 * 3600

_lock = threading.Lock()


def reset(clear_disk=False):
    USERS.clear()
    AUDIT.clear()
    CONTACTS.clear()
    BREAKER.update({"enabled": True, "window_start": 0.0, "count": 0, "reason": ""})
    if clear_disk and AUDIT_LOG.exists():
        AUDIT_LOG.unlink()
    seed = [
        ("priya.n@niq.example",      "Priya Nair",    "Locked", TIER_STANDARD,   "Retail Analytics",   True),
        ("daniel.k@niq.example",     "Daniel Kurian", "Active", TIER_STANDARD,   "Commercial Finance", True),
        ("sana.m@niq.example",       "Sana Mirza",    "Active", TIER_STANDARD,   "BI Engineering",     True),
        ("raghav.admin@niq.example", "Raghav Menon",  "Locked", TIER_PRIVILEGED, "Platform Ops",       True),
        ("meera.s@niq.example",      "Meera Shankar", "Active", TIER_STANDARD,   "Field Operations",   False),
    ]
    for email, name, status, tier, dept, cert_ok in seed:
        USERS[email] = {
            "email": email, "name": name, "status": status, "tier": tier,
            "department": dept, "cert_valid": cert_ok, "groups": [],
            "temp_password_set": False,
        }


# ---------------------------------------------------------------- audit

def audit(action, target, actor, outcome, detail="", sop="", lane="",
          reversible=True, undo=None):
    """Append an audit entry. Never mutates an existing one.

    `undo` is the compensating action that reverses this entry, or None when the
    action has no compensator. Storing it here rather than deriving it later is
    what makes rollback auditable: the record states how to undo itself.
    """
    entry = {
        "id": uuid.uuid4().hex[:12],
        "ts": time.strftime("%H:%M:%S"),
        "epoch": time.time(),
        "action": action, "target": target, "actor": actor, "outcome": outcome,
        "detail": detail, "sop": sop, "lane": lane,
        "reversible": reversible,
        "undo": undo,
        "undone": False,
        "undone_by": None,
    }
    AUDIT.insert(0, entry)
    _append_to_disk(entry)
    return entry


def mark_undone(entry_id, by):
    """Record a rollback as a NEW fact about an existing entry.

    The original outcome is never rewritten - an append-only log that edits
    itself is not append-only. We set the flag and write a separate entry.
    """
    for e in AUDIT:
        if e["id"] == entry_id:
            e["undone"] = True
            e["undone_by"] = by
            _append_to_disk({"id": e["id"], "event": "undone", "by": by, "epoch": time.time()})
            return e
    return None


def find_audit(entry_id):
    for e in AUDIT:
        if e["id"] == entry_id:
            return e
    return None


def _append_to_disk(entry):
    try:
        AUDIT_LOG.parent.mkdir(parents=True, exist_ok=True)
        with AUDIT_LOG.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")
    except Exception:
        pass  # the demo must never die because a log file is unwritable


# ---------------------------------------------------------------- contacts

def record_contact(user_email, category, lane, run_id):
    CONTACTS.append({
        "user": user_email or "unidentified", "category": category,
        "lane": lane, "run_id": run_id, "epoch": time.time(),
    })


def find_repeat(user_email, category):
    """Did we already claim to resolve this exact problem for this person?

    A second report inside the window means the first resolution did not hold.
    Deflection you cannot verify is just deferral, so we treat the earlier
    autonomous resolution as a failure and refuse to act unaided again.
    """
    if not user_email:
        return None
    cutoff = time.time() - REPEAT_WINDOW_SECONDS
    for c in reversed(CONTACTS):
        if (c["user"] == user_email and c["category"] == category
                and c["lane"] == "A" and c["epoch"] >= cutoff):
            return c
    return None


# ---------------------------------------------------------------- breaker

def breaker_status():
    return {
        "enabled": BREAKER["enabled"],
        "reason": BREAKER["reason"],
        "count": BREAKER["count"],
        "max_per_minute": BREAKER["max_per_minute"],
    }


def set_breaker(enabled, reason=""):
    BREAKER["enabled"] = bool(enabled)
    BREAKER["reason"] = reason
    return breaker_status()


def check_breaker():
    """Returns (allowed, reason). Consumes a token when it allows."""
    with _lock:
        if not BREAKER["enabled"]:
            return False, BREAKER["reason"] or "kill switch is pulled - autonomy suspended"

        now = time.time()
        if now - BREAKER["window_start"] >= 60:
            BREAKER["window_start"] = now
            BREAKER["count"] = 0

        if BREAKER["count"] >= BREAKER["max_per_minute"]:
            return False, ("blast-radius cap reached: %d autonomous actions in the last minute"
                           % BREAKER["max_per_minute"])

        BREAKER["count"] += 1
        return True, ""


reset()
