from fastapi.testclient import TestClient


def test_api_flow(dataset, monkeypatch, tmp_path):
    from docintel.api import app as app_mod
    from docintel.audit.store import AuditStore
    from docintel.extract.mock_extractor import MockExtractor
    from docintel.master import MasterData
    from docintel.match.line_mapper import FuzzyLineMapper
    from docintel.pipeline import Pipeline

    pipe = Pipeline(MockExtractor(), FuzzyLineMapper(), AuditStore(tmp_path / "api.db"), MasterData.load(dataset / "master"))
    monkeypatch.setattr(app_mod, "pipeline", lambda: pipe)
    c = TestClient(app_mod.app)
    import json
    gts = [json.loads(p.read_text()) for p in sorted((dataset / "invoices" / "ground_truth").glob("*.json"))]
    gt = next(g for g in gts if g["scenario"] == "price_mismatch")
    r = c.post("/invoices", params={"path": str(dataset / "invoices" / gt["file"])}).json()
    assert r["outcome"] == "NEEDS_REVIEW"
    assert any(q["id"] == r["invoice_id"] for q in c.get("/queue").json())
    detail = c.get(f"/invoices/{r['invoice_id']}").json()
    assert "PRICE_MISMATCH" in detail["explanation"]
    bad = c.post(f"/reviews/{r['invoice_id']}", json={"reviewer": "x", "role": "ap_clerk", "action": "approve", "reason": ""})
    assert bad.status_code == 409
    ok = c.post(f"/reviews/{r['invoice_id']}", json={"reviewer": "x", "role": "ap_manager", "action": "reject",
                                                      "reason": "price above contract, asked vendor for credit note"})
    assert ok.json()["status"] == "REJECTED"
    audit = c.get(f"/audit/{r['invoice_id']}").json()
    assert audit["chain_ok"] and [e["event_type"] for e in audit["events"]][0] == "RECEIVED"
