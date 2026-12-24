"""Turn a ProcessResult into a plain-language decision trace for reviewers and auditors."""
from __future__ import annotations

from docintel.models import ProcessResult


def explain(r: ProcessResult) -> str:
    d = r.decision
    n = r.normalized
    lines = [
        f"Invoice {n.invoice_number or '?'} from {r.vendor.vendor_name or n.vendor_name or 'unknown vendor'} "
        f"for {n.total if n.total is not None else '?'} {n.currency or ''}".rstrip(),
        f"Decision: {d.outcome.value}"
        + (f" -> needs {d.approvals_required} approval(s) at {d.required_role} level or above"
           if d.approvals_required else ""),
        f"Policy {d.policy_version} (sha {d.policy_hash}); text from {r.ocr_engine}; extractor {r.extracted.extractor}"
        + (f" / {r.extracted.model}" if r.extracted.model else "")
        + (f"; line mapper {r.mapping.mapper}" if r.mapping else ""),
        "",
        "Why:",
        *[f"  - {x}" for x in d.reasons],
        "",
        "Approver:",
        *[f"  - {x}" for x in d.approval_basis],
        "",
        "Checks:",
    ]
    for c in r.checks:
        mark = "SKIP" if c.evidence.get("skipped") else ("PASS" if c.passed else "FAIL")
        lines.append(f"  [{mark}] {c.rule_id} {c.name}: {c.message}")
    return "\n".join(lines)
