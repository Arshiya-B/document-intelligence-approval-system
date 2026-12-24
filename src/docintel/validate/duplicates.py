"""R-DUP: has this invoice (or something that looks like it) already been paid or queued?"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from docintel.config import Policy
from docintel.master import norm_key
from docintel.models import CheckResult, LedgerEntry, NormalizedInvoice


def check_duplicates(norm: NormalizedInvoice, vendor_id: str | None, prior: list[LedgerEntry],
                     policy: Policy) -> list[CheckResult]:
    window = policy["duplicates"]["date_window_days"]
    if not norm.invoice_number and norm.total is None:
        return [CheckResult(rule_id="R-DUP-01", name="duplicate check", passed=True,
                            message="skipped: invoice number and total unreadable", evidence={"skipped": True})]
    same_vendor = [p for p in prior if vendor_id is None or p.vendor_id == vendor_id]
    num = (norm.invoice_number or "").strip().upper()

    for p in same_vendor:
        if num and p.invoice_number.strip().upper() == num:
            return [CheckResult(rule_id="R-DUP-01", name="exact duplicate", passed=False, code="DUPLICATE_EXACT",
                                field="invoice_number",
                                message=f"invoice {norm.invoice_number} from {p.vendor_id} already {p.status} "
                                        f"({p.source}, {p.invoice_date}, {p.total})",
                                evidence=p.model_dump(mode="json"))]
    hits = []
    for p in same_vendor:
        if num and norm_key(p.invoice_number).lstrip("0") == norm_key(num).lstrip("0"):
            hits.append(("invoice number matches after normalisation", p))
        elif (norm.total is not None and Decimal(p.total) == norm.total and norm.invoice_date
              and abs((norm.invoice_date - p.invoice_date).days) <= window):
            hits.append((f"same vendor and amount within {window} days", p))
    if hits:
        why, p = hits[0]
        return [CheckResult(rule_id="R-DUP-02", name="suspected duplicate", passed=False, code="DUPLICATE_SUSPECTED",
                            field="invoice_number",
                            message=f"{why}: prior {p.invoice_number} ({p.status}, {p.invoice_date}, {p.total})",
                            evidence={"reason": why, "prior": p.model_dump(mode="json"),
                                      "invoice_number": norm.invoice_number,
                                      "total": str(norm.total) if norm.total is not None else None})]
    return [CheckResult(rule_id="R-DUP-01", name="duplicate check", passed=True,
                        message=f"no prior invoice matches ({len(same_vendor)} compared)",
                        evidence={"compared": len(same_vendor)})]
