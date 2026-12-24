"""Offline, layout-aware heuristic extractor (no API key needed).

Reads tokens from a PDF text layer, an OCR sidecar, or local OCR of an image (ingest/ocr.py). It works only from
token positions: it groups words into visual lines and segments, finds label phrases ("Invoice No:",
"Inv #", "Reference:"...), and reads the value either to the right of the label or directly below it.
Line items come from the table whose header row has known column names; each word is assigned to a
column by x-position. Confidence = OCR confidence of the value tokens x a penalty for the read pattern.
"""
from __future__ import annotations

import re
import time

from docintel.extract.normalize import currency_from_amount
from docintel.ingest.layout import bbox_of, group_lines
from docintel.models import ExtractedField, ExtractedInvoice, ExtractedLine, HEADER_FIELDS, PageLayout, Token

# Label patterns in priority order (earlier = more specific). Matched against a segment's leading words.
LABELS: dict[str, list[str]] = {
    "invoice_number": [r"invoice (no|number|#)\.?", r"inv\.? ?#", r"reference"],
    "invoice_date": [r"invoice date", r"issued", r"date"],
    "po_number": [r"po (number|no\.?|#)", r"purchase order( no\.?)?", r"order ref\.?"],
    "currency": [r"currency"],
    "vendor_tax_id": [r"tax id", r"vat reg\.?( no\.?)?", r"tax number", r"ein"],
    "bank_account": [r"bank account", r"iban", r"remit to account"],
    "subtotal": [r"sub-?total", r"net amount", r"net"],
    "tax": [r"(sales )?tax \(?[\d.]+ ?%\)?", r"vat \(?[\d.]+ ?%\)?", r"tax", r"vat"],
    "total": [r"total due", r"amount due", r"total amount", r"invoice total", r"total"],
    "payment_method": [r"payment method", r"pay(ment)? by", r"method"],
    "payment_reference": [r"transaction (id|no\.?|#)", r"payment ref(erence)?", r"txn (id|#)"],
}
COLUMN_TYPES = {
    "sku": ["sku", "article", "item no", "part no"],
    "description": ["description", "item", "details"],
    "quantity": ["qty", "quantity"],
    "unit_price": ["unit price", "rate", "price"],
    "amount": ["amount", "line total", "total", "ext. price"],
    "pos": ["pos", "#", "line"],
}
SEGMENT_GAP = 14.0  # points of whitespace that separate two phrases on the same line


def _segments(line: list[Token]) -> list[list[Token]]:
    segs: list[list[Token]] = [[line[0]]]
    for t in line[1:]:
        if t.x0 - segs[-1][-1].x1 > SEGMENT_GAP:
            segs.append([t])
        else:
            segs[-1].append(t)
    return segs


def _text(tokens: list[Token]) -> str:
    return " ".join(t.text for t in tokens)


def _clean_label(s: str) -> str:
    return re.sub(r"\s+", " ", s.lower().strip().rstrip(":").strip())


def _drop_icon_glyphs(tokens: list[Token]) -> list[Token]:
    """A trailing lone character read with lower confidence than the text before it is almost always a logo or
    icon next to the value (e.g. a Bitcoin symbol OCR'd as 'B'), not part of the value."""
    while len(tokens) > 1 and len(tokens[-1].text) == 1 and tokens[-1].conf < min(t.conf for t in tokens[:-1]) - 0.1:
        tokens = tokens[:-1]
    return tokens


def _field(tokens: list[Token], penalty: float = 1.0) -> ExtractedField:
    tokens = _drop_icon_glyphs(tokens)
    if not tokens:
        return ExtractedField()
    return ExtractedField(value=_text(tokens), confidence=round(min(t.conf for t in tokens) * penalty, 3),
                          page=tokens[0].page, bbox=bbox_of(tokens), source_text=_text(tokens),
                          token_ids=[t.id for t in tokens])


class MockExtractor:
    name = "local-layout-heuristic"

    def extract(self, layout: PageLayout) -> ExtractedInvoice:
        t0 = time.perf_counter()
        fields: dict[str, ExtractedField] = {}
        if not layout.tokens:
            inv = ExtractedInvoice(doc_id=layout.doc_id, extractor=self.name,
                                   fields={f: ExtractedField() for f in HEADER_FIELDS},
                                   notes=["no text layer or OCR tokens; offline extractor cannot read pixels"])
            inv.latency_ms = (time.perf_counter() - t0) * 1000
            return inv

        lines = group_lines(layout.tokens)
        seg_lines = [_segments(l) for l in lines]
        readable = sum(t.conf for t in layout.tokens) / len(layout.tokens) > 0.8

        # ---- header fields via label -> value
        candidates: dict[str, list[tuple[tuple, ExtractedField]]] = {}
        for li, segs in enumerate(seg_lines):
            for si, seg in enumerate(segs):
                hit = self._match_label(seg)
                if not hit:
                    continue
                fname, prio, k = hit
                if k < len(seg):  # value inline in the same phrase ("Remit to account: US29 ...")
                    candidates.setdefault(fname, []).append(((prio, 0), _field(seg[k:])))
                elif (si + 1 < len(segs) and segs[si + 1][0].x0 - seg[-1].x1 < 260
                      and not self._match_label(segs[si + 1])):  # a neighbouring label is not a value
                    candidates.setdefault(fname, []).append(((prio, 0), _field(segs[si + 1])))
                else:
                    below = self._value_below(seg, seg_lines, li)
                    if below:
                        candidates.setdefault(fname, []).append(((prio, 1), _field(below, 0.97)))
        for fname, cands in candidates.items():
            fields[fname] = sorted(cands, key=lambda c: c[0])[0][1]

        # ---- vendor name: the largest text near the top that isn't the document title
        top = [t for t in layout.tokens if t.top < layout.height * 0.2]
        titles = {"invoice", "tax invoice", "rechnung"}
        best: list[Token] = []
        for segs in seg_lines:
            for seg in segs:
                if seg[0].top >= layout.height * 0.2 or _clean_label(_text(seg)) in titles:
                    continue
                if not best or seg[0].size > best[0].size:
                    best = seg
        if best and top:
            fields["vendor_name"] = _field(best)

        if "currency" not in fields and fields.get("total") and fields["total"].value:
            cur = currency_from_amount(fields["total"].value)
            if cur:
                f = fields["total"].model_copy()
                fields["currency"] = ExtractedField(value=cur, confidence=round(f.confidence * 0.95, 3),
                                                    bbox=f.bbox, source_text=f.source_text, token_ids=f.token_ids)

        # Absent labels: confident absence on a readable page, unknown otherwise.
        for f in HEADER_FIELDS:
            fields.setdefault(f, ExtractedField(value=None, confidence=0.9 if readable else 0.0))

        items = self._line_items(lines)
        inv = ExtractedInvoice(doc_id=layout.doc_id, fields=fields, lines=items, extractor=self.name)
        inv.latency_ms = (time.perf_counter() - t0) * 1000
        return inv

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _match_label(seg: list[Token]) -> tuple[str, int, int] | None:
        for k in range(min(4, len(seg)), 0, -1):  # longest label first
            phrase = _clean_label(_text(seg[:k]))
            for fname, pats in LABELS.items():
                for prio, pat in enumerate(pats):
                    # OCR frequently drops the space between label words ("InvoiceDate", "TaxID")
                    if re.fullmatch(pat.replace(" ", " ?"), phrase):
                        return fname, prio, k
        return None

    @staticmethod
    def _value_below(label: list[Token], seg_lines: list[list[list[Token]]], li: int) -> list[Token] | None:
        lx0, lbottom = label[0].x0, max(t.bottom for t in label)
        for segs in seg_lines[li + 1: li + 3]:
            for seg in segs:
                if seg[0].top - lbottom > 22:
                    return None
                if abs(seg[0].x0 - lx0) < 12:
                    return seg
        return None

    def _line_items(self, lines: list[list[Token]]) -> list[ExtractedLine]:
        header_idx, columns = None, []
        for i, line in enumerate(lines):
            cols, j = [], 0
            while j < len(line):  # word-level: header names may sit closer together than SEGMENT_GAP
                two = _clean_label(_text(line[j:j + 2])) if j + 1 < len(line) else None
                if two and self._column_type(two) and line[j + 1].x0 - line[j].x1 < 8:
                    cols.append((line[j].x0, self._column_type(two)))
                    j += 2
                    continue
                ctype = self._column_type(_clean_label(line[j].text))
                if ctype:
                    cols.append((line[j].x0, ctype))
                j += 1
            if len(cols) >= 3 and any(c[1] == "quantity" for c in cols):
                header_idx, columns = i, sorted(cols)
                break
        if header_idx is None:
            return []
        items: list[ExtractedLine] = []
        prev_bottom = max(t.bottom for t in lines[header_idx])
        for line in lines[header_idx + 1:]:
            if line[0].top - prev_bottom > 30:
                break
            if self._match_label(_segments(line)[0]) or any(self._match_label(s) for s in _segments(line)):
                break  # reached the totals block
            cells: dict[str, list[Token]] = {}
            for t in line:
                ctype = None
                for x0, ct in columns:
                    if t.x0 + 8 >= x0:
                        ctype = ct
                cells.setdefault(ctype or "description", []).append(t)
            if "quantity" not in cells and "amount" not in cells:
                break
            prev_bottom = max(t.bottom for t in line)
            items.append(ExtractedLine(**{k: _field(v) for k, v in cells.items() if k != "pos"}))
        return items

    @staticmethod
    def _column_type(label: str) -> str | None:
        squashed = label.replace(" ", "")
        for ctype, names in COLUMN_TYPES.items():
            if label in names or squashed in {n.replace(" ", "") for n in names}:
                return ctype
        return None
