"""REST API.

  POST /invoices            upload a PDF/PNG (or pass ?path= for a file on disk) -> process
  GET  /invoices            list (filter ?status=PENDING_REVIEW)
  GET  /invoices/{id}       full result + decision explanation
  GET  /queue               reviewer queue (PENDING_REVIEW + BLOCKED)
  POST /reviews/{id}        human decision {reviewer, role, action, reason}
  GET  /audit/{id}          event trail for one invoice + chain verification
  GET  /audit/verify        verify the whole hash chain

Run: uvicorn docintel.api.app:app --reload
"""
from __future__ import annotations

import shutil
import tempfile
from functools import lru_cache
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from pydantic import BaseModel

from docintel.audit.explain import explain
from docintel.config import DATA_DIR
from docintel.models import ProcessResult
from docintel.pipeline import Pipeline
from docintel.review import ReviewError, submit_review

app = FastAPI(title="Invoice Intelligence & Approval", version="0.1.0")
UPLOAD_DIR = DATA_DIR / "uploads"


@lru_cache(maxsize=1)
def pipeline() -> Pipeline:
    return Pipeline()


class ReviewIn(BaseModel):
    reviewer: str
    role: str
    action: str  # approve | reject
    reason: str


@app.post("/invoices")
async def create_invoice(file: UploadFile | None = File(None), path: str | None = Query(None)):
    if file is None and path is None:
        raise HTTPException(400, "upload a file or pass ?path=")
    if file is not None:
        suffix = Path(file.filename or "upload.pdf").suffix.lower()
        if suffix not in (".pdf", ".png", ".jpg", ".jpeg"):
            raise HTTPException(415, "only PDF/PNG/JPG invoices are accepted")
        UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=UPLOAD_DIR, suffix=suffix, delete=False,
                                         prefix=Path(file.filename or "upload").stem + "_") as tmp:
            shutil.copyfileobj(file.file, tmp)
        target = Path(tmp.name)
    else:
        target = Path(path)
        if not target.exists():
            raise HTTPException(404, f"{path} not found")
    r = pipeline().process(target)
    return {"invoice_id": r.invoice_id, "outcome": r.decision.outcome, "required_role": r.decision.required_role,
            "approvals_required": r.decision.approvals_required, "reasons": r.decision.reasons}


@app.get("/invoices")
def list_invoices(status: str | None = None):
    return pipeline().store.list_invoices([status] if status else None)


@app.get("/queue")
def queue():
    return pipeline().store.list_invoices(["PENDING_REVIEW", "BLOCKED"])


@app.get("/invoices/{invoice_id}")
def get_invoice(invoice_id: str):
    inv = pipeline().store.invoice(invoice_id)
    if not inv:
        raise HTTPException(404, "not found")
    if inv.get("result"):
        inv["explanation"] = explain(ProcessResult.model_validate(inv["result"]))
    inv["reviews"] = pipeline().store.reviews(invoice_id)
    return inv


@app.post("/reviews/{invoice_id}")
def review(invoice_id: str, body: ReviewIn):
    try:
        return submit_review(pipeline().store, invoice_id, body.reviewer, body.role, body.action, body.reason)
    except ReviewError as e:
        raise HTTPException(409, str(e)) from e


@app.get("/audit/verify")
def verify():
    ok, msg = pipeline().store.verify_chain()
    return {"ok": ok, "message": msg}


@app.get("/audit/{invoice_id}")
def audit(invoice_id: str):
    ok, msg = pipeline().store.verify_chain()
    return {"chain_ok": ok, "chain_message": msg, "events": pipeline().store.events(invoice_id)}
