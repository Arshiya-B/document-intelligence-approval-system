"""Extractor interface. Extractors PROPOSE field values with confidence and provenance; they never decide."""
from __future__ import annotations

from typing import Protocol

from docintel.models import ExtractedField, ExtractedInvoice, HEADER_FIELDS, PageLayout


class ExtractionError(RuntimeError):
    """Raised when an extractor cannot produce output (API error, refusal, truncation)."""


class Extractor(Protocol):
    name: str

    def extract(self, layout: PageLayout) -> ExtractedInvoice: ...


def failed_extraction(layout: PageLayout, extractor: str, reason: str, model: str | None = None) -> ExtractedInvoice:
    """Fail closed: every field gets confidence 0, so policy routes the invoice to a human."""
    return ExtractedInvoice(
        doc_id=layout.doc_id, extractor=extractor, model=model,
        fields={f: ExtractedField(value=None, confidence=0.0) for f in HEADER_FIELDS},
        lines=[], notes=[f"extraction failed: {reason}"],
    )
