"""Human-in-the-loop review. Code enforces who may decide what; the reviewer supplies judgement."""
from __future__ import annotations

from docintel.audit.store import AuditStore
from docintel.config import Policy, load_policy

REVIEWABLE = {"PENDING_REVIEW", "BLOCKED"}
DECIDED = {"APPROVED", "REJECTED", "AUTO_APPROVED", "SUPERSEDED"}


class ReviewError(ValueError):
    pass


def submit_review(store: AuditStore, invoice_id: str, reviewer: str, role: str, action: str, reason: str,
                  policy: Policy | None = None) -> dict:
    policy = policy or load_policy()
    inv = store.invoice(invoice_id)
    if inv is None:
        raise ReviewError(f"invoice {invoice_id} not found")
    if inv["status"] not in REVIEWABLE:
        raise ReviewError(f"this invoice is already {inv['status'].replace('_', ' ').lower()}; "
                          f"it can't be reviewed again")
    if action not in ("approve", "reject"):
        raise ReviewError("action must be 'approve' or 'reject'")
    if role not in policy["approval"]["role_rank"]:
        raise ReviewError(f"unknown role {role!r}")
    reason = (reason or "").strip()
    if len(reason) < policy["approval"]["min_reason_chars"]:
        raise ReviewError(f"a reason of at least {policy['approval']['min_reason_chars']} characters is required")
    if not reviewer.strip():
        raise ReviewError("reviewer identity is required")
    required = inv["required_role"]
    if policy.role_rank(role) < policy.role_rank(required):
        verb = "Approving" if action == "approve" else "Rejecting"
        raise ReviewError(f"{verb} this invoice needs a {required} or above; {role} can't decide it. "
                          f"Pass it to a {required}.")
    prior = store.reviews(invoice_id)
    if action == "approve" and any(r["reviewer"] == reviewer and r["action"] == "approve" for r in prior):
        raise ReviewError("the same person cannot provide two approvals (segregation of duties)")

    store.add_review(invoice_id, reviewer, role, action, reason)
    store.append(invoice_id, f"human:{reviewer}", "REVIEW_ACTION",
                 {"reviewer": reviewer, "role": role, "action": action, "reason": reason,
                  "status_before": inv["status"], "required_role": required})
    if action == "reject":
        new_status = "REJECTED"
    else:
        approvals = {r["reviewer"] for r in store.reviews(invoice_id)
                     if r["action"] == "approve" and policy.role_rank(r["role"]) >= policy.role_rank(required)}
        new_status = "APPROVED" if len(approvals) >= max(1, inv["approvals_required"] or 1) else inv["status"]
    if new_status != inv["status"]:
        store.upsert_invoice(id=invoice_id, status=new_status)
        store.append(invoice_id, "system", "STATUS_CHANGED", {"from": inv["status"], "to": new_status})
    return store.invoice(invoice_id) | {"reviews": store.reviews(invoice_id)}


def reprocess(pipe, invoice_id: str, actor: str = "reviewer") -> str:
    """Re-run the current pipeline on the same file. The old record is marked SUPERSEDED (kept for audit)."""
    inv = pipe.store.invoice(invoice_id)
    if inv is None:
        raise ReviewError(f"invoice {invoice_id} not found")
    if inv["status"] not in REVIEWABLE:
        raise ReviewError("only invoices that are still open can be reprocessed")
    pipe.store.upsert_invoice(id=invoice_id, status="SUPERSEDED")
    try:
        new = pipe.process(inv["source_path"])
    except Exception:
        pipe.store.upsert_invoice(id=invoice_id, status=inv["status"])
        raise
    pipe.store.append(invoice_id, f"human:{actor}", "SUPERSEDED",
                      {"from": inv["status"], "replaced_by": new.invoice_id, "reason": "reprocessed with current version"})
    return new.invoice_id
