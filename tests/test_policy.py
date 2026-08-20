"""Unit tests for the policy layer.

These run with no server, no browser and no network. They exist because the lane
decision is the safety-critical part of this system: if it is wrong, the agent
does something to a real account that nobody authorised.

    pytest -q
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import agent, config, executor, llm, store  # noqa: E402


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def classification(category, confidence, email=""):
    return {"category": category, "confidence": confidence, "user_email": email,
            "summary": "", "missing_fields": []}


def runbook(score_ok=True):
    return {"name": "sop-account-lockout", "title": "SOP-101: Account Lockout",
            "category": "account_lockout", "tf": {}, "len": 1, "text": ""}


def standard_user():
    return {"email": "priya.n@niq.example", "name": "Priya Nair", "status": "Locked",
            "tier": store.TIER_STANDARD, "department": "Retail", "cert_valid": True,
            "groups": [], "temp_password_set": False}


def privileged_user():
    u = standard_user()
    u.update({"email": "raghav.admin@niq.example", "name": "Raghav Menon",
              "tier": store.TIER_PRIVILEGED})
    return u


# Sentinel, so a test can pass user=None to mean "no account was identified"
# without the helper silently substituting a default.
DEFAULT = object()


def lane_for(category="account_lockout", confidence=0.9, sop=DEFAULT, score=0.5,
             user=DEFAULT):
    if sop is DEFAULT:
        sop = runbook()
    if user is DEFAULT:
        user = standard_user()
    return agent.evaluate(classification(category, confidence), sop, score, user)


def gate(result, key):
    return next(g for g in result["gates"] if g["key"] == key)


@pytest.fixture(autouse=True)
def clean_state():
    store.reset()
    yield
    store.reset()


# --------------------------------------------------------------------------
# the happy path
# --------------------------------------------------------------------------

def test_all_gates_pass_gives_lane_a():
    result = lane_for()
    assert result["lane"] == agent.LANE_A
    assert all(g["status"] == "pass" for g in result["gates"])
    assert len(result["gates"]) == 7


# --------------------------------------------------------------------------
# each gate, in isolation
# --------------------------------------------------------------------------

def test_unknown_category_escalates_to_lane_c():
    result = lane_for(category="unknown", confidence=0.1, sop=None, score=0.0)
    assert result["lane"] == agent.LANE_C
    assert gate(result, "understood")["status"] == "fail"


def test_confidence_below_minimum_escalates():
    result = lane_for(confidence=config.CONF_MINIMUM - 0.01, sop=None, score=0.0)
    assert result["lane"] == agent.LANE_C


def test_missing_runbook_escalates():
    result = lane_for(sop=None, score=0.0)
    assert result["lane"] == agent.LANE_C
    assert gate(result, "grounded")["status"] == "fail"


def test_privileged_account_never_autonomous():
    """POLICY-001. The single most important test in this file."""
    result = lane_for(user=privileged_user())
    assert result["lane"] == agent.LANE_B
    assert gate(result, "account")["status"] == "fail"
    assert "privileged" in gate(result, "account")["detail"].lower()


def test_unidentified_account_is_assisted():
    result = lane_for(user=None)
    assert result["lane"] == agent.LANE_B
    assert gate(result, "account")["status"] == "fail"


def test_irreversible_action_is_assisted():
    result = lane_for(category="access_request", confidence=0.95)
    assert result["lane"] == agent.LANE_B
    assert gate(result, "reversible")["status"] == "fail"


def test_action_requiring_approval_is_assisted():
    result = lane_for(category="mfa_reset", confidence=0.95)
    assert result["lane"] == agent.LANE_B
    assert gate(result, "approval")["status"] == "fail"


def test_confidence_below_autonomy_threshold_is_assisted():
    result = lane_for(confidence=config.CONF_AUTONOMOUS - 0.01)
    assert result["lane"] == agent.LANE_B
    assert gate(result, "threshold")["status"] == "fail"


def test_confidence_exactly_at_threshold_passes():
    """Boundary: the gate is >=, not >."""
    result = lane_for(confidence=config.CONF_AUTONOMOUS)
    assert gate(result, "threshold")["status"] == "pass"
    assert result["lane"] == agent.LANE_A


def test_unpromoted_category_is_assisted():
    result = lane_for(category="printing", confidence=0.95)
    assert result["lane"] == agent.LANE_B
    assert gate(result, "promoted")["status"] == "fail"


# --------------------------------------------------------------------------
# structural invariants
# --------------------------------------------------------------------------

def test_lane_c_beats_lane_b():
    """A ticket failing both a C-gate and a B-gate must escalate, not assist."""
    result = lane_for(category="unknown", confidence=0.1, sop=None, score=0.0,
                      user=privileged_user())
    assert result["lane"] == agent.LANE_C


def test_gates_are_never_silently_skipped_on_the_happy_path():
    result = lane_for()
    assert not any(g["status"] == "skip" for g in result["gates"])


def test_unclassified_ticket_marks_action_gates_unevaluated():
    """With no category there is no action, so those gates are not failures."""
    result = lane_for(category="unknown", confidence=0.1, sop=None, score=0.0)
    for key in ("reversible", "approval", "threshold", "promoted"):
        assert gate(result, key)["status"] == "skip"


def test_every_autonomous_category_has_a_reversible_action():
    """Nothing may be promoted to autonomy unless it can be undone."""
    for category in agent.AUTONOMOUS_CATEGORIES:
        spec = agent.ACTIONS[category]
        assert spec["reversible"], category
        assert spec["action"] is not None, category


def test_every_reversible_action_has_a_compensator():
    """agent.ACTIONS and executor.COMPENSATOR must not drift apart."""
    for category, spec in agent.ACTIONS.items():
        if spec["action"] and spec["reversible"]:
            assert spec["action"] in executor.COMPENSATOR, category


def test_every_compensator_is_clickable_in_the_console():
    for action, compensator in executor.COMPENSATOR.items():
        assert action in executor.SELECTOR_FOR
        assert compensator in executor.SELECTOR_FOR


def test_autonomy_is_deny_by_default():
    """Categories are opt-in, never opt-out."""
    assert agent.AUTONOMOUS_CATEGORIES.issubset(set(agent.ACTIONS))
    assert len(agent.AUTONOMOUS_CATEGORIES) < len(agent.ACTIONS)


# --------------------------------------------------------------------------
# operational controls
# --------------------------------------------------------------------------

def test_kill_switch_blocks_autonomy():
    store.set_breaker(False, "operator stopped it")
    allowed, why = store.check_breaker()
    assert not allowed
    assert "kill switch" in why or "stopped" in why


def test_rate_cap_trips_after_the_limit():
    store.BREAKER["max_per_minute"] = 3
    assert all(store.check_breaker()[0] for _ in range(3))
    allowed, why = store.check_breaker()
    assert not allowed
    assert "blast-radius" in why


def test_repeat_contact_is_detected():
    store.record_contact("priya.n@niq.example", "account_lockout", "A", "run1")
    assert store.find_repeat("priya.n@niq.example", "account_lockout") is not None


def test_repeat_contact_only_counts_autonomous_resolutions():
    """If a human handled it, a second report is not evidence we were wrong."""
    store.record_contact("priya.n@niq.example", "account_lockout", "B", "run1")
    assert store.find_repeat("priya.n@niq.example", "account_lockout") is None


def test_repeat_contact_is_scoped_to_user_and_category():
    store.record_contact("priya.n@niq.example", "account_lockout", "A", "run1")
    assert store.find_repeat("daniel.k@niq.example", "account_lockout") is None
    assert store.find_repeat("priya.n@niq.example", "vpn_cert") is None


# --------------------------------------------------------------------------
# audit
# --------------------------------------------------------------------------

def test_audit_is_append_only_on_rollback():
    entry = store.audit(action="unlock", target="priya.n@niq.example", actor="agent",
                        outcome="success", undo="lock")
    store.mark_undone(entry["id"], "operator")
    again = store.find_audit(entry["id"])
    assert again["outcome"] == "success", "original outcome must not be rewritten"
    assert again["undone"] is True
    assert again["undone_by"] == "operator"


def test_audit_entries_carry_their_compensator():
    entry = store.audit(action="unlock", target="x@y.example", actor="agent",
                        outcome="success", undo="lock")
    assert entry["undo"] == "lock"
    assert entry["id"]


# --------------------------------------------------------------------------
# classifier behaviour the gates depend on
# --------------------------------------------------------------------------

def test_ambiguous_ticket_does_not_reach_autonomy():
    result = llm._offline_classify("my password expired and now I am locked out")
    assert result["confidence"] < config.CONF_AUTONOMOUS


def test_out_of_scope_ticket_is_unknown():
    result = llm._offline_classify(
        "My Tableau extract keeps failing overnight with a schema drift error")
    assert result["category"] == "unknown"


def test_confidence_is_always_a_probability():
    for text in ["account is locked", "vpn certificate expired", "asdfgh qwerty",
                 "I need access to the finance share and my password expired"]:
        conf = llm._offline_classify(text)["confidence"]
        assert 0.0 <= conf <= 1.0
