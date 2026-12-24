"""Local OCR for images that have no text layer (photos, scans, screenshots).

RapidOCR (PaddleOCR models on ONNX Runtime) runs fully offline. It returns one box per text phrase;
we split each phrase into word tokens with proportional x-positions so the layout heuristics can
separate labels from values ("Invoice #: INV-123" -> label "Invoice #:" + value "INV-123").

Coordinates are rescaled to a 612-unit-wide page (same scale as a US-letter PDF in points), so one set
of layout thresholds works for PDFs and images of any resolution.
"""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

from PIL import Image

from docintel.models import Token

PAGE_UNITS = 612.0


@lru_cache(maxsize=1)
def _engine():
    from rapidocr_onnxruntime import RapidOCR

    return RapidOCR()


def ocr_available() -> bool:
    try:
        _engine()
        return True
    except Exception:
        return False


def ocr_tokens(path: str | Path) -> tuple[list[Token], float, float, float]:
    """Returns (tokens, page_width_units, page_height_units, image_scale px-per-unit)."""
    img = Image.open(path)
    w, h = img.size
    scale = PAGE_UNITS / w
    result, _ = _engine()(str(path))
    tokens: list[Token] = []
    for box, text, conf in result or []:
        xs, ys = [p[0] for p in box], [p[1] for p in box]
        x0, x1, top, bottom = min(xs) * scale, max(xs) * scale, min(ys) * scale, max(ys) * scale
        # OCR often drops the space after a label colon ("Date:32/13/2026", "#:INV-1"); restore it when the
        # colon follows a letter or '#', so times like 10:30 are untouched.
        text = re.sub(r"(?<=[A-Za-z#]):(?=\S)", ": ", text)
        words = text.split()
        if not words:
            continue
        total_chars = len(text)
        cursor = 0
        for word in words:
            start = text.index(word, cursor)
            end = start + len(word)
            cursor = end
            tokens.append(Token(id=len(tokens), text=word,
                                x0=round(x0 + (x1 - x0) * start / total_chars, 2),
                                x1=round(x0 + (x1 - x0) * end / total_chars, 2),
                                top=round(top, 2), bottom=round(bottom, 2),
                                size=round(bottom - top, 1), conf=round(float(conf), 3)))
    return tokens, PAGE_UNITS, h * scale, 1 / scale


def detect_codes(img: Image.Image) -> list[dict]:
    """Find QR codes; report whether each one decodes. Present-but-undecodable is a tampering/damage signal."""
    try:
        import cv2
        import numpy as np
    except Exception:  # pragma: no cover
        return []
    arr = cv2.cvtColor(np.array(img.convert("RGB")), cv2.COLOR_RGB2BGR)
    det = cv2.QRCodeDetector()
    try:
        found, pts = det.detect(arr)
    except cv2.error:
        found, pts = False, None
    if not found or pts is None:
        # The detector needs most of the code intact. A badly damaged code still shows its three
        # "finder" squares (the nested squares in three corners), so look for those directly.
        box = _finder_pattern_box(arr)
        if box is None:
            return []
        return [{"type": "qr", "decoded": False, "value": None, "bbox_px": box,
                 "note": "located by its corner finder patterns; data area too damaged for the decoder"}]
    pts = pts.reshape(-1, 2)
    xs, ys = pts[:, 0], pts[:, 1]
    # reject degenerate detections (lines of text sometimes trigger tiny false positives)
    if xs.max() - xs.min() < 40 or ys.max() - ys.min() < 40:
        return []
    try:
        value, _, _ = det.detectAndDecode(arr)
    except cv2.error:
        value = ""
    return [{"type": "qr", "decoded": bool(value), "value": value or None,
             "bbox_px": [float(xs.min()), float(ys.min()), float(xs.max()), float(ys.max())]}]


def _finder_pattern_box(bgr) -> list[float] | None:
    """Locate a QR code by its three finder patterns (square inside square inside square), even if the data
    modules are destroyed. Returns the bounding box in pixels, or None."""
    import cv2
    import numpy as np

    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    _, bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    contours, hier = cv2.findContours(bw, cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE)
    if hier is None:
        return None
    hier = hier[0]
    cands = []
    for i, c in enumerate(contours):
        child = hier[i][2]
        if child < 0 or hier[child][2] < 0:  # need two levels of nesting
            continue
        x, y, w, h = cv2.boundingRect(c)
        if w < 12 or h < 12 or not 0.75 < w / h < 1.33:
            continue
        area = cv2.contourArea(c)
        if area < 0.7 * w * h:  # must be a filled-looking square outline, not an arbitrary shape
            continue
        gx, gy, gw, gh = cv2.boundingRect(contours[hier[child][2]])
        if not 0.2 < gw / w < 0.6:  # inner stone is ~3/7 of the outer square
            continue
        cands.append((x + w / 2, y + h / 2, (w + h) / 2, (x, y, w, h)))
    # find three similar-size candidates forming a right angle (two equal sides, hypotenuse ~ sqrt(2) longer)
    best = None
    n = len(cands)
    for a in range(n):
        for b in range(a + 1, n):
            for c3 in range(b + 1, n):
                trio = [cands[a], cands[b], cands[c3]]
                sizes = [t[2] for t in trio]
                if max(sizes) > 1.35 * min(sizes):
                    continue
                pts = np.array([[t[0], t[1]] for t in trio])
                d = sorted(np.linalg.norm(pts[i] - pts[j]) for i, j in ((0, 1), (0, 2), (1, 2)))
                if d[0] < 2.5 * min(sizes) or d[1] > 1.2 * d[0] or not 1.25 < d[2] / d[1] < 1.6:
                    continue
                xs = [t[3][0] for t in trio] + [t[3][0] + t[3][2] for t in trio]
                ys = [t[3][1] for t in trio] + [t[3][1] + t[3][3] for t in trio]
                box = [float(min(xs)), float(min(ys)), float(max(xs)), float(max(ys))]
                if best is None or (box[2] - box[0]) > (best[2] - best[0]):
                    best = box
    return best
