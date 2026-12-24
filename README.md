# Invoice Intelligence & Approval System

An accounts-payable workflow. It reads an invoice, extracts its fields along with where each one sits on the page, and validates the vendor and line items. It then runs a **2-way match** against the purchase order, applies the company approval policy, and sends exceptions to a human reviewer. Every decision is explained and written to a tamper-evident audit log.

## Design principle: probabilistic proposes, deterministic decides

| Step | Kind | Where |
|---|---|---|
| Read fields from a clean PDF or a bad scan | **Model** (Claude vision; offline heuristic fallback) | `extract/` |
| Decide which invoice line belongs to which PO line | **Model** (Claude; offline fuzzy fallback) | `match/line_mapper.py`, `match/claude_mapper.py` |
| Parse amounts/dates; reject anything garbled | Code | `extract/normalize.py` |
| Confidence floors, provenance check (cited tokens must contain the value) | Code | `validate/extraction.py`, `extract/claude_extractor.py` |
| Vendor master lookup, tax ID, **bank account change** | Code | `validate/vendor.py` |
| Line math, subtotal, total | Code (Decimal) | `validate/arithmetic.py` |
| **Duplicate** detection (exact, normalized number, same amount and date window) | Code | `validate/duplicates.py` |
| PO exists, belongs to vendor, open; **qty** and **price** within tolerance | Code | `match/two_way.py` |
| Outcome and required approver (amount matrix + finding escalation) | Code | `policy/engine.py`, `config/policy.yaml` |
| Approve / reject exceptions | **Human** (role checks, reason required, two approvers above $25k, no self-double-approval) | `review.py`, UI, API |

The model never sees the policy and never produces an outcome. Its output is a *proposal* with a confidence score and provenance. If the model call fails, refuses, or is truncated, the system **fails closed**: every field gets confidence 0 and the invoice goes to a human.

## Quick start

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
python synth/generate.py            # 62 invoices, 8 vendors, POs, ledger, ground truth
pytest                              # 34 tests
python eval/run_eval.py             # offline eval -> eval/results/latest_mock.md
uvicorn docintel.api.app:app        # REST API on :8000 (docs at /docs)
streamlit run src/docintel/ui/reviewer.py   # reviewer workstation
```

To use Claude, copy `.env.example` to `.env` and set `ANTHROPIC_API_KEY` and `EXTRACTOR=claude`. Then run `python eval/run_eval.py --extractor claude --limit 10`. The model is `claude-opus-5-5` with structured outputs, and it can be overridden with `CLAUDE_MODEL`.

In VS Code, select the `.venv` interpreter. `.vscode/launch.json` has run configurations for data generation, both evals, the API and the UI.

## Failure cases in the synthetic set

| Scenario | Count | Expected outcome |
|---|---|---|
| Clean, < $5k (some mildly degraded scans) | 22 | auto-approve |
| Clean, reworded line descriptions, no SKU | 4 | auto-approve (needs a semantic mapper) |
| Clean, high value ($6k–$90k) | 6 | review at ap_manager / controller (2 approvals) |
| Exact duplicate of a paid invoice | 4 | **blocked** |
| Near duplicate (`GLX/26/0123` vs `GLX260123`) | 2 | review |
| Changed bank account | 4 | review, escalated to **controller** |
| Missing PO / non-existent PO | 4 | review |
| Quantity over PO | 4 | review |
| Unit price over tolerance | 4 | review |
| Unreadable field (smudged total, invoice number or bank account) | 4 | review |
| Arithmetic error | 2 | review |
| Unknown vendor | 2 | review, ap_manager+ |

## Evaluation levels

`eval/run_eval.py` reports:
1. **Field extraction accuracy** per field, line-item accuracy, and confidence calibration (accuracy by confidence bucket).
2. **Match accuracy**: PO identification, line-pair accuracy, and precision of the pairs confident enough to skip a human.
3. **Exception recall** per category, plus the false-alarm rate on clean invoices.
4. **False approvals**: auto-approved invoices that should not have been. This is the number that must stay at 0. Also decision accuracy and straight-through rate.
5. **Latency** p50/p95 per stage, and **estimated review time saved** (assumptions in `config/policy.yaml → review_time`).

## Audit trail

Every invoice writes these events: `RECEIVED` (file SHA-256), `EXTRACTED` (extractor, model, prompt version, per-field value, confidence and bbox), `MAPPING_PROPOSED`, `CHECKS_EVALUATED` (every rule, pass or fail, with inputs and tolerance), `DECISION` (policy version + hash), then `REVIEW_ACTION` / `STATUS_CHANGED`.

Events are SHA-256 hash-chained in SQLite, and triggers block UPDATE/DELETE. `GET /audit/verify` detects any edit.

## Layout

```
config/policy.yaml          thresholds, approval matrix, finding -> action/escalation
synth/generate.py           synthetic invoices (3 layouts, scans + simulated OCR) and ground truth
src/docintel/
  ingest/layout.py          PDF words+bboxes / OCR sidecar tokens, page rendering
  extract/                  mock + Claude extractors, deterministic normalization
  validate/                 extraction, vendor, arithmetic, duplicate checks
  match/                    line mappers (probabilistic) + 2-way match (deterministic)
  policy/engine.py          outcome + required approver
  audit/                    hash-chained store, plain-language explanation
  pipeline.py, review.py    orchestration, human review controls
  api/app.py, ui/reviewer.py
eval/run_eval.py            five-level evaluation report
tests/                      rules, end-to-end failure cases, audit tamper, review controls, API, Claude fail-closed
```

## Known limits

- Scanned images rely on an OCR token sidecar. The generator simulates one. For real scans, plug Tesseract or Textract into `ingest/layout.py`, or use the Claude extractor, which reads the image directly.
- The offline extractor is tuned to the three synthetic layouts. Real invoices need the Claude extractor.
- Single-page invoices; USD-only approval thresholds.
