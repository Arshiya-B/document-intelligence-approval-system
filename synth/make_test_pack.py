"""Build a pack of invoice IMAGES (no text layer, no OCR sidecar) to try in the reviewer UI.

Each one targets a specific control. They are read by real local OCR, exactly like a phone photo or
scan you upload. Usage: python synth/make_test_pack.py  -> data/test_pack/*.png + EXPECTED.md
"""
from __future__ import annotations

import json
import random
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import cv2
import numpy as np
import pypdfium2 as pdfium
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "test_pack"
CENT = Decimal("0.01")


def q(x) -> Decimal:
    return Decimal(x).quantize(CENT, rounding=ROUND_HALF_UP)


def qr_image(payload: str, corrupt: bool, seed: int) -> ImageReader:
    img = cv2.QRCodeEncoder.create().encode(payload)
    img = cv2.resize(img, None, fx=8, fy=8, interpolation=cv2.INTER_NEAREST)
    img = cv2.copyMakeBorder(img, 32, 32, 32, 32, cv2.BORDER_CONSTANT, value=255)
    if corrupt:  # scratch out the data region, keep finder patterns so it still looks like a QR code
        rng = random.Random(seed)
        h, w = img.shape
        fp = 32 + 8 * 8  # border + 8 modules: the finder-pattern corners, left intact like real-world damage
        lo, hi = fp, w - 32  # data area: everything except the three finder corners
        for _ in range(170):
            x0, y0 = rng.randint(lo, hi - 10), rng.randint(lo, hi - 10)
            x1, y1 = min(hi, x0 + rng.randint(8, 24)), min(hi, y0 + rng.randint(6, 16))
            if (x1 > w - fp and y0 < fp) or (y1 > h - fp and x0 < fp):
                continue  # would touch the top-right or bottom-left finder
            img[y0:y1, x0:x1] = rng.choice([0, 255])
    rgb = cv2.cvtColor(img, cv2.COLOR_GRAY2RGB)
    ok, buf = cv2.imencode(".png", rgb)
    from io import BytesIO

    return ImageReader(BytesIO(buf.tobytes()))


def draw(path: Path, *, vendor: dict, inv_no: str, date: str, po: str | None, lines: list[tuple],
         bank: str, method: str | None = None, txn: str | None = None, qr: str | None = None,
         qr_corrupt: bool = False, subtotal_override: str | None = None, seed: int = 0) -> dict:
    pdf = path.with_suffix(".pdf")
    c = canvas.Canvas(str(pdf), pagesize=letter)
    c.setFont("Helvetica-Bold", 24); c.drawString(50, 735, vendor["name"])
    c.setFont("Helvetica", 10); c.drawString(50, 718, "455 Commerce Way, Suite 200, Dayton, OH 45402")
    c.setFont("Helvetica-Bold", 20); c.drawString(450, 735, "INVOICE")
    c.setFont("Helvetica", 12)
    c.drawString(370, 700, f"Invoice No: {inv_no}")
    c.drawString(370, 682, f"Invoice Date: {date}")
    if po:
        c.drawString(370, 664, f"PO Number: {po}")
    c.setFont("Helvetica-Bold", 12); c.drawString(50, 680, "Bill To:")
    c.setFont("Helvetica", 11); c.drawString(50, 664, "Acme Manufacturing Inc."); c.drawString(50, 650, "1200 Industrial Pkwy, Columbus, OH")
    cols = (50, 300, 390, 490)
    c.setFont("Helvetica-Bold", 12)
    for x, h in zip(cols, ("Description", "Qty", "Unit Price", "Amount")):
        c.drawString(x, 600, h)
    c.line(50, 595, 562, 595)
    c.setFont("Helvetica", 12)
    subtotal = Decimal("0")
    y = 575
    for desc, qty, price in lines:
        amt = q(Decimal(qty) * Decimal(price)) if str(qty).isdigit() and price.replace(".", "").isdigit() else None
        subtotal += amt or Decimal("0")
        for x, v in zip(cols, (desc, str(qty), f"${price}" if price[0].isdigit() else price,
                               f"${amt:,.2f}" if amt is not None else "$0.00")):
            c.drawString(x, y, v)
        y -= 22
    c.line(50, y + 12, 562, y + 12)
    sub = Decimal(subtotal_override) if subtotal_override else subtotal
    tax = q(sub * Decimal("0.08"))
    total = sub + tax
    y -= 14
    for label, val, bold in (("Subtotal:", sub, False), ("Tax (8.00%):", tax, False), ("Total Due:", total, True)):
        c.setFont("Helvetica-Bold" if bold else "Helvetica", 12)
        c.drawString(380, y, label); c.drawString(490, y, f"${val:,.2f}")
        y -= 20
    c.setFont("Helvetica", 11)
    c.drawString(50, 150, f"Tax ID: {vendor['tax_id']}")
    c.drawString(50, 132, f"Bank Account: {bank}")
    if method:
        c.drawString(330, 150, f"Payment Method: {method}")
    if txn:
        c.drawString(330, 132, f"Transaction ID: {txn}")
    if qr:
        c.drawImage(qr_image(qr, qr_corrupt, seed), 440, 190, width=110, height=110)
    c.save()
    doc = pdfium.PdfDocument(str(pdf))
    doc[0].render(scale=2.2).to_pil().convert("RGB").save(path)
    doc.close()
    pdf.unlink()
    return {"total": str(total)}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    vendors = {v["vendor_id"]: v for v in json.loads((ROOT / "data/master/vendors.json").read_text())}
    pos = {p["po_number"]: p for p in json.loads((ROOT / "data/master/purchase_orders.json").read_text())}

    def po_lines(po_no: str, minus: int = 1) -> list[tuple]:  # bill a bit less than ordered (partial delivery)
        return [(l["description"], str(max(1, l["quantity"] - minus)), l["unit_price"]) for l in pos[po_no]["lines"]]

    cases = []

    def case(name, expect, **kw):
        draw(OUT / f"{name}.png", **kw)
        cases.append((name, expect))

    v4, v1, v3, v5 = vendors["V004"], vendors["V001"], vendors["V003"], vendors["V005"]
    case("1_clean_known_vendor", "AUTO_APPROVE: every check passes, total under $5,000",
         vendor=v4, inv_no="SIP900101", date="2026-12-15", po="PO-45107", lines=po_lines("PO-45107"),
         bank=v4["bank_account"])
    case("2_ambiguous_date", "NEEDS_REVIEW: AMBIGUOUS_DATE (05/03/2026 = 5 March or 3 May); nothing else wrong",
         vendor=v1, inv_no="NW-2026-9101", date="05/03/2026", po="PO-45163", lines=po_lines("PO-45163"),
         bank=v1["bank_account"])
    case("3_impossible_date_word_qty", "NEEDS_REVIEW: date 35/03/2026 impossible; quantity 'two' is a word",
         vendor=v3, inv_no="INV-90102", date="35/03/2026", po="PO-45198",
         lines=[(d, "two" if i == 0 else qy, p) for i, (d, qy, p) in enumerate(po_lines("PO-45198"))],
         bank=v3["bank_account"])
    case("4_crypto_corrupted_qr", "NEEDS_REVIEW at controller: crypto payment blocked, QR code undecodable, "
                                  "transaction id truncated",
         vendor=v5, inv_no="UMB-90103", date="2026-12-10", po="PO-45226", lines=po_lines("PO-45226"),
         bank=v5["bank_account"], method="Crypto (BTC)", txn="7KQ2M9X---", qr="UMB-90103|PAY", qr_corrupt=True)
    case("5_bank_changed_valid_qr", "NEEDS_REVIEW at controller: bank account differs from master; "
                                    "QR decodes fine (passes)",
         vendor=v5, inv_no="UMB-90104", date="2026-12-11", po="PO-45247", lines=po_lines("PO-45247"),
         bank="US12 9999 0000 1111 2222 33", method="ACH", qr="UMB-90104|ACH", seed=5)
    case("6_lines_dont_add_up", "NEEDS_REVIEW: subtotal printed is $100 more than the lines add up to",
         vendor=v1, inv_no="NW-2026-9105", date="2026-12-12", po="PO-45170", lines=po_lines("PO-45170"),
         bank=v1["bank_account"],
         subtotal_override=str(sum(q(Decimal(qy) * Decimal(p)) for _, qy, p in po_lines("PO-45170")) + 100))
    case("7_unknown_vendor_no_po", "NEEDS_REVIEW at ap_manager: vendor not in master, no PO",
         vendor={"name": "Pinnacle Office Goods", "tax_id": "77-1234567"}, inv_no="PO-INV-5521", date="2026-12-01",
         po=None, lines=[("Desk lamp LED", "4", "39.50"), ("Cable organizer kit", "10", "12.00")],
         bank="US77 1200 3400 5600 7800 90")

    md = ["# Test pack: expected results", "", "Upload each PNG in the reviewer UI sidebar (Upload invoice -> Process upload).", "",
          "| File | Expected |", "|---|---|", *[f"| {n}.png | {e} |" for n, e in cases]]
    (OUT / "EXPECTED.md").write_text("\n".join(md) + "\n")
    print("\n".join(md))


if __name__ == "__main__":
    main()
