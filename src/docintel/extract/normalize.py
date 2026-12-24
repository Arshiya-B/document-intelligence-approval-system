"""Deterministic parsing of the raw strings an extractor proposes.

The model copies text as printed; code turns it into typed values. Anything that doesn't parse
cleanly is recorded in `parse_errors` and becomes an UNREADABLE_FIELD finding. Nothing is guessed.
"""
from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from docintel.models import ExtractedInvoice, NormalizedInvoice, NormLine

_AMOUNT_RE = re.compile(r"^-?(\d{1,3}(,\d{3})+|\d+)(\.\d{1,2})?$")
_QTY_RE = re.compile(r"^\d+(\.\d+)?$")
_DATE_FORMATS = ["%Y-%m-%d", "%b %d, %Y", "%B %d, %Y", "%d.%m.%Y", "%d %b %Y", "%d-%b-%Y"]
_SLASH_DATE = re.compile(r"(\d{1,2})[/\-](\d{1,2})[/\-](\d{4})")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9\-/_.]{2,30}$")
_BANK_RE = re.compile(r"^[A-Z]{2}\d{2}[A-Z0-9]{10,30}$")
_TAXID_RE = re.compile(r"^[A-Z0-9][A-Z0-9\-]{4,19}$")
_GARBAGE = set("#?~%{}|\\<>")
CURRENCY_SYMBOLS = {"$": "USD", "US$": "USD", "USD": "USD", "€": "EUR", "EUR": "EUR", "£": "GBP", "GBP": "GBP"}


class ParseError(ValueError):
    pass


def parse_amount(s: str, what: str = "amount") -> Decimal:
    t = s.strip()
    for sym in sorted(CURRENCY_SYMBOLS, key=len, reverse=True):
        if t.upper().startswith(sym):
            t = t[len(sym):].strip()
            break
    t = t.replace(" ", "")
    if not _AMOUNT_RE.match(t):
        raise ParseError(_explain_bad_number(s, t, what))
    try:
        return Decimal(t.replace(",", "")).quantize(Decimal("0.01"))
    except InvalidOperation as e:  # pragma: no cover
        raise ParseError(str(e)) from e


def parse_quantity(s: str) -> Decimal:
    t = s.strip().replace(",", "")
    if not _QTY_RE.match(t):
        raise ParseError(_explain_bad_number(s, t, "quantity"))
    q = Decimal(t)
    if q <= 0:
        raise ParseError(f"quantity {s!r} is zero; a billed line needs a positive quantity")
    return q


def _try_date(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def date_readings(s: str) -> tuple[date | None, date | None]:
    """For NN/NN/YYYY dates: (day-first reading, month-first reading). Either may be None if impossible."""
    m = _SLASH_DATE.fullmatch(s.strip())
    if not m:
        return None, None
    a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
    return _try_date(y, b, a), _try_date(y, a, b)


def date_ambiguity(s: str) -> str | None:
    """Explain why a date that parsed is still ambiguous, or None if it has one possible meaning."""
    dmy, mdy = date_readings(s)
    if dmy and mdy and dmy != mdy:
        return (f"date {s.strip()!r} is ambiguous: it is {dmy:%d %B %Y} if written day-first (DD/MM/YYYY) "
                f"or {mdy:%B %d, %Y} if month-first (MM/DD/YYYY). The two readings are "
                f"{abs((dmy - mdy).days)} days apart, which affects due date, duplicate window and period")
    return None


def parse_date(s: str) -> date:
    """Unambiguous formats parse directly. NN/NN/YYYY tries both orders; if only one is a real date it is
    used, if both are real the month-first reading is returned and `date_ambiguity` flags it for review."""
    t = re.sub(r"\s+", " ", s.strip())
    dmy, mdy = date_readings(t)
    if mdy or dmy:
        return mdy or dmy
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(t, fmt).date()
        except ValueError:
            continue
    m = re.fullmatch(r"(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{2,4})", t)
    if m:  # numeric date that fails every format: say exactly which part is impossible
        a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        problems = []
        if a > 12 and b > 12:
            problems.append(f"neither {a} nor {b} can be a month (months are 1-12)")
        if a > 31 or b > 31:
            problems.append(f"day {max(a, b)} does not exist (days are 1-31)")
        if a == 0 or b == 0:
            problems.append("day/month cannot be 0")
        if not problems:  # both parts in range but the combination is impossible (e.g. 31/02, 30/02)
            problems.append(f"no month has that day (tried {a:02d}/{b:02d} as DD/MM and MM/DD)")
        elif a > 12 and b <= 12 and a <= 31:  # day-first reading was tried too, so say why it also fails
            problems.append(f"read day-first, day {a} does not exist in month {b}")
        raise ParseError(f"date {s!r} is not a real calendar date: " + "; ".join(problems))
    raise ParseError(f"date {s!r} is not in a recognised format (e.g. 2026-03-05, Mar 05, 2026, 05.03.2026)")


def parse_identifier(s: str) -> str:
    t = s.strip()
    masked = re.search(r"[#?*~%_]{2,}|[#?~%]", t)
    if masked:
        raise ParseError(f"{s!r} contains obscured or placeholder characters {masked.group(0)!r}; "
                         f"the real value cannot be determined")
    if re.search(r"[-/.]{2,}$|[-/.]$", t):
        raise ParseError(f"{s!r} ends in {re.search(r'[-/.]+$', t).group(0)!r}; it looks truncated or incomplete")
    if not _ID_RE.match(t):
        raise ParseError(f"{s!r} contains characters not allowed in a reference number")
    return t


def _explain_bad_number(raw: str, t: str, what: str) -> str:
    words = {"zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven",
             "twelve", "dozen", "a", "an"}
    low = t.lower().lstrip("$")
    if low in ("", "-", "--", "—", "n/a", "na", "tbd"):
        return f"{what} is blank ({raw.strip()!r} printed instead of a number)"
    if low in words:
        return f"{what} {raw.strip()!r} is written as a word, not a number"
    letters = re.findall(r"[A-Za-z]", low)
    if letters:
        return f"{what} {raw.strip()!r} contains letters ({''.join(letters)!r}) instead of digits"
    if re.search(r"\d\.\d{3}\.", t) or t.count(".") > 1:
        return f"{what} {raw.strip()!r} has more than one decimal point"
    return f"{what} {raw.strip()!r} is not a valid number"


def parse_payment_method(s: str) -> str:
    t = re.sub(r"\s+", " ", s.strip()).lower()
    if len(t) < 2 or any(ch in _GARBAGE for ch in t):
        raise ParseError(f"payment method {s!r} is unreadable")
    return t


def parse_bank_account(s: str) -> str:
    t = re.sub(r"\s+", "", s.strip()).upper()
    if not _BANK_RE.match(t):
        raise ParseError(f"account number {s!r} is not a valid IBAN-style account (country code, check digits, "
                         f"10-30 alphanumerics)")
    return t


def parse_tax_id(s: str) -> str:
    t = s.strip().upper()
    if not _TAXID_RE.match(t):
        raise ParseError(f"not a valid tax id: {s!r}")
    return t


def parse_name(s: str) -> str:
    t = re.sub(r"\s+", " ", s.strip())
    if len(t) < 3 or any(ch in _GARBAGE for ch in t):
        raise ParseError(f"name has unreadable characters: {s!r}")
    return t


def parse_currency(s: str) -> str:
    t = s.strip().upper()
    if t in CURRENCY_SYMBOLS:
        return CURRENCY_SYMBOLS[t]
    if re.fullmatch(r"[A-Z]{3}", t):
        return t
    raise ParseError(f"unknown currency: {s!r}")


def currency_from_amount(s: str | None) -> str | None:
    if not s:
        return None
    for sym in sorted(CURRENCY_SYMBOLS, key=len, reverse=True):
        if s.strip().upper().startswith(sym):
            return CURRENCY_SYMBOLS[sym]
    return None


PARSERS = {
    "vendor_name": parse_name, "vendor_tax_id": parse_tax_id, "invoice_number": parse_identifier,
    "invoice_date": parse_date, "po_number": lambda s: parse_identifier(s).upper(), "currency": parse_currency,
    "subtotal": lambda v: parse_amount(v, "subtotal"), "tax": lambda v: parse_amount(v, "tax"),
    "total": lambda v: parse_amount(v, "total"), "bank_account": parse_bank_account,
    "payment_method": parse_payment_method, "payment_reference": parse_identifier,
}


def normalize(ex: ExtractedInvoice) -> NormalizedInvoice:
    out: dict = {}
    errors: dict[str, str] = {}
    for name, parser in PARSERS.items():
        raw = ex.f(name).value
        if raw is None or not str(raw).strip():
            out[name] = None
            continue
        try:
            out[name] = parser(str(raw))
        except ParseError as e:
            out[name] = None
            errors[name] = str(e)
    warnings: dict[str, str] = {}
    raw_date = ex.f("invoice_date").value
    if out.get("invoice_date") and raw_date:
        amb = date_ambiguity(str(raw_date))
        if amb:
            warnings["invoice_date"] = amb
    lines = []
    for i, ln in enumerate(ex.lines):
        nl = NormLine(index=i, sku=(ln.sku.value or None), description=(ln.description.value or None))
        for attr, parser in (("quantity", parse_quantity),
                             ("unit_price", lambda v: parse_amount(v, "unit price")),
                             ("amount", lambda v: parse_amount(v, "line amount"))):
            raw = getattr(ln, attr).value
            if raw is None:
                continue
            try:
                setattr(nl, attr, parser(str(raw)))
            except ParseError as e:
                errors[f"line{i}.{attr}"] = str(e)
        lines.append(nl)
    return NormalizedInvoice(**out, lines=lines, parse_errors=errors, parse_warnings=warnings)
