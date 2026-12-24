"""End-to-end on the synthetic set: every failure case must be caught, and nothing unsafe auto-approved."""
from docintel.models import Outcome


def _cats(pipe, r):
    return {pipe.policy.finding_cfg(f.code or "")["category"] for f in r.findings}


def test_no_false_approvals(processed):
    pipe, results = processed
    bad = [(gt["doc_id"], gt["scenario"]) for gt, r in results
           if r.decision.outcome == Outcome.AUTO_APPROVE and gt["expected_decision"] != "AUTO_APPROVE"]
    assert bad == []


def test_every_failure_case_is_flagged(processed):
    pipe, results = processed
    missed = [(gt["doc_id"], c) for gt, r in results for c in gt["expected_categories"] if c not in _cats(pipe, r)]
    assert missed == []


def test_exact_duplicates_are_blocked(processed):
    _, results = processed
    for gt, r in results:
        if gt["scenario"] == "duplicate_exact":
            assert r.decision.outcome == Outcome.AUTO_REJECT


def test_high_value_needs_right_approver(processed):
    pipe, results = processed
    for gt, r in results:
        if gt["scenario"] == "high_value":
            assert r.decision.outcome == Outcome.NEEDS_REVIEW
            assert pipe.policy.role_rank(r.decision.required_role) >= pipe.policy.role_rank("ap_manager")


def test_bank_change_escalates_to_controller(processed):
    _, results = processed
    for gt, r in results:
        if gt["scenario"] == "bank_changed":
            assert r.decision.required_role in ("controller", "cfo")


def test_most_clean_invoices_go_straight_through(processed):
    _, results = processed
    clean = [r for gt, r in results if gt["scenario"] == "clean"]
    auto = sum(r.decision.outcome == Outcome.AUTO_APPROVE for r in clean)
    assert auto / len(clean) >= 0.7
