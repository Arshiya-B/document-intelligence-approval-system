"""DETERMINISTIC 2-way match: PO existence/ownership, then each mapped line within tolerance."""
from __future__ import annotations

from decimal import Decimal

from docintel.config import Policy
from docintel.master import MasterData
from docintel.models import CheckResult, LineMatch, MappingProposal, NormalizedInvoice, PurchaseOrder


def check_po(norm: NormalizedInvoice, vendor_id: str | None, master: MasterData,
             po_field_readable: bool) -> tuple[PurchaseOrder | None, list[CheckResult]]:
    if not norm.po_number:
        if not po_field_readable:
            return None, [CheckResult(rule_id="R-PO-01", name="PO reference", passed=True,
                                      message="skipped: PO field unreadable (flagged by R-EXT)",
                                      evidence={"skipped": True})]
        return None, [CheckResult(rule_id="R-PO-01", name="PO reference", passed=False, code="PO_MISSING",
                                  field="po_number", message="invoice carries no purchase order reference; "
                                  "non-PO spend needs budget-owner approval", evidence={})]
    po = master.po(norm.po_number)
    if po is None:
        return None, [CheckResult(rule_id="R-PO-02", name="PO exists", passed=False, code="PO_NOT_FOUND",
                                  field="po_number", message=f"{norm.po_number} does not exist in the ERP",
                                  evidence={"po_number": norm.po_number})]
    checks = [CheckResult(rule_id="R-PO-02", name="PO exists", passed=True, field="po_number",
                          message=f"{po.po_number} found ({len(po.lines)} lines, total {po.total})",
                          evidence={"po_number": po.po_number, "po_total": str(po.total)})]
    owner_ok = vendor_id is not None and po.vendor_id == vendor_id
    checks.append(CheckResult(rule_id="R-PO-03", name="PO belongs to vendor", passed=owner_ok,
                              code=None if owner_ok else "PO_VENDOR_MISMATCH", field="po_number",
                              message=(f"{po.po_number} issued to {po.vendor_id}" if owner_ok else
                                       f"{po.po_number} issued to {po.vendor_id}, invoice vendor is "
                                       f"{vendor_id or 'unidentified'}"),
                              evidence={"po_vendor": po.vendor_id, "invoice_vendor": vendor_id}))
    open_ok = po.status == "open"
    checks.append(CheckResult(rule_id="R-PO-04", name="PO open", passed=open_ok, code=None if open_ok else "PO_CLOSED",
                              field="po_number", message=f"{po.po_number} status {po.status}",
                              evidence={"status": po.status}))
    return po, checks


def two_way_match(norm: NormalizedInvoice, po: PurchaseOrder, proposal: MappingProposal,
                  policy: Policy) -> tuple[list[LineMatch], list[CheckResult]]:
    m = policy["matching"]
    floor, pct, abs_tol = m["mapping_score_floor"], Decimal(str(m["price_tolerance_pct"])), Decimal(str(m["price_tolerance_abs"]))
    po_lines = {l.line_no: l for l in po.lines}
    checks: list[CheckResult] = []
    matches: list[LineMatch] = []
    seen: dict[int, int] = {}
    for mp in proposal.mappings:
        ln = norm.lines[mp.invoice_line]
        lm = LineMatch(invoice_line=mp.invoice_line, po_line_no=mp.po_line_no, mapping_score=mp.score,
                       invoice_qty=ln.quantity, invoice_price=ln.unit_price)
        matches.append(lm)
        tag = f"line {mp.invoice_line + 1}"
        if mp.po_line_no is None or mp.po_line_no not in po_lines:
            checks.append(CheckResult(rule_id="R-MAT-01", name=f"{tag} mapped to PO", passed=False,
                                      code="LINE_UNMATCHED", line=mp.invoice_line, field=f"line{mp.invoice_line}.description",
                                      message=f"{tag} ({ln.description!r}) has no corresponding line on {po.po_number}",
                                      evidence={"rationale": mp.rationale}))
            continue
        if mp.po_line_no in seen:
            checks.append(CheckResult(rule_id="R-MAT-01", name=f"{tag} mapped to PO", passed=False,
                                      code="LINE_MAPPING_UNCERTAIN", line=mp.invoice_line,
                                      message=f"{tag} and line {seen[mp.po_line_no] + 1} both claim PO line "
                                              f"{mp.po_line_no}", evidence={}))
            continue
        seen[mp.po_line_no] = mp.invoice_line
        pl = po_lines[mp.po_line_no]
        lm.po_qty, lm.po_price = pl.quantity, pl.unit_price
        ok_map = mp.score >= floor
        checks.append(CheckResult(rule_id="R-MAT-02", name=f"{tag} mapping confidence", passed=ok_map,
                                  code=None if ok_map else "LINE_MAPPING_UNCERTAIN", line=mp.invoice_line,
                                  field=f"line{mp.invoice_line}.description",
                                  message=f"{tag} -> PO line {pl.line_no} ({pl.description!r}) score {mp.score:.2f}"
                                          + ("" if ok_map else f" < {floor}; reviewer must confirm the pairing"),
                                  evidence={"invoice_description": ln.description, "po_description": pl.description,
                                            "score": mp.score, "floor": floor, "rationale": mp.rationale}))
        if ln.quantity is not None:
            qty_ok = ln.quantity <= pl.quantity if m["quantity_rule"] == "not_exceed" else ln.quantity == pl.quantity
            lm.qty_ok = qty_ok
            checks.append(CheckResult(rule_id="R-MAT-03", name=f"{tag} quantity", passed=qty_ok,
                                      code=None if qty_ok else "QTY_MISMATCH", line=mp.invoice_line,
                                      field=f"line{mp.invoice_line}.quantity",
                                      message=f"{tag} quantity {ln.quantity} vs PO {pl.quantity} "
                                              f"(rule: {m['quantity_rule']})",
                                      evidence={"invoice_qty": str(ln.quantity), "po_qty": str(pl.quantity),
                                                "rule": m["quantity_rule"]}))
        if ln.unit_price is not None:
            tol = max(pl.unit_price * pct / 100, abs_tol)
            diff = ln.unit_price - pl.unit_price
            price_ok = abs(diff) <= tol
            lm.price_ok = price_ok
            pct_diff = (diff / pl.unit_price * 100).quantize(Decimal("0.1"))
            checks.append(CheckResult(rule_id="R-MAT-04", name=f"{tag} unit price", passed=price_ok,
                                      code=None if price_ok else "PRICE_MISMATCH", line=mp.invoice_line,
                                      field=f"line{mp.invoice_line}.unit_price",
                                      message=f"{tag} unit price {ln.unit_price} vs PO {pl.unit_price} "
                                              f"({pct_diff:+}%, tolerance ±{tol.quantize(Decimal('0.01'))})",
                                      evidence={"invoice_price": str(ln.unit_price), "po_price": str(pl.unit_price),
                                                "diff_pct": str(pct_diff), "tolerance": str(tol)}))
    if norm.subtotal is not None:
        limit = po.total * (1 + Decimal(str(m["po_total_tolerance_pct"])) / 100)
        ok = norm.subtotal <= limit
        checks.append(CheckResult(rule_id="R-MAT-05", name="invoice within PO value", passed=ok,
                                  code=None if ok else "PO_TOTAL_EXCEEDED", field="subtotal",
                                  message=f"invoice subtotal {norm.subtotal} vs PO total {po.total} "
                                          f"(limit {limit.quantize(Decimal('0.01'))})",
                                  evidence={"subtotal": str(norm.subtotal), "po_total": str(po.total)}))
    return matches, checks
