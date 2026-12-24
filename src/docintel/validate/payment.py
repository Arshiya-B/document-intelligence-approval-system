"""R-PAY / R-DOC: how does the vendor want to be paid, and is the document itself intact?"""
from __future__ import annotations

from docintel.config import Policy
from docintel.models import CheckResult, NormalizedInvoice


def check_payment(norm: NormalizedInvoice, policy: Policy) -> list[CheckResult]:
    cfg = policy["payments"]
    m = norm.payment_method
    if not m:
        return [CheckResult(rule_id="R-PAY-01", name="payment method", passed=True,
                            message="no payment method printed; standard remittance to master bank account applies",
                            evidence={})]
    blocked = next((k for k in cfg["blocked_keywords"] if k in m), None)
    if blocked:
        return [CheckResult(rule_id="R-PAY-01", name="payment method", passed=False, code="PAYMENT_METHOD_NOT_ALLOWED",
                            field="payment_method",
                            message=f"Invoice asks for payment by {m!r}. '{blocked}' payments are not permitted by AP "
                                    f"policy (irreversible, untraceable to a verified payee); this is a common "
                                    f"invoice-fraud pattern",
                            evidence={"method": m, "matched": blocked, "allowed": cfg["allowed_methods"]})]
    allowed = any(a in m for a in cfg["allowed_methods"])
    return [CheckResult(rule_id="R-PAY-02", name="payment method", passed=allowed,
                        code=None if allowed else "PAYMENT_METHOD_UNUSUAL", field="payment_method",
                        message=(f"payment method {m!r} is allowed" if allowed else
                                 f"payment method {m!r} is not one of the approved methods "
                                 f"{cfg['allowed_methods']}"),
                        evidence={"method": m, "allowed": cfg["allowed_methods"]})]


def check_codes(codes: list[dict]) -> list[CheckResult]:
    out = []
    for i, c in enumerate(codes):
        ok = c["decoded"]
        out.append(CheckResult(rule_id="R-DOC-01", name=f"{c['type'].upper()} code {i + 1}", passed=ok,
                               code=None if ok else "CODE_UNREADABLE", field=f"code{i}",
                               message=(f"{c['type'].upper()} code decodes to {c['value']!r}" if ok else
                                        f"A {c['type'].upper()} code is printed on the invoice but cannot be decoded "
                                        f"(damaged, altered or fake). It cannot be used to verify the invoice; "
                                        f"confirm the document with the vendor"),
                               evidence=c))
    return out
