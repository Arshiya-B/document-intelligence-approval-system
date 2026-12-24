"""Claude path without network: a fake client checks we fail closed and verify provenance."""
from types import SimpleNamespace

from docintel.extract.claude_extractor import ClaudeExtractor, _F, _Invoice, _Line
from docintel.models import PageLayout, Token


def _layout():
    toks = [Token(id=0, text="Total", x0=10, top=10, x1=40, bottom=20), Token(id=1, text="$1,060.81", x0=50, top=10, x1=90, bottom=20)]
    return PageLayout(doc_id="t", source_path="unused.pdf", kind="pdf", width=100, height=100, tokens=toks)


class FakeClient:
    def __init__(self, resp=None, exc=None):
        self.beta = SimpleNamespace(messages=SimpleNamespace(parse=self._parse))
        self.resp, self.exc = resp, exc

    def _parse(self, **kw):
        assert kw["model"] == "claude-opus-5-5" and kw["fallbacks"] == "default"
        if self.exc:
            raise self.exc
        return self.resp


def _f(v=None, c=0.99, ids=()):
    return _F(value=v, confidence=c, token_ids=list(ids))


def test_refusal_fails_closed(monkeypatch):
    monkeypatch.setattr("docintel.extract.claude_extractor.page_png_bytes", lambda layout: b"png")
    ex = ClaudeExtractor(client=FakeClient(SimpleNamespace(stop_reason="refusal", parsed_output=None)))
    out = ex.extract(_layout())
    assert all(f.confidence == 0 for f in out.fields.values()) and "failed" in out.notes[0]


def test_unsupported_value_loses_confidence(monkeypatch):
    monkeypatch.setattr("docintel.extract.claude_extractor.page_png_bytes", lambda layout: b"png")
    blank = {k: _f() for k in _Invoice.model_fields if k != "lines"}
    blank["total"] = _f("$1,999.00", 0.97, [1])  # model "reads" a total that the cited token doesn't contain
    blank["invoice_number"] = _f("INV-1", 0.95, [])  # no provenance at all
    parsed = _Invoice(**blank, lines=[])
    out = ClaudeExtractor(client=FakeClient(SimpleNamespace(stop_reason="end_turn", parsed_output=parsed))).extract(_layout())
    assert out.fields["total"].confidence <= 0.5
    assert out.fields["invoice_number"].confidence <= 0.6
    assert out.fields["total"].bbox == [50, 10, 90, 20]
