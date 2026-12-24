import sqlite3

import pytest

from docintel.audit.store import AuditStore
from docintel.review import ReviewError, submit_review


def _pending(processed, scenario):
    pipe, results = processed
    return next(r for gt, r in results if gt["scenario"] == scenario
                and pipe.store.invoice(r.invoice_id)["status"] in ("PENDING_REVIEW", "BLOCKED"))


def test_chain_intact_and_append_only(processed):
    pipe, _ = processed
    assert pipe.store.verify_chain()[0]
    with pytest.raises(sqlite3.DatabaseError):
        pipe.store.conn.execute("UPDATE audit_events SET payload = '{}' WHERE seq = 1")
    with pytest.raises(sqlite3.DatabaseError):
        pipe.store.conn.execute("DELETE FROM audit_events WHERE seq = 1")


def test_tampering_is_detected(tmp_path):
    s = AuditStore(tmp_path / "a.db")
    for i in range(3):
        s.append("x", "system", "E", {"i": i})
    assert s.verify_chain()[0]
    s.conn.executescript("DROP TRIGGER audit_no_update; UPDATE audit_events SET payload='{\"i\":99}' WHERE seq=2;")
    ok, msg = s.verify_chain()
    assert not ok and "event 2" in msg


def test_review_controls(processed):
    pipe, _ = processed
    r = _pending(processed, "bank_changed")  # requires controller
    with pytest.raises(ReviewError, match="reason"):
        submit_review(pipe.store, r.invoice_id, "alice", "controller", "approve", "ok")
    with pytest.raises(ReviewError, match="needs a controller"):
        submit_review(pipe.store, r.invoice_id, "bob", "ap_clerk", "approve", "called vendor, account confirmed")
    out = submit_review(pipe.store, r.invoice_id, "carol", "controller", "approve",
                        "Verified new account by call-back to known contact")
    assert out["status"] == "APPROVED"
    types = [e["event_type"] for e in pipe.store.events(r.invoice_id)]
    assert types[-2:] == ["REVIEW_ACTION", "STATUS_CHANGED"]


def test_two_approvals_and_segregation_of_duties(processed):
    pipe, results = processed
    r = next(r for gt, r in results if r.decision.approvals_required == 2
             and pipe.store.invoice(r.invoice_id)["status"] == "PENDING_REVIEW")
    submit_review(pipe.store, r.invoice_id, "dave", "controller", "approve", "matches PO and receipt")
    with pytest.raises(ReviewError, match="segregation"):
        submit_review(pipe.store, r.invoice_id, "dave", "controller", "approve", "approving again myself")
    assert pipe.store.invoice(r.invoice_id)["status"] == "PENDING_REVIEW"
    out = submit_review(pipe.store, r.invoice_id, "erin", "cfo", "approve", "second approval, reviewed evidence")
    assert out["status"] == "APPROVED"


def test_resubmitting_same_invoice_is_caught(processed):
    pipe, results = processed
    gt, r = next((gt, r) for gt, r in results if pipe.store.invoice(r.invoice_id)["status"] == "AUTO_APPROVED")
    again = pipe.process(r.source_path)
    assert any(f.code == "DUPLICATE_EXACT" for f in again.findings)


def test_reject_also_needs_the_required_role(processed):
    pipe, results = processed
    r = next(r for gt, r in results if gt["scenario"] == "bank_changed"
             and pipe.store.invoice(r.invoice_id)["status"] == "PENDING_REVIEW")
    with pytest.raises(ReviewError, match="needs a controller"):
        submit_review(pipe.store, r.invoice_id, "clerk1", "ap_clerk", "reject", "looks suspicious to me")
    out = submit_review(pipe.store, r.invoice_id, "ctrl1", "controller", "reject", "vendor denies sending this invoice")
    assert out["status"] == "REJECTED"
    with pytest.raises(ReviewError, match="already rejected"):
        submit_review(pipe.store, r.invoice_id, "ctrl2", "controller", "reject", "rejecting it a second time")


def test_reprocess_supersedes_old_record(processed):
    from docintel.review import reprocess

    pipe, results = processed
    r = next(r for gt, r in results if gt["scenario"] == "qty_mismatch"
             and pipe.store.invoice(r.invoice_id)["status"] == "PENDING_REVIEW")
    new_id = reprocess(pipe, r.invoice_id)
    assert pipe.store.invoice(r.invoice_id)["status"] == "SUPERSEDED"
    new = pipe.store.invoice(new_id)
    assert new["status"] == "PENDING_REVIEW"
    # the replaced copy must not make the new run look like a duplicate of itself
    assert not any(c["code"] and c["code"].startswith("DUPLICATE") for c in new["result"]["checks"] if not c["passed"])
    assert "SUPERSEDED" in [e["event_type"] for e in pipe.store.events(r.invoice_id)]
