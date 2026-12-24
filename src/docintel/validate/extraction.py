"""R-EXT: is each extracted field readable and confident enough to base a decision on?"""
from __future__ import annotations

from docintel.config import Policy
from docintel.models import CheckResult, ExtractedInvoice, HEADER_FIELDS, NormalizedInvoice

LABEL = {
    "vendor_name": "Vendor name", "vendor_tax_id": "Vendor tax ID", "invoice_number": "Invoice number",
    "invoice_date": "Invoice date", "po_number": "PO number", "currency": "Currency", "subtotal": "Subtotal",
    "tax": "Tax", "total": "Total", "bank_account": "Bank account", "payment_method": "Payment method",
    "payment_reference": "Payment / transaction reference",
}
OPTIONAL_WHEN_ABSENT = {"po_number", "payment_method", "payment_reference", "bank_account", "vendor_tax_id",
                        "currency", "tax"}


def check_extraction(ex: ExtractedInvoice, norm: NormalizedInvoice, policy: Policy,
                     ocr_engine: str = "unknown", n_tokens: int | None = None) -> list[CheckResult]:
    floor = policy["extraction"]["field_confidence_floor"]
    required = set(policy["extraction"]["required_fields"])

    if n_tokens == 0 and not ex.model:
        why = ("OCR is not available: " + ocr_engine.split(":", 1)[1].strip()) if ocr_engine.startswith("unavailable") \
            else "the page contains no machine-readable text"
        return [CheckResult(
            rule_id="R-EXT-00", name="document readable", passed=False, code="UNREADABLE_FIELD", field="document",
            message=f"No text could be read from this document ({why}). Nothing was extracted, so every field "
                    f"must be keyed by a reviewer, or reprocess with the Claude extractor (EXTRACTOR=claude).",
            evidence={"ocr_engine": ocr_engine, "tokens": 0})]

    out: list[CheckResult] = []
    for name in HEADER_FIELDS:
        if name == "currency":
            continue
        f = ex.f(name)
        label = LABEL[name]
        ev = {"value": f.value, "confidence": f.confidence, "floor": floor, "bbox": f.bbox}
        if name in norm.parse_errors:
            out.append(CheckResult(rule_id="R-EXT-02", name=f"{name} valid", passed=False, code="UNREADABLE_FIELD",
                                   field=name, message=f"{label} is invalid: {norm.parse_errors[name]}", evidence=ev))
            continue
        if f.value is None:
            if name in OPTIONAL_WHEN_ABSENT and f.confidence >= floor:
                continue  # confidently absent; business rules (e.g. R-PO-01) decide if that matters
            if name in required or f.confidence < floor:
                msg = (f"{label} is required but does not appear on the invoice" if f.confidence >= floor
                       else f"{label} could not be located on the page (OCR/extraction confidence too low to "
                            f"tell whether it is missing or just unreadable)")
                out.append(CheckResult(rule_id="R-EXT-01", name=f"{name} present", passed=False,
                                       code="UNREADABLE_FIELD", field=name, message=msg, evidence=ev))
            continue
        if name in norm.parse_warnings:
            out.append(CheckResult(rule_id="R-EXT-05", name=f"{name} unambiguous", passed=False,
                                   code="AMBIGUOUS_DATE", field=name,
                                   message=f"{label} needs confirmation: {norm.parse_warnings[name]}. Check the "
                                           f"vendor's usual format or ask the vendor.", evidence=ev))
            continue
        ok = f.confidence >= floor
        out.append(CheckResult(rule_id="R-EXT-03", name=f"{name} confidence", passed=ok,
                               code=None if ok else "LOW_CONFIDENCE_FIELD", field=name,
                               message=(f"{label} = {f.value!r} (confidence {f.confidence:.2f})" if ok else
                                        f"{label} read as {f.value!r} but confidence {f.confidence:.2f} is below "
                                        f"{floor}; a reviewer must confirm it against the image"),
                               evidence=ev))

    if not ex.lines:
        out.append(CheckResult(rule_id="R-EXT-04", name="line items present", passed=False, code="UNREADABLE_FIELD",
                               field="lines", message="No line-item table could be read (no Qty / Price / Amount "
                               "columns found)", evidence={}))
    for i, ln in enumerate(ex.lines):
        desc = ln.description.value or f"line {i + 1}"
        for attr, nice in (("quantity", "quantity"), ("unit_price", "unit price"), ("amount", "amount")):
            f = getattr(ln, attr)
            key = f"line{i}.{attr}"
            ev = {"value": f.value, "confidence": f.confidence, "bbox": f.bbox}
            if key in norm.parse_errors:
                out.append(CheckResult(rule_id="R-EXT-04", name=f"line {i + 1} {attr}", passed=False,
                                       code="UNREADABLE_FIELD", field=key, line=i,
                                       message=f"Line {i + 1} ({desc}): {norm.parse_errors[key]}", evidence=ev))
            elif f.value is None:
                out.append(CheckResult(rule_id="R-EXT-04", name=f"line {i + 1} {attr}", passed=False,
                                       code="UNREADABLE_FIELD", field=key, line=i,
                                       message=f"Line {i + 1} ({desc}): {nice} is empty", evidence=ev))
            elif f.confidence < floor:
                out.append(CheckResult(rule_id="R-EXT-04", name=f"line {i + 1} {attr}", passed=False,
                                       code="LOW_CONFIDENCE_FIELD", field=key, line=i,
                                       message=f"Line {i + 1} ({desc}): {nice} {f.value!r} read with confidence "
                                               f"{f.confidence:.2f} < {floor}", evidence=ev))
    return out
