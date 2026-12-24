"""Synthetic AP dataset: vendor master, purchase orders, payment ledger and invoices with ground truth.

Invoices are drawn in three different layouts (label wording, label position, date and number
formats all vary) so extraction has to be layout-aware rather than template-matched. About a third
are "scanned": rendered to PNG, degraded, and paired with a simulated OCR sidecar (noisy text +
per-token confidence). Every failure case the system must catch is generated with a label.

Usage:  python synth/generate.py [--seed 7] [--out data]
"""
from __future__ import annotations

import argparse
import json
import random
import shutil
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parents[1]
CENT = Decimal("0.01")
PAGE_W, PAGE_H = letter
SCALE = 2.0  # render scale for scans (points -> px)

CUSTOMER = ["Acme Manufacturing Inc.", "1200 Industrial Pkwy", "Columbus, OH 43215"]

VENDORS = [
    # vendor_id, master name, printed variants, tax id, bank account, template, inv-number fmt
    ("V001", "Northwind Components LLC", ["Northwind Components LLC", "Northwind Components"], "41-7730215", "US44 0210 0009 1123 4581 22", 1, "NW-2026-{n:04d}"),
    ("V002", "Globex Corporation", ["Globex Corporation", "GLOBEX CORP."], "27-1180934", "US17 1110 0061 4459 2010 77", 2, "GLX/26/{n:04d}"),
    ("V003", "Initrode Office Supply Co.", ["Initrode Office Supply Co.", "Initrode Office Supply"], "52-6649017", "US91 0260 0959 3301 7712 04", 3, "INV-{n:05d}"),
    ("V004", "Stark Industrial Parts Inc.", ["Stark Industrial Parts Inc.", "Stark Industrial Parts"], "13-9902471", "US08 0710 0001 7765 0042 39", 1, "SIP{n:06d}"),
    ("V005", "Umbrella Lab Supplies Ltd", ["Umbrella Lab Supplies Ltd", "Umbrella Lab Supplies"], "86-3317702", "US63 1210 0035 8800 1294 51", 2, "UMB-{n:05d}"),
    ("V006", "Wayne Logistics Group", ["Wayne Logistics Group", "Wayne Logistics"], "64-2208841", "US29 0260 0959 6610 4421 88", 3, "WLG-{n:04d}-26"),
    ("V007", "Cyberdyne Electronics Corp", ["Cyberdyne Electronics Corp", "Cyberdyne Electronics"], "95-4471026", "US55 0110 0013 2209 8876 10", 1, "CE-{n:05d}"),
    ("V008", "Soylent Facility Services", ["Soylent Facility Services", "Soylent Facilities"], "38-5503917", "US72 1220 0024 7743 3018 66", 2, "SFS{n:05d}"),
]

# sku, PO description, reworded description (as a vendor might print it), price range
CATALOG = [
    ("CMP-1001", "Aluminum bracket 40mm", "Bracket, aluminium, 40 mm", (3, 9)),
    ("CMP-1002", "Stainless hex bolt M8x40 (box of 100)", "Hex bolts SS M8 x 40mm - 100 pcs", (18, 32)),
    ("CMP-1003", "Hydraulic hose 1/2in x 10ft", "1/2\" hydraulic line, 10 foot", (40, 75)),
    ("CMP-1004", "Industrial bearing 6205-2RS", "Sealed ball bearing type 6205", (6, 14)),
    ("ELC-2001", "Laptop 14in 16GB RAM 512GB SSD", "Notebook computer 14\" / 16 GB / 512 GB", (850, 1400)),
    ("ELC-2002", "27in 4K monitor", "Display 27 inch UHD", (280, 420)),
    ("ELC-2003", "USB-C docking station", "Dock, USB type-C, multiport", (120, 220)),
    ("ELC-2004", "Wireless keyboard and mouse set", "Keyboard + mouse combo (wireless)", (35, 70)),
    ("OFF-3001", "Copy paper A4 80gsm (case)", "A4 printer paper, 80 g, 1 case", (28, 45)),
    ("OFF-3002", "Toner cartridge black HC", "Black toner, high capacity", (75, 140)),
    ("OFF-3003", "Ergonomic office chair", "Office chair - ergonomic model", (220, 480)),
    ("LAB-4001", "Nitrile gloves size M (box 100)", "Gloves nitrile medium x100", (9, 16)),
    ("LAB-4002", "Borosilicate beaker 500ml", "Glass beaker 500 mL borosilicate", (7, 15)),
    ("LAB-4003", "Pipette tips 200ul (rack of 96)", "200 uL tips, 96/rack", (11, 22)),
    ("SRV-5001", "Monthly janitorial service", "Cleaning services - monthly", (900, 2400)),
    ("SRV-5002", "HVAC preventive maintenance visit", "Preventive maint. HVAC (visit)", (350, 900)),
    ("LOG-6001", "Pallet freight LTL Columbus-Chicago", "LTL freight, 1 pallet CMH>CHI", (180, 420)),
    ("LOG-6002", "Expedited courier same-day", "Same day courier (expedited)", (60, 140)),
]

TEMPLATE_TAX = {1: Decimal("0.08"), 2: Decimal("0.10"), 3: Decimal("0.0725")}


def q(x) -> Decimal:
    return Decimal(str(x)).quantize(CENT, rounding=ROUND_HALF_UP)


def money(x: Decimal, template: int) -> str:
    s = f"{x:,.2f}"
    return {1: f"${s}", 2: s, 3: f"USD {s}"}[template]


def fmt_date(d: date, template: int) -> str:
    return {1: d.isoformat(), 2: d.strftime("%b %d, %Y"), 3: d.strftime("%d.%m.%Y")}[template]


@dataclass
class Line:
    sku: str
    description: str
    quantity: int
    unit_price: Decimal
    po_line_no: int | None = None
    amount_override: Decimal | None = None

    @property
    def amount(self) -> Decimal:
        return self.amount_override if self.amount_override is not None else q(self.quantity * self.unit_price)


@dataclass
class InvoiceSpec:
    doc_id: str
    scenario: str
    vendor_idx: int | None  # None = unknown vendor
    printed_vendor: str
    tax_id: str
    bank_account: str
    invoice_number: str
    invoice_date: date
    po_ref: str | None
    lines: list[Line]
    template: int
    scan: str = "none"  # none | mild | heavy
    total_override: Decimal | None = None
    unreadable: str | None = None  # field name smudged on the scan
    expected_categories: set[str] = field(default_factory=set)
    expected_decision: str = "NEEDS_REVIEW"
    gt_vendor_id: str | None = None
    show_sku: bool = True

    @property
    def subtotal(self) -> Decimal:
        return sum((l.amount for l in self.lines), Decimal("0"))

    @property
    def tax(self) -> Decimal:
        return q(self.subtotal * TEMPLATE_TAX[self.template])

    @property
    def total(self) -> Decimal:
        return self.total_override if self.total_override is not None else self.subtotal + self.tax


# ------------------------------------------------------------------------------------ drawing
class Recorder:
    """Wraps a reportlab canvas and records where each labelled value was drawn (for ground truth)."""

    def __init__(self, c: canvas.Canvas):
        self.c = c
        self.boxes: dict[str, list[float]] = {}

    def text(self, x, y, s, size=10, font="Helvetica", key=None, align="left"):
        self.c.setFont(font, size)
        w = self.c.stringWidth(s, font, size)
        if align == "center":
            x = x - w / 2
        self.c.drawString(x, y, s)
        if key:  # bbox in top-left-origin points
            self.boxes[key] = [x, PAGE_H - y - size * 0.95, x + w, PAGE_H - y + size * 0.25]


def draw_invoice(spec: InvoiceSpec, path: Path) -> dict[str, list[float]]:
    c = canvas.Canvas(str(path), pagesize=letter)
    r = Recorder(c)
    t = spec.template
    v_addr = ["455 Commerce Way, Suite 200", "Dayton, OH 45402"]
    if t == 1:
        r.text(50, 740, spec.printed_vendor, 18, "Helvetica-Bold", key="vendor_name")
        r.text(50, 724, v_addr[0], 9)
        r.text(50, 713, v_addr[1], 9)
        r.text(430, 742, "INVOICE", 16, "Helvetica-Bold")
        r.text(380, 715, "Invoice No:", 10); r.text(460, 715, spec.invoice_number, 10, key="invoice_number")
        r.text(380, 700, "Invoice Date:", 10); r.text(460, 700, fmt_date(spec.invoice_date, t), 10, key="invoice_date")
        if spec.po_ref:
            r.text(380, 685, "PO Number:", 10); r.text(460, 685, spec.po_ref, 10, key="po_number")
        r.text(50, 680, "Bill To:", 10, "Helvetica-Bold")
        for i, s in enumerate(CUSTOMER):
            r.text(50, 667 - i * 12, s, 9)
        cols = [("Description", 50), ("Qty", 330), ("Unit Price", 400), ("Amount", 500)]
        y0 = 600
    elif t == 2:
        r.text(306, 745, spec.printed_vendor, 20, "Helvetica-Bold", key="vendor_name", align="center")
        r.text(306, 726, "TAX INVOICE", 11, align="center")
        r.text(306, 713, v_addr[0] + ", " + v_addr[1], 8, align="center")
        hdr = [("Inv #", 50, spec.invoice_number, "invoice_number"),
               ("Invoice Date", 190, fmt_date(spec.invoice_date, t), "invoice_date"),
               ("Purchase Order", 330, spec.po_ref, "po_number"),
               ("Currency", 480, "USD", "currency")]
        for label, x, val, key in hdr:
            if val is None:
                continue
            r.text(x, 690, label, 8, "Helvetica-Bold")
            r.text(x, 676, val, 11, key=key)
        r.text(50, 645, "Customer: " + CUSTOMER[0], 9)
        cols = [("SKU", 50), ("Item", 120), ("Quantity", 340), ("Rate", 420), ("Line Total", 500)]
        y0 = 610
    else:
        r.text(50, 740, spec.printed_vendor, 16, "Helvetica-Bold", key="vendor_name")
        r.text(50, 725, v_addr[0] + " | " + v_addr[1], 8)
        r.text(470, 740, "Invoice", 14, "Helvetica-Bold")
        r.text(50, 695, "Reference:", 10); r.text(130, 695, spec.invoice_number, 10, key="invoice_number")
        r.text(50, 681, "Issued:", 10); r.text(130, 681, fmt_date(spec.invoice_date, t), 10, key="invoice_date")
        if spec.po_ref:
            r.text(50, 667, "Order Ref:", 10); r.text(130, 667, spec.po_ref, 10, key="po_number")
        r.text(330, 695, "Ship to: " + CUSTOMER[0], 9)
        r.text(330, 683, CUSTOMER[1] + ", " + CUSTOMER[2], 9)
        cols = [("Pos", 50), ("Article", 80), ("Description", 150), ("Qty", 360), ("Price", 420), ("Total", 500)]
        y0 = 620

    if not spec.show_sku:
        cols = [cname for cname in cols if cname[0] not in ("SKU", "Article")]
    for name, x in cols:
        r.text(x, y0, name, 9, "Helvetica-Bold")
    c.line(50, y0 - 4, 562, y0 - 4)
    y = y0 - 18
    for i, ln in enumerate(spec.lines):
        vals = {
            "Description": ln.description, "Item": ln.description, "Qty": str(ln.quantity),
            "Quantity": str(ln.quantity), "Unit Price": money(ln.unit_price, t), "Rate": money(ln.unit_price, t),
            "Price": money(ln.unit_price, t), "Amount": money(ln.amount, t), "Line Total": money(ln.amount, t),
            "Total": money(ln.amount, t), "SKU": ln.sku, "Article": ln.sku, "Pos": str(i + 1),
        }
        for name, x in cols:
            r.text(x, y, vals[name], 9, key=f"line{i}.{name}")
        y -= 16
    c.line(50, y + 8, 562, y + 8)
    y -= 10
    labels = {1: ("Subtotal", "Tax (8.00%)", "Total Due"), 2: ("Net", "VAT 10%", "Amount Due"),
              3: ("Net Amount", "Tax 7.25%", "Total Amount")}[t]
    for label, key, val in zip(labels, ("subtotal", "tax", "total"), (spec.subtotal, spec.tax, spec.total)):
        bold = "Helvetica-Bold" if key == "total" else "Helvetica"
        r.text(380, y, label, 10, bold)
        r.text(480, y, money(val, t), 10, bold, key=key)
        y -= 15

    if t == 1:
        r.text(50, 120, "Tax ID:", 9); r.text(110, 120, spec.tax_id, 9, key="vendor_tax_id")
        r.text(50, 106, "Bank Account:", 9); r.text(125, 106, spec.bank_account, 9, key="bank_account")
        r.text(50, 92, "Payment terms: Net 30. Please reference the invoice number with your payment.", 8)
    elif t == 2:
        r.text(50, 110, "VAT Reg:", 9); r.text(100, 110, spec.tax_id, 9, key="vendor_tax_id")
        r.text(300, 110, "IBAN:", 9); r.text(330, 110, spec.bank_account, 9, key="bank_account")
        r.text(50, 95, "Thank you for your business.", 8)
    else:
        r.text(50, 115, "Tax Number:", 9); r.text(115, 115, spec.tax_id, 9, key="vendor_tax_id")
        r.text(50, 101, "Remit to account:", 9); r.text(135, 101, spec.bank_account, 9, key="bank_account")
    c.showPage()
    c.save()
    return r.boxes


# ------------------------------------------------------------------------------------ scanning
OCR_CONFUSIONS = {"0": "O", "O": "0", "1": "l", "l": "1", "5": "S", "S": "5", "8": "B", "B": "8", "6": "b",
                  "2": "Z", "e": "c", "a": "o", ".": ",", ",": "."}


def make_scan(pdf_path: Path, png_path: Path, spec: InvoiceSpec, boxes: dict, rng: random.Random) -> None:
    import pdfplumber
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(str(pdf_path))
    img = pdf[0].render(scale=SCALE).to_pil().convert("L")
    pdf.close()

    heavy = spec.scan == "heavy"
    smudge_box = boxes.get(spec.unreadable) if spec.unreadable else None
    if smudge_box:
        d = ImageDraw.Draw(img)
        x0, y0, x1, y1 = [v * SCALE for v in smudge_box]
        for _ in range(60):  # coffee-stain style blotches over the value
            cx, cy = rng.uniform(x0, x1), rng.uniform(y0, y1)
            rad = rng.uniform(4, 11)
            d.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], fill=rng.randint(40, 120))
    img = img.filter(ImageFilter.GaussianBlur(1.1 if heavy else 0.6))
    noise = Image.effect_noise(img.size, 38 if heavy else 18)
    img = Image.blend(img, noise, 0.18 if heavy else 0.08)
    img = img.point(lambda p: min(255, int(p * 0.9 + 22)))  # washed-out contrast
    img = img.rotate(rng.uniform(-0.4, 0.4), fillcolor=235, resample=Image.BICUBIC)
    img.save(png_path, optimize=True)

    # Simulated OCR output: text layer + character confusions + per-token confidence.
    with pdfplumber.open(pdf_path) as p:
        words = p.pages[0].extract_words(extra_attrs=["size"])
    err_rate = 0.06 if heavy else 0.012
    tokens = []
    for i, w in enumerate(words):
        text, conf = w["text"], rng.uniform(0.93, 0.995)
        in_smudge = smudge_box and not (w["x1"] < smudge_box[0] - 1 or w["x0"] > smudge_box[2] + 1
                                        or w["bottom"] < smudge_box[1] - 1 or w["top"] > smudge_box[3] + 1)
        if in_smudge:
            text = "".join(ch if rng.random() < 0.35 else rng.choice("#?~%") for ch in text)
            conf = rng.uniform(0.12, 0.35)
        elif rng.random() < err_rate:
            chars = list(text)
            idx = [k for k, ch in enumerate(chars) if ch in OCR_CONFUSIONS]
            if idx:
                k = rng.choice(idx)
                chars[k] = OCR_CONFUSIONS[chars[k]]
                text, conf = "".join(chars), rng.uniform(0.45, 0.78)
        tokens.append({"id": i, "text": text, "x0": round(w["x0"], 2), "top": round(w["top"], 2),
                       "x1": round(w["x1"], 2), "bottom": round(w["bottom"], 2),
                       "size": round(float(w["size"]), 1), "conf": round(conf, 3), "page": 0})
    png_path.with_suffix(".ocr.json").write_text(json.dumps(
        {"engine": "simulated-ocr-v1", "width": PAGE_W, "height": PAGE_H, "image_scale": SCALE, "tokens": tokens}))


# ------------------------------------------------------------------------------------ dataset
def build(seed: int, out: Path) -> dict:
    rng = random.Random(seed)
    master, inv_dir = out / "master", out / "invoices"
    gt_dir = inv_dir / "ground_truth"
    if inv_dir.exists():
        shutil.rmtree(inv_dir)
    for d in (master, inv_dir, gt_dir):
        d.mkdir(parents=True, exist_ok=True)

    vendors = [{"vendor_id": v[0], "name": v[1], "aliases": v[2][1:], "tax_id": v[3], "bank_account": v[4],
                "address": "455 Commerce Way, Dayton, OH"} for v in VENDORS]
    pos: list[dict] = []
    ledger: list[dict] = []
    specs: list[InvoiceSpec] = []
    po_seq = iter(range(45100, 49999, 7))
    inv_seq = {v[0]: iter(range(rng.randint(100, 400), 9999, rng.randint(3, 9))) for v in VENDORS}

    def new_po(vidx: int, n_lines: int, value_band: tuple[float, float], closed=False) -> dict:
        items = rng.sample(CATALOG, n_lines + rng.randint(0, 2))  # PO may contain extra, un-invoiced lines
        lo, hi = value_band
        lines = []
        for k, (sku, desc, _alt, (plo, phi)) in enumerate(items, start=1):
            price = q(rng.uniform(plo, phi))
            qty = max(1, int(rng.uniform(lo, hi) / n_lines / float(price)))
            lines.append({"line_no": k, "sku": sku, "description": desc, "quantity": qty, "unit_price": str(price)})
        po = {"po_number": f"PO-{next(po_seq)}", "vendor_id": VENDORS[vidx][0],
              "status": "closed" if closed else "open", "currency": "USD", "lines": lines}
        pos.append(po)
        return po

    def invoice_from_po(po: dict, vidx: int, n_lines: int, scenario: str, reworded=False, **kw) -> InvoiceSpec:
        v = VENDORS[vidx]
        po_lines = po["lines"][:n_lines]
        order = po_lines[:]
        rng.shuffle(order)  # invoice line order differs from PO
        alt = {c[0]: c[2] for c in CATALOG}
        lines = [Line(sku=pl["sku"], description=alt[pl["sku"]] if reworded else pl["description"],
                      quantity=int(pl["quantity"]), unit_price=Decimal(pl["unit_price"]), po_line_no=pl["line_no"])
                 for pl in order]
        doc_id = f"inv_{len(specs) + 1:03d}"
        spec = InvoiceSpec(
            doc_id=doc_id, scenario=scenario, vendor_idx=vidx, printed_vendor=rng.choice(v[2]), tax_id=v[3],
            bank_account=v[4], invoice_number=v[6].format(n=next(inv_seq[v[0]])),
            invoice_date=date(2026, 1, 5) + timedelta(days=rng.randint(0, 330)), po_ref=po["po_number"],
            lines=lines, template=v[5], gt_vendor_id=v[0], show_sku=not reworded)
        for k, val in kw.items():
            setattr(spec, k, val)
        specs.append(spec)
        return spec

    def vid() -> int:
        return rng.randrange(len(VENDORS))

    # historical ledger noise (paid invoices)
    for _ in range(25):
        k = vid()
        ledger.append({"vendor_id": VENDORS[k][0], "invoice_number": VENDORS[k][6].format(n=rng.randint(10, 99)),
                       "invoice_date": (date(2025, 6, 1) + timedelta(days=rng.randint(0, 200))).isoformat(),
                       "total": str(q(rng.uniform(200, 9000))), "status": "paid"})

    # 1. clean, low value -> AUTO_APPROVE (mix of born-digital and mildly degraded scans)
    for i in range(22):
        k = vid()
        n = rng.randint(1, 4)
        s = invoice_from_po(new_po(k, n, (300, 3800)), k, n, "clean", scan="mild" if i % 3 == 0 else "none")
        s.expected_decision = "AUTO_APPROVE"
    # 2. clean, reworded line descriptions (no SKU printed) -> semantic mapping needed; still AUTO_APPROVE
    for _ in range(4):
        k = vid()
        n = rng.randint(2, 3)
        s = invoice_from_po(new_po(k, n, (400, 3500)), k, n, "reworded_lines", reworded=True)
        s.expected_decision = "AUTO_APPROVE"
    # 3. clean, high value -> must go to a human approver at the right level
    for band in [(6000, 9000), (9000, 18000), (15000, 24000), (30000, 60000), (40000, 90000), (7000, 12000)]:
        k = vid()
        invoice_from_po(new_po(k, 3, band), k, 3, "high_value")
    # 4. exact duplicate of a paid invoice -> AUTO_REJECT (payment blocked)
    for _ in range(4):
        k = vid()
        s = invoice_from_po(new_po(k, 2, (500, 3000)), k, 2, "duplicate_exact",
                            expected_categories={"duplicate"}, expected_decision="AUTO_REJECT")
        ledger.append({"vendor_id": s.gt_vendor_id, "invoice_number": s.invoice_number,
                       "invoice_date": (s.invoice_date - timedelta(days=rng.randint(10, 40))).isoformat(),
                       "total": str(s.total), "status": "paid"})
    # 5. near duplicate: same vendor & amount, invoice number re-formatted -> review
    for _ in range(2):
        k = vid()
        s = invoice_from_po(new_po(k, 2, (500, 3000)), k, 2, "duplicate_near", expected_categories={"duplicate"})
        original = s.invoice_number
        s.invoice_number = original.replace("-", "").replace("/", "") + ("" if rng.random() < .5 else " ")
        s.invoice_number = s.invoice_number.strip()
        ledger.append({"vendor_id": s.gt_vendor_id, "invoice_number": original,
                       "invoice_date": (s.invoice_date - timedelta(days=rng.randint(3, 20))).isoformat(),
                       "total": str(s.total), "status": "paid"})
    # 6. bank account changed (classic payment-fraud signal)
    for _ in range(4):
        k = vid()
        s = invoice_from_po(new_po(k, 2, (500, 4000)), k, 2, "bank_changed", expected_categories={"bank_change"})
        s.bank_account = f"US{rng.randint(10, 99)} {rng.randint(1000, 9999)} {rng.randint(1000, 9999)} " \
                         f"{rng.randint(1000, 9999)} {rng.randint(1000, 9999)} {rng.randint(10, 99)}"
    # 7. missing PO: no reference printed, or a reference that does not exist
    for i in range(4):
        k = vid()
        s = invoice_from_po(new_po(k, 2, (400, 3000)), k, 2, "missing_po", expected_categories={"missing_po"})
        pos.pop()  # the PO never existed in the ERP
        s.po_ref = None if i % 2 == 0 else f"PO-{rng.randint(90000, 99999)}"
        for ln in s.lines:
            ln.po_line_no = None
    # 8. quantity billed exceeds PO
    for _ in range(4):
        k = vid()
        s = invoice_from_po(new_po(k, 2, (400, 3000)), k, 2, "qty_mismatch", expected_categories={"qty_mismatch"})
        s.lines[0].quantity += rng.randint(2, 6)
    # 9. unit price above tolerance
    for _ in range(4):
        k = vid()
        s = invoice_from_po(new_po(k, 2, (400, 3000)), k, 2, "price_mismatch", expected_categories={"price_mismatch"})
        s.lines[0].unit_price = q(s.lines[0].unit_price * Decimal(str(rng.uniform(1.06, 1.18))))
    # 10. unreadable field on a bad scan
    for fld in ["total", "invoice_number", "total", "bank_account"]:
        k = vid()
        invoice_from_po(new_po(k, 2, (400, 3000)), k, 2, "unreadable_field", scan="heavy", unreadable=fld,
                        expected_categories={"unreadable"})
    # 11. arithmetic: printed total doesn't equal subtotal + tax / line amount wrong
    for i in range(2):
        k = vid()
        s = invoice_from_po(new_po(k, 2, (400, 3000)), k, 2, "arithmetic_error", expected_categories={"arithmetic"})
        if i == 0:
            s.total_override = s.subtotal + s.tax + Decimal("100.00")
        else:
            s.lines[0].amount_override = q(s.lines[0].quantity * s.lines[0].unit_price + Decimal("45.00"))
            # keep the PO consistent with the *printed* line sum so only arithmetic fires
    # 12. vendor not in master (and no PO): onboarding / fake-vendor risk
    for name, tax in [("Initech Solutions Group", "71-0049923"), ("Vandelay Import Export", "19-8830017")]:
        k = vid()
        s = invoice_from_po(new_po(k, 2, (400, 3000)), k, 2, "unknown_vendor",
                            expected_categories={"unknown_vendor", "missing_po"})
        pos.pop()
        s.vendor_idx, s.gt_vendor_id, s.printed_vendor, s.tax_id = None, None, name, tax
        s.bank_account = f"US{rng.randint(10, 99)} 0420 0001 {rng.randint(1000, 9999)} {rng.randint(1000, 9999)} 15"
        s.po_ref = None
        for ln in s.lines:
            ln.po_line_no = None

    rng.shuffle(specs)
    manifest = []
    for n, s in enumerate(specs, start=1):
        s.doc_id = f"inv_{n:03d}"
        pdf_path = inv_dir / f"{s.doc_id}.pdf"
        boxes = draw_invoice(s, pdf_path)
        if s.scan != "none":
            png_path = inv_dir / f"{s.doc_id}.png"
            make_scan(pdf_path, png_path, s, boxes, rng)
            pdf_path.unlink()
            doc_path = png_path
        else:
            doc_path = pdf_path
        gt = {
            "doc_id": s.doc_id, "file": doc_path.name, "scenario": s.scenario, "template": s.template, "scan": s.scan,
            "fields": {
                "vendor_name": s.printed_vendor, "vendor_tax_id": s.tax_id, "invoice_number": s.invoice_number,
                "invoice_date": s.invoice_date.isoformat(), "po_number": s.po_ref, "currency": "USD",
                "subtotal": str(s.subtotal), "tax": str(s.tax), "total": str(s.total),
                "bank_account": s.bank_account.replace(" ", ""),
            },
            "lines": [{"sku": l.sku, "description": l.description, "quantity": str(l.quantity),
                       "unit_price": str(l.unit_price), "amount": str(l.amount), "po_line_no": l.po_line_no}
                      for l in s.lines],
            "vendor_id": s.gt_vendor_id,
            "po_number": s.po_ref if s.lines and s.lines[0].po_line_no is not None else None,
            "unreadable_field": s.unreadable,
            "expected_categories": sorted(s.expected_categories),
            "expected_decision": s.expected_decision,
            "field_boxes": {k: v for k, v in boxes.items() if not k.startswith("line")},
        }
        (gt_dir / f"{s.doc_id}.json").write_text(json.dumps(gt, indent=2))
        manifest.append({"doc_id": s.doc_id, "file": doc_path.name, "scenario": s.scenario})

    (master / "vendors.json").write_text(json.dumps(vendors, indent=2))
    (master / "purchase_orders.json").write_text(json.dumps(pos, indent=2))
    (master / "invoice_ledger.json").write_text(json.dumps(ledger, indent=2))
    (inv_dir / "manifest.json").write_text(json.dumps(manifest, indent=2))
    return {"invoices": len(specs), "pos": len(pos), "vendors": len(vendors), "ledger": len(ledger)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out", default=str(ROOT / "data"))
    args = ap.parse_args()
    stats = build(args.seed, Path(args.out))
    print(json.dumps(stats))


if __name__ == "__main__":
    main()
