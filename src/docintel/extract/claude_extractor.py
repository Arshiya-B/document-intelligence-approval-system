"""Claude vision extractor: page image + positioned tokens -> fields with confidence and provenance.

The model is asked to COPY what is printed, never to compute or repair it (e.g. it must not derive an
obscured total from subtotal + tax). Code then verifies provenance: the token ids the model cites must
actually contain the value it returned, otherwise confidence is cut and the field goes to a human.
"""
from __future__ import annotations

import base64
import os
import time
from typing import Optional

from pydantic import BaseModel
from rapidfuzz import fuzz

from docintel.extract.base import ExtractionError, failed_extraction
from docintel.ingest.layout import bbox_of, group_lines, page_png_bytes
from docintel.models import ExtractedField, ExtractedInvoice, ExtractedLine, HEADER_FIELDS, PageLayout

PROMPT_VERSION = "extract-v2"
DEFAULT_MODEL = "claude-opus-5-5"

SYSTEM = """You read supplier invoices for an accounts-payable team. Your output is checked by code and
low-confidence fields are sent to a human reviewer, so honest confidence matters more than completeness.

Rules:
- Copy each value exactly as printed (keep currency symbols, separators and date format). Do not
  normalise, translate, compute or correct anything. If a total is obscured, do not derive it from
  subtotal + tax; report it as unreadable.
- vendor_name is the company that issued the invoice (the seller), not the bill-to / ship-to customer.
- po_number is the buyer's purchase order reference, if printed. bank_account is the seller's remit-to
  account / IBAN. vendor_tax_id is the seller's tax / VAT / EIN number.
- token_ids: the ids of the layout tokens that contain the value (from the token list). Empty if the
  value is not in the token list.
- confidence (0-1): your probability that value is exactly right. Below 0.5 if any character is
  smudged, blurred or guessed. For a field that is not on the document, set value to null and use
  confidence for how sure you are that it is truly absent (low if the page is too damaged to tell).
- payment_method is how the seller asks to be paid (e.g. "ACH", "Wire", "Crypto"); payment_reference is
  any transaction / payment reference id printed. Copy both exactly, including any trailing dashes.
- lines: one entry per invoice line item, top to bottom, with sku (if printed), description,
  quantity, unit_price and amount."""


class _F(BaseModel):
    value: Optional[str]
    confidence: float
    token_ids: list[int]


class _Line(BaseModel):
    sku: _F
    description: _F
    quantity: _F
    unit_price: _F
    amount: _F


class _Invoice(BaseModel):
    vendor_name: _F
    vendor_tax_id: _F
    invoice_number: _F
    invoice_date: _F
    po_number: _F
    currency: _F
    subtotal: _F
    tax: _F
    total: _F
    bank_account: _F
    payment_method: _F
    payment_reference: _F
    lines: list[_Line]


def make_client():
    import anthropic

    return anthropic.Anthropic()


def call_claude(client, model: str, system: str, content: list[dict], schema: type[BaseModel], *,
                effort: str = "medium", max_tokens: int = 16000):
    """One structured-output call. Any failure raises ExtractionError so the caller can fail closed."""
    import anthropic

    client = client or make_client()
    try:
        resp = client.beta.messages.parse(
            model=model, max_tokens=max_tokens, system=system,
            messages=[{"role": "user", "content": content}],
            output_format=schema, output_config={"effort": effort},
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
        )
    except anthropic.RateLimitError as e:
        raise ExtractionError(f"rate limited: {e}") from e
    except anthropic.APIStatusError as e:
        raise ExtractionError(f"API error {e.status_code}: {e.message}") from e
    except anthropic.APIConnectionError as e:
        raise ExtractionError(f"connection error: {e}") from e
    if resp.stop_reason == "refusal":
        raise ExtractionError("model declined the request")
    if resp.stop_reason == "max_tokens":
        raise ExtractionError("output truncated (max_tokens)")
    if resp.parsed_output is None:
        raise ExtractionError("no structured output returned")
    return resp.parsed_output


def _layout_text(layout: PageLayout) -> str:
    rows = []
    for line in group_lines(layout.tokens):
        rows.append(" ".join(f"[{t.id}]{t.text}" for t in line) + f"   (y={line[0].top:.0f})")
    return "\n".join(rows)


class ClaudeExtractor:
    name = "claude-vision"

    def __init__(self, model: str | None = None, client=None):
        self.model = model or os.environ.get("CLAUDE_MODEL", DEFAULT_MODEL)
        self.client = client

    def extract(self, layout: PageLayout) -> ExtractedInvoice:
        t0 = time.perf_counter()
        img = base64.standard_b64encode(page_png_bytes(layout)).decode()
        tokens_txt = _layout_text(layout) if layout.tokens else "(no text layer; read from the image)"
        content = [
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": img}},
            {"type": "text", "text": "Layout tokens as [id]text, grouped by visual line (top to bottom). "
                                     "OCR text may contain errors; trust the image when they disagree.\n\n"
                                     + tokens_txt + "\n\nExtract the invoice."},
        ]
        try:
            out: _Invoice = call_claude(self.client, self.model, SYSTEM, content, _Invoice, effort="medium")
        except ExtractionError as e:
            inv = failed_extraction(layout, self.name, str(e), self.model)
            inv.latency_ms = (time.perf_counter() - t0) * 1000
            return inv

        tok = {t.id: t for t in layout.tokens}
        notes: list[str] = []

        def conv(name: str, f: _F) -> ExtractedField:
            conf = max(0.0, min(1.0, f.confidence))
            cited = [tok[i] for i in f.token_ids if i in tok]
            src = " ".join(t.text for t in cited) if cited else None
            if f.value is not None and layout.tokens:
                if not cited:
                    conf = min(conf, 0.6)
                    notes.append(f"{name}: no supporting tokens cited")
                elif fuzz.partial_ratio(f.value.replace(" ", ""), (src or "").replace(" ", "")) < 75:
                    conf = min(conf, 0.5)
                    notes.append(f"{name}: value {f.value!r} not supported by cited tokens {src!r}")
            return ExtractedField(value=f.value, confidence=round(conf, 3), bbox=bbox_of(cited), source_text=src,
                                  token_ids=[t.id for t in cited])

        fields = {name: conv(name, getattr(out, name)) for name in HEADER_FIELDS}
        lines = [ExtractedLine(**{a: conv(f"line{i}.{a}", getattr(l, a))
                                  for a in ("sku", "description", "quantity", "unit_price", "amount")})
                 for i, l in enumerate(out.lines)]
        return ExtractedInvoice(doc_id=layout.doc_id, fields=fields, lines=lines, extractor=self.name,
                                model=self.model, prompt_version=PROMPT_VERSION, notes=notes,
                                latency_ms=(time.perf_counter() - t0) * 1000)
