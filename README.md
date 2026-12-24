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

## Setup

### Prerequisites

- Python **3.10 or newer** (developed on 3.12). Check with `python3 --version`.
- Git.
- An Anthropic API key is **optional**. Without one, everything runs offline with the mock extractor and the fuzzy line mapper.

### 1. Clone and create a virtual environment

```bash
git clone https://github.com/Arshiya-B/document-intelligence-approval-system.git
cd document-intelligence-approval-system

python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
```

### 2. Install

```bash
pip install --upgrade pip
pip install -e ".[dev]"
```

This installs the `docintel` package in editable mode, along with the local OCR engine (RapidOCR on ONNX Runtime) and the test dependencies.

### 3. Configure (optional)

```bash
cp .env.example .env               # Windows: copy .env.example .env
```

| Variable | Default | Meaning |
|---|---|---|
| `ANTHROPIC_API_KEY` | empty | Needed only when `EXTRACTOR=claude` |
| `EXTRACTOR` | `mock` | `mock` (offline) or `claude` |
| `CLAUDE_MODEL` | `claude-opus-5-5` | Model used by the Claude extractor and mapper |
| `DOCINTEL_DB` | `data/docintel.db` | SQLite audit database, relative to the repo root |

You can skip this step to run offline.

### 4. Generate the synthetic data

The invoices, vendor master, POs and ledger are not committed, so generate them once:

```bash
python synth/generate.py           # 62 invoices, 8 vendors, POs, ledger, ground truth -> data/
```

To get a different dataset, use `--seed N`. To write somewhere else, use `--out DIR`.

### 5. Check the install

```bash
pytest                             # 57 tests; generates its own dataset in a temp dir
python eval/run_eval.py            # offline eval -> eval/results/latest_mock.md
```

### 6. Run the app

Start the API and the reviewer UI in separate terminals, with the virtual environment active in each:

```bash
uvicorn docintel.api.app:app --reload        # REST API on http://localhost:8000 (docs at /docs)
streamlit run src/docintel/ui/reviewer.py    # reviewer workstation on http://localhost:8501
```

To test the controls by hand, upload the images in `data/test_pack/` through the reviewer UI. `data/test_pack/EXPECTED.md` lists the outcome each one should produce. To rebuild the pack, run `python synth/make_test_pack.py`.

### Using Claude

Set `ANTHROPIC_API_KEY` and `EXTRACTOR=claude` in `.env`, then run:

```bash
python eval/run_eval.py --extractor claude --limit 10
```

The extractor uses structured outputs. If a call fails, is refused or is truncated, the invoice fails closed to human review.

### VS Code

Select the `.venv` interpreter (**Python: Select Interpreter**). `.vscode/launch.json` has run configurations for data generation, both evals, the API and the UI.

### Troubleshooting

- **`ModuleNotFoundError: docintel`**: the virtual environment isn't active, or step 2 was skipped.
- **Missing files under `data/master` or `data/invoices`**: run step 4.
- **Starting over**: delete `data/docintel.db` to clear the audit log and review history. It is recreated on the next run.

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
