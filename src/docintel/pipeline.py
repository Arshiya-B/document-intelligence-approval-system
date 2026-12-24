"""Orchestration: ingest -> extract (model) -> normalize -> validate -> map (model) -> match -> policy -> audit.

Probabilistic steps (extract, map) only produce proposals. Every step after them is deterministic and
recorded. The model never chooses the outcome; `policy.engine.decide` does, from check results alone.
"""
from __future__ import annotations

import hashlib
import os
import time
import uuid
from pathlib import Path

from docintel.audit.store import AuditStore
from docintel.config import Policy, db_path, load_policy
from docintel.extract.base import Extractor
from docintel.extract.normalize import normalize
from docintel.ingest.layout import load_layout
from docintel.master import MasterData
from docintel.match.line_mapper import LineMapper
from docintel.match.two_way import check_po, two_way_match
from docintel.models import CheckResult, Outcome, ProcessResult
from docintel.policy.engine import decide
from docintel.validate.arithmetic import check_arithmetic
from docintel.validate.duplicates import check_duplicates
from docintel.validate.extraction import check_extraction
from docintel.validate.payment import check_codes, check_payment
from docintel.validate.vendor import match_vendor

STATUS_FOR = {Outcome.AUTO_APPROVE: "AUTO_APPROVED", Outcome.NEEDS_REVIEW: "PENDING_REVIEW",
              Outcome.AUTO_REJECT: "BLOCKED"}


def build_components(kind: str | None = None) -> tuple[Extractor, LineMapper]:
    kind = (kind or os.environ.get("EXTRACTOR", "mock")).strip().lower()
    if kind == "claude":
        from docintel.extract.claude_extractor import ClaudeExtractor, make_client
        from docintel.match.claude_mapper import ClaudeLineMapper

        client = make_client()
        return ClaudeExtractor(client=client), ClaudeLineMapper(client=client)
    from docintel.extract.mock_extractor import MockExtractor
    from docintel.match.line_mapper import FuzzyLineMapper

    return MockExtractor(), FuzzyLineMapper()


class Pipeline:
    def __init__(self, extractor: Extractor | None = None, mapper: LineMapper | None = None,
                 store: AuditStore | None = None, master: MasterData | None = None, policy: Policy | None = None):
        if extractor is None or mapper is None:
            e, m = build_components()
            extractor, mapper = extractor or e, mapper or m
        self.extractor, self.mapper = extractor, mapper
        self.store = store or AuditStore(db_path())
        self.master = master or MasterData.load()
        self.policy = policy or load_policy()

    @staticmethod
    def _detect_codes(layout) -> list[dict]:
        """QR codes on scanned/photographed invoices (bbox converted to layout units for highlighting)."""
        if layout.kind != "image":
            return []
        try:
            from docintel.ingest.layout import render_page
            from docintel.ingest.ocr import detect_codes

            codes = detect_codes(render_page(layout))
        except Exception:
            return []
        for c in codes:
            c["bbox"] = [v / layout.image_scale for v in c.pop("bbox_px")]
        return codes

    def process(self, path: str | Path) -> ProcessResult:
        path = Path(path)
        timings: dict[str, float] = {}
        t_all = time.perf_counter()
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        invoice_id = f"{path.stem}-{uuid.uuid4().hex[:8]}"
        self.store.append(invoice_id, "system", "RECEIVED", {"file": str(path), "sha256": sha})
        self.store.upsert_invoice(id=invoice_id, doc_id=path.stem, source_path=str(path), file_sha256=sha,
                                  status="PROCESSING")

        t = time.perf_counter()
        layout = load_layout(path)
        codes = self._detect_codes(layout)
        timings["ingest"] = (time.perf_counter() - t) * 1000

        t = time.perf_counter()
        extracted = self.extractor.extract(layout)
        timings["extract"] = (time.perf_counter() - t) * 1000
        self.store.append(invoice_id, f"model:{extracted.extractor}", "EXTRACTED", {
            "extractor": extracted.extractor, "ocr_engine": layout.ocr_engine, "tokens_read": len(layout.tokens), "model": extracted.model, "prompt_version": extracted.prompt_version,
            "fields": {k: {"value": v.value, "confidence": v.confidence, "bbox": v.bbox} for k, v in extracted.fields.items()},
            "line_count": len(extracted.lines), "notes": extracted.notes})

        t = time.perf_counter()
        norm = normalize(extracted)
        checks: list[CheckResult] = check_extraction(extracted, norm, self.policy, layout.ocr_engine,
                                                     len(layout.tokens))
        vendor, vchecks = match_vendor(norm, self.master, self.policy)
        checks += vchecks
        checks += check_arithmetic(norm, self.policy)
        checks += check_payment(norm, self.policy)
        checks += check_codes(codes)
        prior = self.master.ledger + self.store.prior_invoices(exclude_id=invoice_id)
        checks += check_duplicates(norm, vendor.vendor_id, prior, self.policy)
        timings["validate"] = (time.perf_counter() - t) * 1000

        po_readable = "po_number" not in norm.parse_errors and \
            extracted.f("po_number").confidence >= self.policy["extraction"]["field_confidence_floor"]
        po, pchecks = check_po(norm, vendor.vendor_id, self.master, po_readable)
        checks += pchecks
        mapping, line_matches = None, []
        if po is not None and norm.lines:
            t = time.perf_counter()
            try:
                mapping = self.mapper.propose(norm, po)
            except Exception as e:  # mapper failure -> every line unmatched -> human
                from docintel.models import LineMapping, MappingProposal

                mapping = MappingProposal(mapper=getattr(self.mapper, "name", "mapper"), mappings=[
                    LineMapping(invoice_line=l.index, po_line_no=None, score=0.0, rationale=f"mapper error: {e}")
                    for l in norm.lines])
            timings["map"] = (time.perf_counter() - t) * 1000
            self.store.append(invoice_id, f"model:{mapping.mapper}", "MAPPING_PROPOSED", mapping.model_dump(mode="json"))
            t = time.perf_counter()
            line_matches, mchecks = two_way_match(norm, po, mapping, self.policy)
            checks += mchecks
            timings["match"] = (time.perf_counter() - t) * 1000

        t = time.perf_counter()
        decision = decide(checks, norm, self.policy)
        timings["policy"] = (time.perf_counter() - t) * 1000
        timings["total"] = (time.perf_counter() - t_all) * 1000

        result = ProcessResult(ocr_engine=layout.ocr_engine, codes=codes, invoice_id=invoice_id, doc_id=path.stem, source_path=str(path), extracted=extracted,
                               normalized=norm, vendor=vendor, po_number=po.po_number if po else None,
                               mapping=mapping, line_matches=line_matches, checks=checks, decision=decision,
                               timings_ms={k: round(v, 2) for k, v in timings.items()})
        self.store.append(invoice_id, "system", "CHECKS_EVALUATED",
                          {"checks": [c.model_dump(mode="json") for c in checks]})
        self.store.append(invoice_id, "policy-engine", "DECISION", decision.model_dump(mode="json"))
        self.store.upsert_invoice(
            id=invoice_id, status=STATUS_FOR[decision.outcome], outcome=decision.outcome.value,
            vendor_id=vendor.vendor_id, invoice_number=norm.invoice_number,
            invoice_date=norm.invoice_date.isoformat() if norm.invoice_date else None,
            total=str(norm.total) if norm.total is not None else None, required_role=decision.required_role,
            approvals_required=decision.approvals_required, result_json=result.model_dump_json())
        return result


__all__ = ["Pipeline", "build_components", "STATUS_FOR"]
