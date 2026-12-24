"""R-ARI: do the printed numbers add up? Pure Decimal arithmetic, no estimation."""
from __future__ import annotations

from decimal import Decimal

from docintel.config import Policy
from docintel.models import CheckResult, NormalizedInvoice


def check_arithmetic(norm: NormalizedInvoice, policy: Policy) -> list[CheckResult]:
    tol = Decimal(str(policy["arithmetic"]["tolerance_abs"]))
    out: list[CheckResult] = []
    for ln in norm.lines:
        if None in (ln.quantity, ln.unit_price, ln.amount):
            out.append(CheckResult(rule_id="R-ARI-01", name=f"line {ln.index + 1} qty x price", passed=True,
                                   message=f"skipped for {ln.description or 'this line'}: quantity, unit price or "
                                           f"amount is unreadable (flagged by R-EXT-04)",
                                   evidence={"skipped": True}, line=ln.index))
            continue
        expected = (ln.quantity * ln.unit_price).quantize(Decimal("0.01"))
        ok = abs(expected - ln.amount) <= tol
        out.append(CheckResult(rule_id="R-ARI-01", name=f"line {ln.index + 1} qty x price", passed=ok,
                               code=None if ok else "ARITHMETIC_LINES", line=ln.index, field=f"line{ln.index}.amount",
                               message=f"line {ln.index + 1}: {ln.quantity} x {ln.unit_price} = {expected}"
                                       + ("" if ok else f" but invoice says {ln.amount}"),
                               evidence={"quantity": str(ln.quantity), "unit_price": str(ln.unit_price),
                                         "expected": str(expected), "printed": str(ln.amount), "tolerance": str(tol)}))
    amounts = [ln.amount for ln in norm.lines]
    if norm.subtotal is not None and amounts and None not in amounts:
        s = sum(amounts, Decimal("0"))
        ok = abs(s - norm.subtotal) <= tol
        out.append(CheckResult(rule_id="R-ARI-02", name="lines sum to subtotal", passed=ok,
                               code=None if ok else "ARITHMETIC_LINES", field="subtotal",
                               message=(f"lines add up to {s}, matching subtotal {norm.subtotal}" if ok else
                                        f"lines add up to {s} but the subtotal printed is {norm.subtotal} "
                                        f"(difference {norm.subtotal - s:+}); the invoice is internally "
                                        f"inconsistent"),
                               evidence={"sum_lines": str(s), "subtotal": str(norm.subtotal), "tolerance": str(tol)}))
    else:
        out.append(CheckResult(rule_id="R-ARI-02", name="lines sum to subtotal", passed=True,
                               message="skipped: subtotal or a line amount unreadable", evidence={"skipped": True}))
    if None not in (norm.subtotal, norm.tax, norm.total):
        exp = norm.subtotal + norm.tax
        ok = abs(exp - norm.total) <= tol
        out.append(CheckResult(rule_id="R-ARI-03", name="subtotal + tax = total", passed=ok,
                               code=None if ok else "ARITHMETIC_TOTAL", field="total",
                               message=f"{norm.subtotal} + {norm.tax} = {exp}"
                                       + ("" if ok else f" but invoice total is {norm.total}"),
                               evidence={"subtotal": str(norm.subtotal), "tax": str(norm.tax), "expected": str(exp),
                                         "printed_total": str(norm.total), "tolerance": str(tol)}))
    else:
        out.append(CheckResult(rule_id="R-ARI-03", name="subtotal + tax = total", passed=True,
                               message="skipped: subtotal, tax or total unreadable", evidence={"skipped": True}))
    return out
