"""Reviewer-facing summary: turn failed checks into short, plain-language issues with a next step.

Presentation only. It rephrases deterministic findings; it never adds, removes or re-scores them.
Each issue keeps its rule id so an auditor can trace it back to the exact check.
"""
from __future__ import annotations

from dataclasses import dataclass

import re

from docintel.extract.normalize import date_readings
from docintel.models import CheckResult, ProcessResult

GROUPS = {
    "stop": ("🛑", "Stop — fraud or control risk"),
    "po": ("📦", "Doesn't match the purchase order"),
    "errors": ("✏️", "Mistakes on the invoice"),
    "check": ("🔍", "Couldn't read clearly — please check"),
}
STOP = {"PAYMENT_METHOD_NOT_ALLOWED", "PAYMENT_METHOD_UNUSUAL", "BANK_ACCOUNT_CHANGED", "DUPLICATE_EXACT",
        "DUPLICATE_SUSPECTED", "VENDOR_UNKNOWN", "TAX_ID_MISMATCH", "VENDOR_MATCH_UNCERTAIN", "CODE_UNREADABLE",
        "PO_VENDOR_MISMATCH"}
PO = {"PO_MISSING", "PO_NOT_FOUND", "PO_CLOSED", "QTY_MISMATCH", "PRICE_MISMATCH", "PO_TOTAL_EXCEEDED",
      "LINE_UNMATCHED", "LINE_MAPPING_UNCERTAIN"}
FIELD_NAMES = {
    "vendor_name": "vendor name", "vendor_tax_id": "tax ID", "invoice_number": "invoice number",
    "invoice_date": "invoice date", "po_number": "PO number", "subtotal": "subtotal", "tax": "tax", "total": "total",
    "bank_account": "bank account", "payment_method": "payment method", "payment_reference": "transaction ID",
    "quantity": "quantity", "unit_price": "unit price", "amount": "line amount",
}


@dataclass
class Issue:
    group: str
    title: str
    detail: str
    action: str
    rule_id: str
    code: str


def _money(x) -> str:
    try:
        return f"${float(x):,.2f}"
    except (TypeError, ValueError):
        return str(x)


def _tail(acct: str | None) -> str:
    return f"…{acct[-4:]}" if acct else "?"


def _after_colon(msg: str) -> str:
    """'Invoice date is invalid: date '32/13' is not ...' -> 'date '32/13' is not ...' (capitalised)."""
    s = msg.split(": ", 1)[1] if ": " in msg else msg
    return s[:1].upper() + s[1:]


def plain(msg: str) -> str:
    """Rewrite a parser explanation as a short sentence a reviewer can read at a glance."""
    m = _after_colon(msg)
    parts = []
    if mm := re.search(r"neither (\d+) nor (\d+) can be a month", m):
        parts.append(f"neither {mm.group(1)} nor {mm.group(2)} can be a month")
    if mm := re.search(r"day (\d+) does not exist", m):
        parts.append(f"no month has {mm.group(1)} days")
    if "no month has that day" in m:
        parts.append("that day doesn't exist in that month")
    if mm := re.search(r"placeholder characters '([^']+)'", m):
        parts.append(f"part of it is covered by “{mm.group(1)}”, so the real value can't be known")
    if mm := re.search(r"ends in '([^']+)'", m):
        parts.append(f"it ends in “{mm.group(1)}”, so it looks cut off")
    if mm := re.search(r"'([^']+)' is written as a word", m):
        parts.append(f"it's written as the word “{mm.group(1)}” instead of a number")
    if mm := re.search(r"contains letters \('([^']+)'\)", m):
        parts.append(f"it contains letters (“{mm.group(1)}”) where a number should be")
    if "is blank" in m or "is empty" in m:
        parts.append("it was left blank")
    if "not in a recognised format" in m:
        parts.append("it isn't written in any date format we recognise")
    if not parts:
        return m
    out = "; ".join(parts)
    return out[:1].upper() + out[1:] + "."


def _line_name(r: ProcessResult, c: CheckResult) -> str:
    if c.line is not None and c.line < len(r.normalized.lines):
        return r.normalized.lines[c.line].description or f"Line {c.line + 1}"
    return "A line"


def _issue(r: ProcessResult, c: CheckResult) -> Issue:
    ev, code = c.evidence, c.code or ""
    n = r.normalized
    group = "stop" if code in STOP else "po" if code in PO else "check" if code == "LOW_CONFIDENCE_FIELD" else "errors"

    def mk(title, detail, action, g=None):
        return Issue(g or group, title, detail, action, c.rule_id, code)

    if code == "PAYMENT_METHOD_NOT_ALLOWED":
        return mk(f"Asks to be paid by {ev.get('method', '?').title()}",
                  "Crypto, cash, gift cards and similar can't be reversed or traced to a verified vendor. "
                  "This is a common invoice-fraud pattern.",
                  "Do not pay. Contact the vendor using the phone number already on file, not one on this invoice.")
    if code == "PAYMENT_METHOD_UNUSUAL":
        return mk(f"Unusual payment method: {ev.get('method')}",
                  f"Approved methods are {', '.join(ev.get('allowed', []))}.",
                  "Confirm with the vendor and pay only by an approved method.")
    if code == "BANK_ACCOUNT_CHANGED":
        return mk("Bank account is different from our records",
                  f"Invoice says account {_tail(ev.get('invoice'))}; vendor file has {_tail(ev.get('master'))}. "
                  "Changed bank details are the most common payment-fraud trick.",
                  "Call the vendor on the number already on file to confirm the change before paying.")
    if code == "DUPLICATE_EXACT":
        return mk(f"Already paid: invoice {n.invoice_number}",
                  f"Same vendor and invoice number were {ev.get('status', 'processed')} on {ev.get('invoice_date')} "
                  f"for {_money(ev.get('total'))}.", "Reject as a duplicate.")
    if code == "DUPLICATE_SUSPECTED":
        p = ev.get("prior", {})
        return mk("Looks like a duplicate", f"{ev.get('reason', '').capitalize()}: earlier invoice "
                  f"{p.get('invoice_number')} ({p.get('status')}, {p.get('invoice_date')}, {_money(p.get('total'))}).",
                  "Compare both invoices. If it's the same bill, reject this one.")
    if code == "VENDOR_UNKNOWN":
        who = n.vendor_name or "This vendor"
        return mk(f"{who} is not an approved vendor",
                  "We have no record of this company, so there is no verified tax ID or bank account to pay.",
                  "Send to vendor onboarding (tax ID, W-9, bank verification) before any payment.")
    if code == "VENDOR_MATCH_UNCERTAIN":
        return mk("Vendor identity is uncertain", _after_colon(c.message), "Confirm which vendor this is.")
    if code == "TAX_ID_MISMATCH":
        return mk("Tax ID doesn't match the vendor on file", _after_colon(c.message),
                  "Confirm the vendor's identity before paying.")
    if code == "CODE_UNREADABLE":
        return mk("QR code is damaged or not genuine",
                  "A QR code is printed on the invoice but can't be scanned, so the document can't be verified.",
                  "Ask the vendor for an original copy of the invoice.")
    if code == "PO_MISSING":
        return mk("No purchase order number", "Spending without a PO hasn't been pre-approved by a budget owner.",
                  "Find the PO, or get the budget owner's approval for non-PO spend.")
    if code == "PO_NOT_FOUND":
        return mk(f"PO {ev.get('po_number')} doesn't exist", "The PO number on the invoice isn't in our system.",
                  "Check the number with the requester or vendor.")
    if code == "PO_VENDOR_MISMATCH":
        return mk("PO belongs to a different vendor",
                  f"The PO was issued to {ev.get('po_vendor')}, not to the vendor on this invoice.",
                  "Do not pay against this PO; confirm with purchasing.")
    if code == "PO_CLOSED":
        return mk("PO is closed", "The purchase order has already been closed.", "Confirm with purchasing.")
    if code == "QTY_MISMATCH":
        return mk(f"{_line_name(r, c)}: billed {ev.get('invoice_qty')}, ordered {ev.get('po_qty')}",
                  "The invoice charges for more units than the purchase order allows.",
                  "Pay only the ordered quantity, or get a PO change from the buyer.")
    if code == "PRICE_MISMATCH":
        return mk(f"{_line_name(r, c)}: price {_money(ev.get('invoice_price'))} vs PO {_money(ev.get('po_price'))}",
                  f"That's {ev.get('diff_pct')}% off the agreed price; tolerance is ±{_money(ev.get('tolerance'))}.",
                  "Ask the vendor for a corrected invoice or credit note, or get the buyer to approve the new price.")
    if code == "PO_TOTAL_EXCEEDED":
        return mk(f"Invoice ({_money(ev.get('subtotal'))}) is more than the PO ({_money(ev.get('po_total'))})",
                  "The amount billed exceeds what was approved on the purchase order.",
                  "Pay up to the PO value only, or get a PO increase.")
    if code in ("LINE_UNMATCHED", "LINE_MAPPING_UNCERTAIN"):
        return mk(f"{_line_name(r, c)}: couldn't confirm which PO line this is",
                  ev.get("rationale") or _after_colon(c.message), "Pick the matching PO line, or reject the line.")
    if code == "ARITHMETIC_LINES" and "sum_lines" in ev:
        return mk("Line totals don't add up to the subtotal",
                  f"Lines add up to {_money(ev['sum_lines'])} but the invoice says {_money(ev['subtotal'])} "
                  f"(off by {_money(float(ev['subtotal']) - float(ev['sum_lines']))}).",
                  "Ask the vendor for a corrected invoice.")
    if code == "ARITHMETIC_LINES":
        return mk(f"{_line_name(r, c)}: quantity × price ≠ amount",
                  f"{ev.get('quantity')} × {_money(ev.get('unit_price'))} = {_money(ev.get('expected'))}, "
                  f"but the line says {_money(ev.get('printed'))}.", "Ask the vendor for a corrected invoice.")
    if code == "ARITHMETIC_TOTAL":
        return mk("Subtotal + tax ≠ total",
                  f"{_money(ev.get('subtotal'))} + {_money(ev.get('tax'))} = {_money(ev.get('expected'))}, "
                  f"but the invoice total is {_money(ev.get('printed_total'))}.",
                  "Ask the vendor for a corrected invoice; don't pay the printed total.")
    if code == "AMBIGUOUS_DATE":
        dmy, mdy = date_readings(str(ev.get("value", "")))
        detail = (f"It could be **{dmy:%-d %B %Y}** (day first) or **{mdy:%-d %B %Y}** (month first), "
                  f"{abs((dmy - mdy).days)} days apart. That changes the due date and payment period."
                  if dmy and mdy else _after_colon(c.message))
        return mk(f"Invoice date {ev.get('value')} could mean two different days", detail,
                  "Check how this vendor usually writes dates, or ask them.")
    if code == "LOW_CONFIDENCE_FIELD":
        what = FIELDS_LABEL(c)
        return mk(f"Couldn't read the {what} clearly",
                  f"Read as “{ev.get('value')}” ({int(round(100 * float(ev.get('confidence', 0))))}% sure).",
                  "Compare with the highlighted area on the image and correct if needed.")
    if code == "UNREADABLE_FIELD":
        what = FIELDS_LABEL(c)
        if c.field == "document":
            return mk("No text could be read from this document", _after_colon(c.message),
                      "Key the invoice manually, or reprocess with the Claude extractor.", "check")
        if c.field == "lines":
            return mk("No line items could be read", "The table of items wasn't found on the page.",
                      "Check the image and key the line items.", "check")
        if c.line is not None:
            val = ev.get("value")
            title = (f"{_line_name(r, c)}: {what} is missing" if not val else
                     f"{_line_name(r, c)}: {what} “{val}” isn't a number")
            return mk(title, plain(c.message), "Ask the vendor for a corrected invoice.")
        if c.rule_id == "R-EXT-01":
            return mk(f"Couldn't find the {what}", _after_colon(c.message),
                      "Look for it on the image; key it if present.", "check")
        val = ev.get("value")
        title = {"invoice_date": f"Invoice date “{val}” is not a real date",
                 "invoice_number": f"Invoice number “{val}” is partly hidden",
                 "payment_reference": f"Transaction ID “{val}” is incomplete"}.get(c.field or "", f"Invalid {what}: “{val}”")
        return mk(title, plain(c.message), "Ask the vendor for a corrected invoice.")
    return mk(c.name, c.message, "Review this item.")


def FIELDS_LABEL(c: CheckResult) -> str:  # noqa: N802
    f = (c.field or "").split(".")[-1]
    return FIELD_NAMES.get(f, f.replace("_", " ") or "value")


def reviewer_summary(r: ProcessResult) -> dict:
    issues = [_issue(r, c) for c in r.findings]
    by_group: dict[str, list[Issue]] = {g: [] for g in GROUPS}
    for i in issues:
        by_group[i.group].append(i)
    group_action: dict[str, str] = {}
    for g, items in by_group.items():  # the same next step on every item reads as noise: say it once
        acts = {i.action for i in items}
        if len(items) > 1 and len(acts) == 1:
            group_action[g] = items[0].action
            for i in items:
                i.action = ""
    n_stop = len(by_group["stop"])
    if r.decision.outcome.value == "AUTO_APPROVE":
        verdict = ("ok", "✅ OK to pay — every check passed and the amount is under the auto-approve limit.")
    elif n_stop:
        verdict = ("stop", f"🛑 Do not pay yet — {n_stop} fraud/control risk{'s' if n_stop > 1 else ''}"
                           f"{f' and {len(issues) - n_stop} other issue' + ('s' if len(issues) - n_stop > 1 else '') if len(issues) > n_stop else ''}.")
    elif issues:
        verdict = ("hold", f"⚠️ Hold — {len(issues)} issue{'s' if len(issues) > 1 else ''} to resolve before paying.")
    else:
        verdict = ("hold", "⚠️ Needs approval — no problems found, but the amount is above the auto-approve limit.")
    return {"verdict": verdict, "groups": {g: v for g, v in by_group.items() if v}, "group_action": group_action}
