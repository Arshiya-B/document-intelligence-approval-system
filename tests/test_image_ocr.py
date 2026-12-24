"""Regression for a photographed/scanned invoice with no text layer (the BrightMart case).

Builds a flawed invoice image from scratch, runs it through real local OCR (no sidecar), and checks that
each defect produces its own specific finding rather than a generic "not found".
"""
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

pytest.importorskip("rapidocr_onnxruntime")


@pytest.fixture(scope="module")
def flawed_invoice(tmp_path_factory):
    import pypdfium2 as pdfium

    d = tmp_path_factory.mktemp("img")
    pdf = d / "flawed.pdf"
    c = canvas.Canvas(str(pdf), pagesize=letter)
    c.setFont("Helvetica-Bold", 26); c.drawString(50, 735, "BrightMart")
    c.setFont("Helvetica-Bold", 22); c.drawString(430, 735, "INVOICE")
    c.setFont("Helvetica", 12)
    c.drawString(380, 705, "Invoice #: INV-###123"); c.drawString(380, 688, "Date: 32/13/2026")
    c.drawString(330, 650, "Method: Crypto"); c.drawString(330, 632, "Transaction ID: 9F8G7H6J---")
    c.setFont("Helvetica-Bold", 12)
    for x, h in ((50, "Description"), (280, "Qty"), (380, "Unit Price"), (490, "Amount")):
        c.drawString(x, 580, h)
    c.setFont("Helvetica", 12)
    rows = [("Wireless Headphones", "2", "$abc", "$99.99"), ("Laptop Bag", "one", "$79.99", "$79.99")]
    for i, row in enumerate(rows):
        for x, v in zip((50, 280, 380, 490), row):
            c.drawString(x, 555 - i * 22, v)
    c.drawString(390, 490, "Subtotal:"); c.drawString(490, 490, "$199.98")
    c.drawString(390, 470, "Tax:"); c.drawString(490, 470, "$0.00")
    c.setFont("Helvetica-Bold", 12); c.drawString(390, 450, "Total:"); c.drawString(490, 450, "$199.98")
    c.save()
    png = d / "flawed.png"
    doc = pdfium.PdfDocument(str(pdf))
    doc[0].render(scale=2).to_pil().save(png)
    doc.close()
    return png


@pytest.fixture(scope="module")
def result(flawed_invoice):
    from docintel.audit.store import AuditStore
    from docintel.extract.mock_extractor import MockExtractor
    from docintel.match.line_mapper import FuzzyLineMapper
    from docintel.pipeline import Pipeline

    return Pipeline(MockExtractor(), FuzzyLineMapper(), AuditStore(":memory:")).process(flawed_invoice)


def _msg(result, rule_or_code):
    return " | ".join(f.message for f in result.findings if rule_or_code in (f.rule_id, f.code, f.field))


def test_text_is_read_from_pixels(result):
    assert result.ocr_engine == "rapidocr"
    assert result.normalized.vendor_name == "BrightMart"
    assert str(result.normalized.total) == "199.98"


def test_each_defect_gets_a_specific_message(result):
    assert "not a real calendar date" in _msg(result, "invoice_date")
    assert "placeholder" in _msg(result, "invoice_number")
    assert "truncated" in _msg(result, "payment_reference")
    assert "unit price '$abc' contains letters" in _msg(result, "line0.unit_price")
    assert "'one' is written as a word" in _msg(result, "line1.quantity")
    assert "BrightMart" in _msg(result, "VENDOR_UNKNOWN")
    assert "179.98" in _msg(result, "ARITHMETIC_LINES")


def test_crypto_payment_escalates_to_controller(result):
    assert any(f.code == "PAYMENT_METHOD_NOT_ALLOWED" for f in result.findings)
    assert result.decision.required_role == "controller"
    assert any("PAYMENT_METHOD_NOT_ALLOWED" in b for b in result.decision.approval_basis)


def test_no_text_gives_one_clear_finding(tmp_path):
    from PIL import Image

    from docintel.audit.store import AuditStore
    from docintel.extract.mock_extractor import MockExtractor
    from docintel.match.line_mapper import FuzzyLineMapper
    from docintel.pipeline import Pipeline

    blank = tmp_path / "blank.png"
    Image.new("RGB", (800, 1000), "white").save(blank)
    r = Pipeline(MockExtractor(), FuzzyLineMapper(), AuditStore(":memory:")).process(blank)
    ext = [f for f in r.findings if f.rule_id.startswith("R-EXT")]
    assert len(ext) == 1 and "No text could be read" in ext[0].message


@pytest.mark.parametrize("words,field", [(["InvoiceDate:"], "invoice_date"), (["TaxID:"], "vendor_tax_id"),
                                         (["Invoice", "Date:"], "invoice_date"), (["PONumber:"], "po_number")])
def test_labels_survive_ocr_dropping_spaces(words, field):
    from docintel.extract.mock_extractor import MockExtractor
    from docintel.models import Token

    seg = [Token(id=i, text=w, x0=i * 40, top=0, x1=i * 40 + 35, bottom=10) for i, w in enumerate(words)]
    assert MockExtractor._match_label(seg)[0] == field
