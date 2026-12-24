"""Layout-aware ingestion: turn a document into positioned tokens + a page image.

* Born-digital PDF -> pdfplumber words with bounding boxes and font size.
* Image / scan    -> tokens from an OCR sidecar (`<name>.ocr.json`) when present (the synthetic
                     generator writes these to simulate a noisy OCR engine); otherwise local OCR
                     (RapidOCR, ingest/ocr.py) reads the pixels.
"""
from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path

from PIL import Image

from docintel.models import PageLayout, Token

RENDER_SCALE = 2.0  # PDF points -> pixels for rendered images (144 dpi)


def load_layout(path: str | Path) -> PageLayout:
    path = Path(path)
    doc_id = path.stem
    if path.suffix.lower() == ".pdf":
        import pdfplumber

        with pdfplumber.open(path) as pdf:
            page = pdf.pages[0]
            words = page.extract_words(extra_attrs=["size"], keep_blank_chars=False, use_text_flow=False)
            tokens = [
                Token(id=i, text=w["text"], x0=w["x0"], top=w["top"], x1=w["x1"], bottom=w["bottom"],
                      size=round(float(w.get("size", 10)), 1))
                for i, w in enumerate(words)
            ]
            return PageLayout(doc_id=doc_id, source_path=str(path), kind="pdf", width=float(page.width),
                              height=float(page.height), tokens=tokens, image_scale=RENDER_SCALE,
                              ocr_engine="pdf-text-layer")

    img = Image.open(path)
    sidecar = path.with_suffix(".ocr.json")
    if sidecar.exists():
        data = json.loads(sidecar.read_text())
        tokens = [Token(**t) for t in data["tokens"]]
        return PageLayout(doc_id=doc_id, source_path=str(path), kind="image", width=data["width"],
                          height=data["height"], tokens=tokens, image_scale=data.get("image_scale", 1.0),
                          ocr_engine=data.get("engine", "sidecar"))
    try:  # no sidecar: run local OCR on the pixels
        from docintel.ingest.ocr import ocr_tokens

        tokens, w, h, scale = ocr_tokens(path)
        return PageLayout(doc_id=doc_id, source_path=str(path), kind="image", width=w, height=h, tokens=tokens,
                          image_scale=scale, ocr_engine="rapidocr")
    except Exception as e:  # OCR unavailable -> empty layout; pipeline reports "no text could be read"
        return PageLayout(doc_id=doc_id, source_path=str(path), kind="image", width=img.width, height=img.height,
                          tokens=[], image_scale=1.0, ocr_engine=f"unavailable: {e}")


def render_page(layout: PageLayout) -> Image.Image:
    """Page image used for the vision model and for reviewer highlighting."""
    path = Path(layout.source_path)
    if layout.kind == "pdf":
        import pypdfium2 as pdfium

        pdf = pdfium.PdfDocument(str(path))
        try:
            return pdf[0].render(scale=RENDER_SCALE).to_pil().convert("RGB")
        finally:
            pdf.close()
    return Image.open(path).convert("RGB")


def page_png_bytes(layout: PageLayout, max_side: int = 1600) -> bytes:
    img = render_page(layout)
    if max(img.size) > max_side:
        img.thumbnail((max_side, max_side))
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def group_lines(tokens: list[Token], y_tol: float = 3.0) -> list[list[Token]]:
    """Cluster tokens into visual lines by vertical centre, each sorted left-to-right."""
    lines: list[list[Token]] = []
    for t in sorted(tokens, key=lambda t: ((t.top + t.bottom) / 2, t.x0)):
        cy = (t.top + t.bottom) / 2
        if lines:
            last = lines[-1]
            lcy = sum((x.top + x.bottom) / 2 for x in last) / len(last)
            if abs(cy - lcy) <= y_tol:
                last.append(t)
                continue
        lines.append([t])
    return [sorted(l, key=lambda t: t.x0) for l in lines]


def bbox_of(tokens: list[Token]) -> list[float] | None:
    if not tokens:
        return None
    return [min(t.x0 for t in tokens), min(t.top for t in tokens),
            max(t.x1 for t in tokens), max(t.bottom for t in tokens)]
