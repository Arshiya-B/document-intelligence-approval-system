"""Domain models.

Two kinds of data flow through the system and are kept apart on purpose:
  * PROPOSED data comes from probabilistic components (extractor, line mapper). It always carries a
    confidence and provenance (page, bbox, source text) and is never trusted directly.
  * DECIDED data comes from deterministic code (normalization, checks, policy). Every check emits a
    CheckResult with the rule id, inputs and tolerance it used, so the decision can be replayed.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, Field


# ---------------------------------------------------------------- layout
class Token(BaseModel):
    """One word on the page with its position (PDF points, top-left origin)."""

    id: int
    text: str
    x0: float
    top: float
    x1: float
    bottom: float
    size: float = 10.0
    conf: float = 1.0  # OCR confidence; 1.0 for born-digital text
    page: int = 0


class PageLayout(BaseModel):
    doc_id: str
    source_path: str
    kind: str  # "pdf" | "image"
    width: float
    height: float
    tokens: list[Token] = Field(default_factory=list)
    image_scale: float = 1.0  # pixels per layout unit in the rendered page image
    ocr_engine: str = "none"  # pdf-text-layer | rapidocr | simulated-ocr-v1 | unavailable: ...


# ---------------------------------------------------------------- proposed (probabilistic)
class ExtractedField(BaseModel):
    value: Optional[str] = None  # raw text as printed; parsing happens in deterministic code
    confidence: float = 0.0
    page: int = 0
    bbox: Optional[list[float]] = None  # [x0, top, x1, bottom]
    source_text: Optional[str] = None
    token_ids: list[int] = Field(default_factory=list)


class ExtractedLine(BaseModel):
    sku: ExtractedField = Field(default_factory=ExtractedField)
    description: ExtractedField = Field(default_factory=ExtractedField)
    quantity: ExtractedField = Field(default_factory=ExtractedField)
    unit_price: ExtractedField = Field(default_factory=ExtractedField)
    amount: ExtractedField = Field(default_factory=ExtractedField)


HEADER_FIELDS = [
    "vendor_name", "vendor_tax_id", "invoice_number", "invoice_date", "po_number",
    "currency", "subtotal", "tax", "total", "bank_account", "payment_method", "payment_reference",
]


class ExtractedInvoice(BaseModel):
    doc_id: str
    fields: dict[str, ExtractedField] = Field(default_factory=dict)
    lines: list[ExtractedLine] = Field(default_factory=list)
    extractor: str
    model: Optional[str] = None
    prompt_version: Optional[str] = None
    latency_ms: float = 0.0
    notes: list[str] = Field(default_factory=list)

    def f(self, name: str) -> ExtractedField:
        return self.fields.get(name) or ExtractedField()


class LineMapping(BaseModel):
    invoice_line: int
    po_line_no: Optional[int]
    score: float
    rationale: str = ""


class MappingProposal(BaseModel):
    mapper: str
    model: Optional[str] = None
    mappings: list[LineMapping] = Field(default_factory=list)
    latency_ms: float = 0.0


# ---------------------------------------------------------------- normalized (deterministic)
class NormLine(BaseModel):
    index: int
    sku: Optional[str] = None
    description: Optional[str] = None
    quantity: Optional[Decimal] = None
    unit_price: Optional[Decimal] = None
    amount: Optional[Decimal] = None


class NormalizedInvoice(BaseModel):
    vendor_name: Optional[str] = None
    vendor_tax_id: Optional[str] = None
    invoice_number: Optional[str] = None
    invoice_date: Optional[date] = None
    po_number: Optional[str] = None
    currency: Optional[str] = None
    subtotal: Optional[Decimal] = None
    tax: Optional[Decimal] = None
    total: Optional[Decimal] = None
    bank_account: Optional[str] = None
    payment_method: Optional[str] = None
    payment_reference: Optional[str] = None
    lines: list[NormLine] = Field(default_factory=list)
    parse_errors: dict[str, str] = Field(default_factory=dict)
    parse_warnings: dict[str, str] = Field(default_factory=dict)  # parsed, but meaning is uncertain


# ---------------------------------------------------------------- master data
class Vendor(BaseModel):
    vendor_id: str
    name: str
    aliases: list[str] = Field(default_factory=list)
    tax_id: str
    bank_account: str
    address: str = ""


class POLine(BaseModel):
    line_no: int
    sku: str
    description: str
    quantity: Decimal
    unit_price: Decimal


class PurchaseOrder(BaseModel):
    po_number: str
    vendor_id: str
    status: str = "open"  # open | closed
    currency: str = "USD"
    lines: list[POLine]

    @property
    def total(self) -> Decimal:
        return sum((l.quantity * l.unit_price for l in self.lines), Decimal("0"))


class LedgerEntry(BaseModel):
    vendor_id: str
    invoice_number: str
    invoice_date: date
    total: Decimal
    status: str = "paid"
    source: str = "ledger"


# ---------------------------------------------------------------- checks & decisions
class CheckResult(BaseModel):
    rule_id: str
    name: str
    passed: bool
    code: Optional[str] = None  # finding code when failed
    message: str
    evidence: dict[str, Any] = Field(default_factory=dict)
    field: Optional[str] = None  # links the finding to a highlighted field in the UI
    line: Optional[int] = None


class Outcome(str, Enum):
    AUTO_APPROVE = "AUTO_APPROVE"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    AUTO_REJECT = "AUTO_REJECT"  # payment blocked; a reviewer may override with a reason


class Decision(BaseModel):
    outcome: Outcome
    reasons: list[str]
    required_role: str
    approvals_required: int
    approval_basis: list[str] = Field(default_factory=list)  # step-by-step: why this approver level
    fired_rules: list[str]
    policy_version: str
    policy_hash: str


class VendorMatch(BaseModel):
    vendor_id: Optional[str] = None
    vendor_name: Optional[str] = None
    score: float = 0.0
    method: str = "none"


class LineMatch(BaseModel):
    invoice_line: int
    po_line_no: Optional[int]
    mapping_score: float
    qty_ok: Optional[bool] = None
    price_ok: Optional[bool] = None
    invoice_qty: Optional[Decimal] = None
    po_qty: Optional[Decimal] = None
    invoice_price: Optional[Decimal] = None
    po_price: Optional[Decimal] = None


class ProcessResult(BaseModel):
    ocr_engine: str = "none"
    codes: list[dict] = Field(default_factory=list)  # QR/barcodes found on the page
    invoice_id: str
    doc_id: str
    source_path: str
    extracted: ExtractedInvoice
    normalized: NormalizedInvoice
    vendor: VendorMatch
    po_number: Optional[str] = None
    mapping: Optional[MappingProposal] = None
    line_matches: list[LineMatch] = Field(default_factory=list)
    checks: list[CheckResult]
    decision: Decision
    timings_ms: dict[str, float]

    @property
    def findings(self) -> list[CheckResult]:
        return [c for c in self.checks if not c.passed]
