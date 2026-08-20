"""Triage, policy gates and action planning.

The lane decision is the pitch. It is deliberately plain, auditable code rather
than something the model decides for itself - you cannot put a prompt in front
of a security reviewer and call it a control.

In authorization terms this module is the Policy Decision Point: it consumes the
model's proposal as one input among several and returns a decision. executor.py
is the Policy Enforcement Point. The model is never the authority.
"""
from . import config, retrieval, store

LANE_A, LANE_B, LANE_C = "A", "B", "C"

# Categories promoted to autonomous operation after clearing shadow mode.
# Deny-by-default: a category is assisted until it has earned autonomy on real
# ticket history, never the other way round. Emptying this set puts the whole
# system back into assisted mode with one edit.
AUTONOMOUS_CATEGORIES = {"account_lockout", "password_reset", "vpn_cert"}

# The action catalogue: typed, allowlisted, each entry carrying its own policy.
# "reversible" means a compensating action exists that genuinely undoes it.
ACTIONS = {
    "account_lockout":    {"action": "unlock",         "label": "Unlock account",
                           "undo": "re-lock the account",
                           "reversible": True,  "needs_approval": False},
    "password_reset":     {"action": "reset_password", "label": "Issue temporary password",
                           "undo": "invalidate the temporary password",
                           "reversible": True,  "needs_approval": False},
    "vpn_cert":           {"action": "reissue_cert",   "label": "Reissue device certificate",
                           "undo": "revoke the reissued certificate",
                           "reversible": True,  "needs_approval": False},
    "access_request":     {"action": "add_group",      "label": "Grant entitlement group",
                           "undo": "removal does not un-see the data",
                           "reversible": False, "needs_approval": True},
    "mfa_reset":          {"action": None,             "label": "Revoke and re-enrol MFA",
                           "undo": "re-enrolment is user-visible friction",
                           "reversible": True,  "needs_approval": True},
    "software_install":   {"action": None,             "label": "Push licensed package",
                           "undo": "uninstall the package",
                           "reversible": True,  "needs_approval": False},
    "mail_sync":          {"action": None,             "label": "Rebuild mail profile",
                           "undo": "restore the previous profile",
                           "reversible": True,  "needs_approval": True},
    "printing":           {"action": None,             "label": "Reinstall print queue",
                           "undo": "remove the print queue",
                           "reversible": True,  "needs_approval": False},
    "device_performance": {"action": None,             "label": "Collect diagnostics",
                           "undo": "read-only, nothing to undo",
                           "reversible": True,  "needs_approval": True},
}

# Retrieval score below which we treat the corpus as having no answer at all.
RUNBOOK_MIN = 0.20
# Score at which a runbook rescues an unclassified ticket into assisted handling.
RUNBOOK_RESCUE = 0.35


def resolve_user(email, ticket_text):
    if email and email in store.USERS:
        return store.USERS[email]
    low = ticket_text.lower()
    for address, user in store.USERS.items():
        if address.split("@")[0].lower() in low or user["name"].lower() in low:
            return user
    return None


def retrieve(text):
    return retrieval.search(text)


def evaluate(classification, sop, sop_score, user):
    """Run every policy gate and return the full evaluation.

    Returns {gates, lane, reason, spec}. Gates are evaluated independently so the
    interface can show which specific control stopped a ticket, rather than only
    the first failure. The lane is the strictest outcome across all of them.
    """
    category = classification["category"]
    confidence = float(classification["confidence"])
    spec = ACTIONS.get(category)
    gates = []

    # ---- Gate 1: do we understand the ticket at all? -----------------------
    understood = category != "unknown" and confidence >= config.CONF_MINIMUM
    rescued = (not understood) and sop is not None and sop_score >= RUNBOOK_RESCUE
    if understood:
        detail = "classified as %s at %.2f confidence" % (category.replace("_", " "), confidence)
    elif rescued:
        detail = "category unclear, but an approved runbook now matches - assisted, not escalated"
    else:
        detail = "no category reached the %.2f minimum" % config.CONF_MINIMUM
    gates.append({"key": "understood", "label": "Ticket understood",
                  "control": "Intent classification above minimum confidence",
                  "status": "pass" if understood else "fail",
                  "falls_to": LANE_B if rescued else LANE_C, "detail": detail})

    # ---- Gate 2: is there a runbook covering it? ---------------------------
    grounded = sop is not None and sop_score >= RUNBOOK_MIN
    gates.append({"key": "grounded", "label": "Runbook found",
                  "control": "Retrieval grounding threshold - abstain rather than improvise",
                  "status": "pass" if grounded else "fail",
                  "falls_to": LANE_C,
                  "detail": ("%s (score %.2f)" % (sop["title"][:52], sop_score)) if grounded
                            else "nothing in the corpus covers this"})

    # ---- Gate 3: is the account known and ordinary? -----------------------
    if user is None:
        status, detail = "fail", "affected account could not be identified"
    elif user["tier"] == store.TIER_PRIVILEGED:
        status, detail = "fail", "POLICY-001: %s is a privileged-tier account" % user["name"]
    else:
        status, detail = "pass", "%s, standard tier" % user["name"]
    gates.append({"key": "account", "label": "Account known and ordinary",
                  "control": "Identity resolution, then privilege-tier check, deny-by-default",
                  "status": status, "falls_to": LANE_B, "detail": detail})

    # Gates 4-7 reason about a specific action. With no category there is no
    # action to reason about, so they are not evaluated rather than failed.
    actionable = spec is not None and spec["action"] is not None

    def unreachable(key, label, control):
        gates.append({"key": key, "label": label, "control": control,
                      "status": "skip", "falls_to": LANE_B,
                      "detail": "not evaluated - no known action for this ticket"})

    if not understood or spec is None:
        unreachable("reversible", "Action reversible",
                    "A compensating transaction must exist for the action")
        unreachable("approval", "No approver required",
                    "Separation of duties - requester and approver are never the same")
        unreachable("threshold", "Above autonomy threshold",
                    "Confidence at or above the autonomy operating point")
        unreachable("promoted", "Category cleared shadow mode",
                    "Promoted one category at a time on measured agreement")
    else:
        # ---- Gate 4: can the action be undone? ----------------------------
        gates.append({"key": "reversible", "label": "Action reversible",
                      "control": "A compensating transaction must exist for the action",
                      "status": "pass" if (actionable and spec["reversible"]) else "fail",
                      "falls_to": LANE_B,
                      "detail": ("undo: " + spec["undo"]) if spec["reversible"]
                                else "not truly reversible - " + spec["undo"]})

        # ---- Gate 5: does policy demand an approver? ----------------------
        gates.append({"key": "approval", "label": "No approver required",
                      "control": "Separation of duties - requester and approver are never the same",
                      "status": "fail" if spec["needs_approval"] else "pass",
                      "falls_to": LANE_B,
                      "detail": "policy requires a named approver for this action"
                                if spec["needs_approval"] else "no approver mandated by policy"})

        # ---- Gate 6: confident enough to act unaided? ---------------------
        gates.append({"key": "threshold", "label": "Above autonomy threshold",
                      "control": "Confidence at or above the autonomy operating point",
                      "status": "pass" if confidence >= config.CONF_AUTONOMOUS else "fail",
                      "falls_to": LANE_B,
                      "detail": "%.2f against a threshold of %.2f" % (confidence, config.CONF_AUTONOMOUS)})

        # ---- Gate 7: has the category earned autonomy? --------------------
        promoted = category in AUTONOMOUS_CATEGORIES
        gates.append({"key": "promoted", "label": "Category cleared shadow mode",
                      "control": "Promoted one category at a time on measured agreement",
                      "status": "pass" if promoted else "fail",
                      "falls_to": LANE_B,
                      "detail": "autonomy enabled for this category" if promoted
                                else "autonomy not yet enabled for this category"})

        # An action with no executor cannot be Lane A however well it scores.
        if not actionable:
            gates[-4]["status"] = "fail"
            gates[-4]["detail"] = "no automated action exists for this category yet"

    # ---- resolve the lane: strictest failure wins --------------------------
    failed = [g for g in gates if g["status"] == "fail"]
    if any(g["falls_to"] == LANE_C for g in failed):
        lane = LANE_C
    elif failed:
        lane = LANE_B
    else:
        lane = LANE_A

    if lane == LANE_A:
        reason = "all seven gates passed"
    else:
        blocking = next(g for g in failed if g["falls_to"] == lane)
        reason = "%s: %s" % (blocking["label"].lower(), blocking["detail"])

    return {"gates": gates, "lane": lane, "reason": reason, "spec": spec}


def decide(classification, sop, sop_score, user):
    """Backwards-compatible view of evaluate()."""
    result = evaluate(classification, sop, sop_score, user)
    return {"lane": result["lane"], "spec": result["spec"], "reason": result["reason"]}
