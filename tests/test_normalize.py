from datetime import date
from decimal import Decimal

import pytest

from docintel.extract.normalize import ParseError, parse_amount, parse_bank_account, parse_date, parse_identifier


@pytest.mark.parametrize("raw,want", [("$1,234.50", "1234.50"), ("USD 6,943.59", "6943.59"), ("989.10", "989.10"),
                                      ("12", "12.00")])
def test_amounts(raw, want):
    assert parse_amount(raw) == Decimal(want)


@pytest.mark.parametrize("raw", ["1,234.5O", "%?D ~%???.~1", "U5D 346.50", "12.345.67"])
def test_garbled_amounts_fail_closed(raw):
    with pytest.raises(ParseError):
        parse_amount(raw)


@pytest.mark.parametrize("raw", ["2026-03-05", "Mar 05, 2026", "05.03.2026"])
def test_dates(raw):
    assert parse_date(raw) == date(2026, 3, 5)


def test_identifiers_and_accounts():
    assert parse_identifier("GLX/26/0123") == "GLX/26/0123"
    with pytest.raises(ParseError):
        parse_identifier("INV-0#?51")
    assert parse_bank_account("US44 0210 0009 1123 4581 22") == "US440210000911234581 22".replace(" ", "")
    with pytest.raises(ParseError):
        parse_bank_account("USZ9 0260 0959 6610 4421 88")


from docintel.extract.normalize import date_ambiguity  # noqa: E402


@pytest.mark.parametrize("raw,want,ambiguous", [
    ("05/03/2026", date(2026, 5, 3), True),     # 5 March or 3 May
    ("13/03/2026", date(2026, 3, 13), False),   # only day-first is possible
    ("03/13/2026", date(2026, 3, 13), False),   # only month-first is possible
    ("03/03/2026", date(2026, 3, 3), False),    # both readings are the same day
    ("05.03.2026", date(2026, 3, 5), False),    # dotted = day-first by convention
    ("2026-03-05", date(2026, 3, 5), False),
])
def test_date_ambiguity(raw, want, ambiguous):
    assert parse_date(raw) == want
    assert (date_ambiguity(raw) is not None) == ambiguous


@pytest.mark.parametrize("raw,why", [("35/03/2026", "day 35 does not exist"), ("32/13/2026", "can be a month"),
                                     ("31/02/2026", "no month has that day"), ("31/04/2026", "no month has that day")])
def test_impossible_dates(raw, why):
    with pytest.raises(ParseError, match=why):
        parse_date(raw)


def test_ambiguous_date_routes_to_review():
    from docintel.config import load_policy
    from docintel.extract.normalize import normalize
    from docintel.models import ExtractedField, ExtractedInvoice
    from docintel.validate.extraction import check_extraction

    ex = ExtractedInvoice(doc_id="t", extractor="test",
                          fields={"invoice_date": ExtractedField(value="05/03/2026", confidence=0.99)})
    found = [c for c in check_extraction(ex, normalize(ex), load_policy(), n_tokens=10) if c.code == "AMBIGUOUS_DATE"]
    assert len(found) == 1 and "05 March 2026" in found[0].message and "May 03, 2026" in found[0].message
