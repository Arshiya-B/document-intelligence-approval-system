"""Approval policy: failed checks + amount -> outcome and required approver. No model input here.

How the approver is chosen (all thresholds in config/policy.yaml):
  1. Amount band. The invoice total picks a row of approval.matrix:
       total <   5,000  -> ap_clerk,   1 approval
       total <  25,000  -> ap_manager, 1 approval
       total < 100,000  -> controller, 2 approvals
       otherwise        -> cfo,        2 approvals
     If the total cannot be read, the controller row is used: an unknown amount could be any size.
  2. Escalation. Some findings carry a min_role (bank account changed -> controller, unknown vendor ->
     ap_manager, crypto payment -> controller...). The required role is the highest of the band role and
     every min_role. Escalation raises the level, never the number of approvals.
  3. Approvers at or above the required role may approve (clerk < manager < controller < cfo). When 2
     approvals are needed they must come from two different people.
"""
from __future__ import annotations

from decimal import Decimal

from docintel.config import Policy
from docintel.models import CheckResult, Decision, NormalizedInvoice, Outcome


def _fmt(x) -> str:
    return "∞" if float(x) == float("inf") else f"${float(x):,.0f}"


def approval_row(total: Decimal | None, policy: Policy) -> tuple[dict, str]:
    matrix = policy["approval"]["matrix"]
    if total is None:
        row = next(r for r in matrix if r["role"] == "controller")
        return row, (f"Amount band: total could not be read, so the {row['role']} band is used "
                     f"({row['approvals']} approval(s)); an unreadable amount could be any size")
    lower = 0.0
    for row in matrix:
        if float(total) < float(row["max_total"]):  # bands are [prev, max_total), same as auto_approve_limit
            return row, (f"Amount band: total ${float(total):,.2f} is in [{_fmt(lower)}, {_fmt(row['max_total'])}) "
                         f"-> {row['role']}, {row['approvals']} approval(s)")
        lower = row["max_total"]
    row = matrix[-1]
    return row, f"Amount band: total ${float(total):,.2f} -> {row['role']}, {row['approvals']} approval(s)"


def decide(checks: list[CheckResult], norm: NormalizedInvoice, policy: Policy) -> Decision:
    findings = [c for c in checks if not c.passed]
    limit = Decimal(str(policy["approval"]["auto_approve_limit"]))
    row, band_text = approval_row(norm.total, policy)
    role = row["role"]
    basis = [band_text]
    reasons, fired = [], []
    reject = False
    for f in findings:
        cfg = policy.finding_cfg(f.code or "")
        fired.append(f.rule_id)
        if cfg.get("action") == "reject":
            reject = True
        min_role = cfg.get("min_role")
        if min_role:
            if policy.role_rank(min_role) > policy.role_rank(role):
                basis.append(f"Escalation: {f.code} requires at least {min_role} -> raised from {role} to {min_role}")
                role = min_role
            else:
                basis.append(f"Escalation: {f.code} requires at least {min_role} (already met by {role})")
        reasons.append(f"{f.rule_id} {f.code}: {f.message}")

    if reject:
        outcome = Outcome.AUTO_REJECT
    elif findings:
        outcome = Outcome.NEEDS_REVIEW
    elif norm.total is None:
        outcome = Outcome.NEEDS_REVIEW
        fired.append("R-POL-02")
        reasons.append("R-POL-02: invoice total unknown, approval level cannot be determined automatically")
    elif norm.total >= limit:
        outcome = Outcome.NEEDS_REVIEW
        fired.append("R-POL-01")
        reasons.append(f"R-POL-01 HIGH_VALUE: total {norm.total} >= auto-approve limit {limit}; "
                       f"requires {row['approvals']} x {row['role']}")
    else:
        outcome = Outcome.AUTO_APPROVE
        reasons.append(f"R-POL-00: all {len(checks)} checks passed and total {norm.total} < {limit}")

    approvals = 0 if outcome == Outcome.AUTO_APPROVE else max(1, int(row["approvals"]))
    ranks = " < ".join(sorted(policy["approval"]["role_rank"], key=policy.role_rank))
    if outcome == Outcome.AUTO_APPROVE:
        basis = [f"No approver needed: every check passed and total {norm.total} is below the auto-approve "
                 f"limit {limit}"]
    else:
        basis.append(f"Result: {approvals} approval(s) from {role} or above ({ranks})"
                     + ("; the two approvals must be from different people" if approvals > 1 else ""))
        if outcome == Outcome.AUTO_REJECT:
            basis.append("Payment is blocked; a reviewer at this level may confirm the rejection or override it "
                         "with a written reason")
    return Decision(outcome=outcome, reasons=reasons, required_role=role, approvals_required=approvals,
                    approval_basis=basis, fired_rules=fired, policy_version=str(policy["version"]),
                    policy_hash=policy.version_hash)
