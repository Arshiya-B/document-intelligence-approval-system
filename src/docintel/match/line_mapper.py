"""PROBABILISTIC: propose which invoice line corresponds to which PO line.

Mappers only *propose* pairs with a score and rationale. They are told not to judge price or
quantity: whether the pair is within tolerance is decided by match/two_way.py.
"""
from __future__ import annotations

import re
import time
from typing import Protocol

from rapidfuzz import fuzz

from docintel.models import LineMapping, MappingProposal, NormalizedInvoice, PurchaseOrder


class LineMapper(Protocol):
    name: str

    def propose(self, norm: NormalizedInvoice, po: PurchaseOrder) -> MappingProposal: ...


_SKU_RE = re.compile(r"\b[A-Z]{3}-\d{4}\b")


def _sku_of(line) -> str | None:
    if line.sku:
        return line.sku.strip().upper()
    m = _SKU_RE.search(line.description or "")
    return m.group(0) if m else None


class FuzzyLineMapper:
    """Offline mapper: SKU equality, else text similarity blended with price/qty closeness.

    It has no understanding of meaning, so reworded descriptions ("Notebook computer 14in" vs
    "Laptop 14in") get low scores and go to a human. That is the gap the Claude mapper closes.
    """

    name = "fuzzy-sku-text"

    def propose(self, norm: NormalizedInvoice, po: PurchaseOrder) -> MappingProposal:
        t0 = time.perf_counter()
        scored = []
        for ln in norm.lines:
            sku = _sku_of(ln)
            for pl in po.lines:
                if sku and sku == pl.sku.upper():
                    scored.append((0.98, ln.index, pl.line_no, f"SKU {sku} matches PO line {pl.line_no}"))
                    continue
                text = fuzz.token_set_ratio((ln.description or "").lower(), pl.description.lower()) / 100
                price = 1 - min(1.0, abs(float(ln.unit_price - pl.unit_price)) / float(pl.unit_price)) \
                    if ln.unit_price is not None else 0.0
                qty = 1 - min(1.0, abs(float(ln.quantity - pl.quantity)) / float(pl.quantity)) \
                    if ln.quantity is not None else 0.0
                score = 0.6 * text + 0.25 * price + 0.15 * qty
                scored.append((score, ln.index, pl.line_no,
                               f"text {text:.2f}, price closeness {price:.2f}, qty closeness {qty:.2f}"))
        used_inv, used_po, maps = set(), set(), {}
        for score, i, pno, why in sorted(scored, key=lambda s: -s[0]):  # greedy one-to-one assignment
            if i in used_inv or pno in used_po or score < 0.35:
                continue
            used_inv.add(i); used_po.add(pno)
            maps[i] = LineMapping(invoice_line=i, po_line_no=pno, score=round(score, 3), rationale=why)
        mappings = [maps.get(ln.index) or LineMapping(invoice_line=ln.index, po_line_no=None, score=0.0,
                                                      rationale="no PO line resembles this item")
                    for ln in norm.lines]
        return MappingProposal(mapper=self.name, mappings=mappings, latency_ms=(time.perf_counter() - t0) * 1000)
