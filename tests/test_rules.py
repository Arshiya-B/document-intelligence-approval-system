"""Deterministic controls in isolation: each rule is tested without any extractor."""
from datetime import date
from decimal import Decimal as D

from docintel.config import load_policy
from docintel.master import MasterData
from docintel.models import (CheckResult, LedgerEntry, LineMapping, MappingProposal, NormalizedInvoice, NormLine,
                             Outcome, POLine, PurchaseOrder, Vendor)
from docintel.match.two_way import check_po, two_way_match
from docintel.policy.engine import decide
from docintel.validate.arithmetic import check_arithmetic
from docintel.validate.duplicates import check_duplicates
from docintel.validate.vendor import match_vendor

P = load_policy()
VENDOR = Vendor(vendor_id="V1", name="Globex Corporation", aliases=["GLOBEX CORP."], tax_id="27-1180934",
                bank_account="US17 1110 0061 4459 2010 77")
PO = PurchaseOrder(po_number="PO-1", vendor_id="V1", lines=[
    POLine(line_no=1, sku="A", description="27in 4K monitor", quantity=D(10), unit_price=D("300.00")),
    POLine(line_no=2, sku="B", description="USB-C docking station", quantity=D(5), unit_price=D("150.00"))])
MASTER = MasterData(vendors=[VENDOR], pos={"PO1": PO})


def inv(**kw) -> NormalizedInvoice:
    base = dict(vendor_name="Globex Corporation", vendor_tax_id="27-1180934", invoice_number="GLX/26/0001",
                invoice_date=date(2026, 3, 1), po_number="PO-1", currency="USD", subtotal=D("3000.00"),
                tax=D("300.00"), total=D("3300.00"), bank_account="US171110006144592010 77".replace(" ", ""),
                lines=[NormLine(index=0, description="27in 4K monitor", quantity=D(10), unit_price=D("300.00"),
                                amount=D("3000.00"))])
    base.update(kw)
    return NormalizedInvoice(**base)


def codes(checks):
    return {c.code for c in checks if not c.passed}


def test_vendor_alias_and_bank_change():
    vm, checks = match_vendor(inv(vendor_name="GLOBEX CORP."), MASTER, P)
    assert vm.vendor_id == "V1" and not codes(checks)
    _, checks = match_vendor(inv(bank_account="US99000000000000000000"), MASTER, P)
    assert "BANK_ACCOUNT_CHANGED" in codes(checks)


def test_unknown_vendor():
    vm, checks = match_vendor(inv(vendor_name="Vandelay Import Export", vendor_tax_id="19-8830017"), MASTER, P)
    assert vm.vendor_id is None and "VENDOR_UNKNOWN" in codes(checks)


def test_arithmetic():
    assert not codes(check_arithmetic(inv(), P))
    assert "ARITHMETIC_TOTAL" in codes(check_arithmetic(inv(total=D("3400.00")), P))
    bad_line = [NormLine(index=0, quantity=D(10), unit_price=D("300.00"), amount=D("3045.00"))]
    assert "ARITHMETIC_LINES" in codes(check_arithmetic(inv(lines=bad_line, subtotal=D("3045.00"), total=D("3345.00")), P))


def test_duplicates():
    paid = LedgerEntry(vendor_id="V1", invoice_number="GLX/26/0001", invoice_date=date(2026, 2, 1), total=D("3300.00"))
    assert "DUPLICATE_EXACT" in codes(check_duplicates(inv(), "V1", [paid], P))
    assert "DUPLICATE_SUSPECTED" in codes(check_duplicates(inv(invoice_number="GLX260001"), "V1", [paid], P))
    assert not codes(check_duplicates(inv(invoice_number="GLX/26/0002", total=D("1.00")), "V1", [paid], P))


def test_po_checks():
    assert "PO_MISSING" in codes(check_po(inv(po_number=None), "V1", MASTER, True)[1])
    assert "PO_NOT_FOUND" in codes(check_po(inv(po_number="PO-999"), "V1", MASTER, True)[1])
    assert "PO_VENDOR_MISMATCH" in codes(check_po(inv(), "V2", MASTER, True)[1])
    # unreadable PO field is an extraction problem, not a "missing PO" claim
    assert not codes(check_po(inv(po_number=None), "V1", MASTER, False)[1])


def _map(*pairs):
    return MappingProposal(mapper="test", mappings=[LineMapping(invoice_line=i, po_line_no=p, score=s) for i, p, s in pairs])


def test_two_way_tolerances():
    ok = inv(lines=[NormLine(index=0, quantity=D(10), unit_price=D("305.00"), amount=D("3050.00"))], subtotal=D("3050"))
    assert not codes(two_way_match(ok, PO, _map((0, 1, 0.95)), P)[1])  # +1.7% within 2%
    over = inv(lines=[NormLine(index=0, quantity=D(10), unit_price=D("330.00"), amount=D("3300.00"))])
    assert "PRICE_MISMATCH" in codes(two_way_match(over, PO, _map((0, 1, 0.95)), P)[1])
    qty = inv(lines=[NormLine(index=0, quantity=D(12), unit_price=D("300.00"), amount=D("3600.00"))])
    assert "QTY_MISMATCH" in codes(two_way_match(qty, PO, _map((0, 1, 0.95)), P)[1])


def test_model_mapping_is_verified_not_trusted():
    two = inv(lines=[NormLine(index=0, quantity=D(1), unit_price=D("300")), NormLine(index=1, quantity=D(1), unit_price=D("300"))])
    assert "LINE_MAPPING_UNCERTAIN" in codes(two_way_match(two, PO, _map((0, 1, .99), (1, 1, .99)), P)[1])  # same PO line twice
    assert "LINE_MAPPING_UNCERTAIN" in codes(two_way_match(inv(), PO, _map((0, 1, 0.5)), P)[1])  # below floor
    assert "LINE_UNMATCHED" in codes(two_way_match(inv(), PO, _map((0, 99, 0.99)), P)[1])  # invented PO line


def test_policy_thresholds():
    clean = [CheckResult(rule_id="R", name="x", passed=True, message="ok")]
    assert decide(clean, inv(total=D("4999.99")), P).outcome == Outcome.AUTO_APPROVE
    hv = decide(clean, inv(total=D("5000.00")), P)
    assert hv.outcome == Outcome.NEEDS_REVIEW and hv.required_role == "ap_manager"
    big = decide(clean, inv(total=D("60000")), P)
    assert big.required_role == "controller" and big.approvals_required == 2
    bank = [CheckResult(rule_id="R-VEN-05", name="b", passed=False, code="BANK_ACCOUNT_CHANGED", message="x")]
    d = decide(bank, inv(total=D("100")), P)
    assert d.outcome == Outcome.NEEDS_REVIEW and d.required_role == "controller"  # min_role escalation
    dup = [CheckResult(rule_id="R-DUP-01", name="d", passed=False, code="DUPLICATE_EXACT", message="x")]
    assert decide(dup, inv(), P).outcome == Outcome.AUTO_REJECT
    assert decide(clean, inv(total=None), P).outcome == Outcome.NEEDS_REVIEW  # unknown amount never auto
