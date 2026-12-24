"""Claude-backed line mapper: semantic matching of invoice lines to PO lines."""
from __future__ import annotations

import json
import os
import time
from typing import Optional

from pydantic import BaseModel

from docintel.extract.base import ExtractionError
from docintel.extract.claude_extractor import call_claude
from docintel.models import LineMapping, MappingProposal, NormalizedInvoice, PurchaseOrder

PROMPT_VERSION = "map-v1"

SYSTEM = """You match supplier invoice lines to purchase order lines for an accounts-payable team.

Decide, for each invoice line, which PO line describes the same goods or service. Judge by what the item
is (product type, specification, size, part number), not by price or quantity: price and quantity
differences are checked separately by deterministic code, and an over-billed line must still be mapped
to the PO line it bills against. Each PO line can be used at most once. Use null when no PO line is the
same item; never force a match.

score is your probability (0-1) that the pairing is correct. Use >= 0.9 only when the item identity is
unambiguous. rationale is one short sentence naming the evidence."""


class _MapOut(BaseModel):
    invoice_line: int
    po_line_no: Optional[int]
    score: float
    rationale: str


class _MapResult(BaseModel):
    mappings: list[_MapOut]


class ClaudeLineMapper:
    name = "claude-line-mapper"

    def __init__(self, model: str | None = None, client=None):
        self.model = model or os.environ.get("CLAUDE_MODEL", "claude-opus-5-5")
        self.client = client

    def propose(self, norm: NormalizedInvoice, po: PurchaseOrder) -> MappingProposal:
        t0 = time.perf_counter()
        inv = [{"invoice_line": l.index, "sku": l.sku, "description": l.description,
                "quantity": str(l.quantity) if l.quantity is not None else None,
                "unit_price": str(l.unit_price) if l.unit_price is not None else None} for l in norm.lines]
        pol = [{"po_line_no": l.line_no, "sku": l.sku, "description": l.description, "quantity": str(l.quantity),
                "unit_price": str(l.unit_price)} for l in po.lines]
        user = (f"PO {po.po_number} lines:\n{json.dumps(pol, indent=1)}\n\n"
                f"Invoice lines:\n{json.dumps(inv, indent=1)}\n\nReturn one mapping per invoice line.")
        parsed = call_claude(self.client, self.model, SYSTEM, [{"type": "text", "text": user}], _MapResult,
                             effort="medium", max_tokens=8000)
        valid_po = {l.line_no for l in po.lines}
        by_line = {m.invoice_line: m for m in parsed.mappings}
        mappings = []
        for l in norm.lines:
            m = by_line.get(l.index)
            if m is None:
                mappings.append(LineMapping(invoice_line=l.index, po_line_no=None, score=0.0,
                                            rationale="model returned no mapping for this line"))
                continue
            pno = m.po_line_no if m.po_line_no in valid_po else None  # code rejects invented PO lines
            mappings.append(LineMapping(invoice_line=l.index, po_line_no=pno,
                                        score=max(0.0, min(1.0, m.score)) if pno else 0.0,
                                        rationale=m.rationale if pno or m.po_line_no is None
                                        else f"model cited non-existent PO line {m.po_line_no}"))
        return MappingProposal(mapper=self.name, model=self.model, mappings=mappings,
                               latency_ms=(time.perf_counter() - t0) * 1000)


__all__ = ["ClaudeLineMapper", "ExtractionError", "PROMPT_VERSION"]
