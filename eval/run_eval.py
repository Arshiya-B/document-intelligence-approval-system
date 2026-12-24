"""Evaluate the pipeline against synthetic ground truth at five levels.

  1. field extraction accuracy (+ confidence calibration)
  2. match accuracy (PO identification, line-pair mapping)
  3. exception recall per category (+ false alarms on clean invoices)
  4. decision quality: false approvals (the number that must be 0), straight-through rate
  5. operations: latency per stage, estimated review time saved

Usage:
  python eval/run_eval.py                       # offline (mock extractor + fuzzy mapper)
  python eval/run_eval.py --extractor claude    # Claude vision extractor + Claude mapper (needs API key)
  python eval/run_eval.py --extractor claude --limit 10
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import tempfile
import time
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from docintel.audit.store import AuditStore  # noqa: E402
from docintel.config import GROUND_TRUTH_DIR, INVOICE_DIR, load_policy  # noqa: E402
from docintel.models import ProcessResult  # noqa: E402
from docintel.pipeline import Pipeline, build_components  # noqa: E402

FIELDS = ["vendor_name", "vendor_tax_id", "invoice_number", "invoice_date", "po_number", "currency",
          "subtotal", "tax", "total", "bank_account"]
CATEGORIES = ["duplicate", "bank_change", "missing_po", "qty_mismatch", "price_mismatch", "unreadable",
              "arithmetic", "unknown_vendor"]
CONF_BUCKETS = [(0.0, 0.5), (0.5, 0.85), (0.85, 0.95), (0.95, 1.01)]


def _norm_value(name: str, v) -> str | None:
    if v is None:
        return None
    s = str(v)
    if name == "vendor_name":
        return " ".join(s.lower().replace(".", "").replace(",", "").split())
    if name in ("subtotal", "tax", "total"):
        return str(Decimal(s).quantize(Decimal("0.01")))
    if name in ("bank_account", "po_number", "vendor_tax_id"):
        return s.replace(" ", "").upper()
    return s.strip()


def pct(n: float, d: float) -> float | None:
    return round(100 * n / d, 1) if d else None


def percentile(xs: list[float], p: float) -> float:
    if not xs:
        return 0.0
    xs = sorted(xs)
    k = (len(xs) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return round(xs[lo] + (xs[hi] - xs[lo]) * (k - lo), 1)


def evaluate(results: list[tuple[dict, ProcessResult]], policy) -> dict:
    # ---- 1. field extraction
    field_hits, field_tot = Counter(), Counter()
    calib = defaultdict(lambda: [0, 0])
    line_hits = line_tot = 0
    for gt, r in results:
        for f in FIELDS:
            want = _norm_value(f, gt["fields"][f])
            got = _norm_value(f, getattr(r.normalized, f))
            ok = want == got
            field_tot[f] += 1
            field_hits[f] += ok
            conf = r.extracted.f(f).confidence
            for lo, hi in CONF_BUCKETS:
                if lo <= conf < hi:
                    calib[f"{lo:.2f}-{min(hi, 1):.2f}"][0] += ok
                    calib[f"{lo:.2f}-{min(hi, 1):.2f}"][1] += 1
        for i, gl in enumerate(gt["lines"]):
            line_tot += 1
            if i < len(r.normalized.lines):
                nl = r.normalized.lines[i]
                line_hits += (str(nl.quantity) == gl["quantity"] and str(nl.unit_price) == gl["unit_price"]
                              and str(nl.amount) == gl["amount"])
    extraction = {
        "per_field_accuracy_pct": {f: pct(field_hits[f], field_tot[f]) for f in FIELDS},
        "overall_field_accuracy_pct": pct(sum(field_hits.values()), sum(field_tot.values())),
        "line_item_accuracy_pct": pct(line_hits, line_tot),
        "calibration": {b: {"n": v[1], "accuracy_pct": pct(v[0], v[1])} for b, v in sorted(calib.items())},
    }

    # ---- 2. match accuracy
    po_hit = po_tot = pair_hit = pair_tot = conf_pairs = conf_pairs_ok = 0
    floor = policy["matching"]["mapping_score_floor"]
    for gt, r in results:
        if gt["po_number"] is None:
            continue
        po_tot += 1
        po_hit += (r.po_number or "").upper() == gt["po_number"].upper()
        pred = {m.invoice_line: m for m in (r.mapping.mappings if r.mapping else [])}
        for i, gl in enumerate(gt["lines"]):
            pair_tot += 1
            m = pred.get(i)
            ok = m is not None and m.po_line_no == gl["po_line_no"]
            pair_hit += ok
            if m is not None and m.po_line_no is not None and m.score >= floor:
                conf_pairs += 1
                conf_pairs_ok += ok
    matching = {
        "po_identification_accuracy_pct": pct(po_hit, po_tot),
        "line_pair_accuracy_pct": pct(pair_hit, pair_tot),
        "confident_pair_precision_pct": pct(conf_pairs_ok, conf_pairs),
        "confident_pair_coverage_pct": pct(conf_pairs, pair_tot),
        "n_invoices_with_po": po_tot, "n_line_pairs": pair_tot,
    }

    # ---- 3. exceptions
    tp, fn = Counter(), Counter()
    missed = []
    clean_total = clean_alarm = 0
    for gt, r in results:
        cats = {policy.finding_cfg(f.code or "")["category"] for f in r.findings}
        for c in gt["expected_categories"]:
            if c in cats:
                tp[c] += 1
            else:
                fn[c] += 1
                missed.append({"doc_id": gt["doc_id"], "category": c, "scenario": gt["scenario"]})
        if not gt["expected_categories"]:
            clean_total += 1
            if cats:
                clean_alarm += 1
    exceptions = {
        "recall_by_category_pct": {c: pct(tp[c], tp[c] + fn[c]) for c in CATEGORIES if tp[c] + fn[c]},
        "overall_recall_pct": pct(sum(tp.values()), sum(tp.values()) + sum(fn.values())),
        "missed": missed,
        "false_alarm_rate_on_clean_pct": pct(clean_alarm, clean_total),
        "clean_invoices": clean_total,
    }

    # ---- 4. decisions
    confusion = Counter()
    false_approvals = []
    for gt, r in results:
        exp, got = gt["expected_decision"], r.decision.outcome.value
        confusion[f"{exp} -> {got}"] += 1
        if got == "AUTO_APPROVE" and exp != "AUTO_APPROVE":
            false_approvals.append({"doc_id": gt["doc_id"], "scenario": gt["scenario"], "expected": exp})
    n = len(results)
    should_auto = sum(gt["expected_decision"] == "AUTO_APPROVE" for gt, _ in results)
    did_auto_ok = sum(gt["expected_decision"] == "AUTO_APPROVE" and r.decision.outcome.value == "AUTO_APPROVE"
                      for gt, r in results)
    auto = sum(r.decision.outcome.value == "AUTO_APPROVE" for _, r in results)
    decisions = {
        "false_approvals": len(false_approvals),
        "false_approval_rate_pct": pct(len(false_approvals), n),
        "false_approval_cases": false_approvals,
        "decision_accuracy_pct": pct(sum(gt["expected_decision"] == r.decision.outcome.value for gt, r in results), n),
        "straight_through_rate_pct": pct(did_auto_ok, should_auto),
        "automation_rate_pct": pct(auto, n),
        "confusion": dict(sorted(confusion.items())),
    }

    # ---- 5. operations
    stages = defaultdict(list)
    for _, r in results:
        for k, v in r.timings_ms.items():
            stages[k].append(v)
    latency = {k: {"p50_ms": percentile(v, .5), "p95_ms": percentile(v, .95), "mean_ms": round(statistics.mean(v), 1)}
               for k, v in stages.items()}
    rt = policy["review_time"]
    routed = n - auto
    manual = n * rt["manual_minutes_per_invoice"]
    assisted = routed * rt["exception_review_minutes"] + auto * rt["auto_approved_spot_check_minutes"]
    review_time = {
        "assumptions": rt, "invoices": n, "auto_approved": auto, "routed_to_human": routed,
        "manual_minutes": round(manual, 1), "assisted_minutes": round(assisted, 1),
        "minutes_saved": round(manual - assisted, 1), "pct_saved": pct(manual - assisted, manual),
        "minutes_saved_per_invoice": round((manual - assisted) / n, 2) if n else 0,
    }
    return {"extraction": extraction, "matching": matching, "exceptions": exceptions, "decisions": decisions,
            "latency": latency, "review_time": review_time}


def to_markdown(rep: dict, meta: dict) -> str:
    e, m, x, d, rt = rep["extraction"], rep["matching"], rep["exceptions"], rep["decisions"], rep["review_time"]
    out = [f"# Evaluation — {meta['extractor']} / {meta['mapper']}", "",
           f"{meta['invoices']} invoices · policy {meta['policy_version']} ({meta['policy_hash']}) · {meta['run_at']}", "",
           "## Headline", "",
           "| Metric | Value |", "|---|---|",
           f"| **False approvals** (auto-approved but should not have been) | **{d['false_approvals']}** ({d['false_approval_rate_pct']}%) |",
           f"| Exception recall | {x['overall_recall_pct']}% |",
           f"| Field extraction accuracy | {e['overall_field_accuracy_pct']}% |",
           f"| Line-pair match accuracy | {m['line_pair_accuracy_pct']}% |",
           f"| Decision accuracy | {d['decision_accuracy_pct']}% |",
           f"| Straight-through rate (clean invoices auto-approved) | {d['straight_through_rate_pct']}% |",
           f"| End-to-end latency p50 / p95 | {rep['latency']['total']['p50_ms']} / {rep['latency']['total']['p95_ms']} ms |",
           f"| Est. review time saved | {rt['minutes_saved']} min ({rt['pct_saved']}%) |", "",
           "## 1. Field extraction", "", "| Field | Accuracy |", "|---|---|",
           *[f"| {k} | {v}% |" for k, v in e["per_field_accuracy_pct"].items()],
           f"| *line items (qty, price, amount all exact)* | {e['line_item_accuracy_pct']}% |", "",
           "Confidence calibration (all header fields): accuracy should rise with confidence.", "",
           "| Confidence | n | Accuracy |", "|---|---|---|",
           *[f"| {b} | {v['n']} | {v['accuracy_pct']}% |" for b, v in e["calibration"].items()], "",
           "## 2. Matching", "",
           f"- PO identified correctly: {m['po_identification_accuracy_pct']}% of {m['n_invoices_with_po']} invoices with a real PO",
           f"- Line pairs correct: {m['line_pair_accuracy_pct']}% of {m['n_line_pairs']}",
           f"- Pairs above the confidence floor: {m['confident_pair_coverage_pct']}% of lines, "
           f"precision {m['confident_pair_precision_pct']}% (the rest go to a reviewer)", "",
           "## 3. Exceptions", "", "| Category | Recall |", "|---|---|",
           *[f"| {k} | {v}% |" for k, v in x["recall_by_category_pct"].items()], "",
           f"False alarm rate on clean invoices: {x['false_alarm_rate_on_clean_pct']}% of {x['clean_invoices']}"
           " (routed to a human although nothing was wrong; costs time, not money).", ""]
    if x["missed"]:
        out += ["Missed:", *[f"- {mm['doc_id']} ({mm['scenario']}): {mm['category']}" for mm in x["missed"]], ""]
    out += ["## 4. Decisions", "", "| Expected -> Actual | Count |", "|---|---|",
            *[f"| {k} | {v} |" for k, v in d["confusion"].items()], ""]
    if d["false_approval_cases"]:
        out += ["**False approvals:**", *[f"- {c['doc_id']} ({c['scenario']}, expected {c['expected']})"
                                          for c in d["false_approval_cases"]], ""]
    out += ["## 5. Latency (ms)", "", "| Stage | p50 | p95 | mean |", "|---|---|---|---|",
            *[f"| {k} | {v['p50_ms']} | {v['p95_ms']} | {v['mean_ms']} |" for k, v in rep["latency"].items()], "",
            "## Review time estimate", "",
            f"Manual baseline {rt['invoices']} x {rt['assumptions']['manual_minutes_per_invoice']} min = {rt['manual_minutes']} min. "
            f"With the system: {rt['routed_to_human']} routed x {rt['assumptions']['exception_review_minutes']} min + "
            f"{rt['auto_approved']} auto-approved x {rt['assumptions']['auto_approved_spot_check_minutes']} min spot check "
            f"= {rt['assisted_minutes']} min. Saved {rt['minutes_saved']} min ({rt['pct_saved']}%). "
            "Assumptions are in config/policy.yaml -> review_time.", ""]
    return "\n".join(out)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--extractor", default="mock", choices=["mock", "claude"])
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--out", default=str(ROOT / "eval" / "results"))
    args = ap.parse_args()

    policy = load_policy()
    extractor, mapper = build_components(args.extractor)
    with tempfile.TemporaryDirectory() as tmp:
        pipe = Pipeline(extractor=extractor, mapper=mapper, store=AuditStore(Path(tmp) / "eval.db"), policy=policy)
        gts = [json.loads(p.read_text()) for p in sorted(GROUND_TRUTH_DIR.glob("*.json"))]
        if not gts:
            sys.exit("No ground truth found. Run: python synth/generate.py")
        if args.limit:
            gts = gts[: args.limit]
        results = []
        for i, gt in enumerate(gts, 1):
            r = pipe.process(INVOICE_DIR / gt["file"])
            results.append((gt, r))
            print(f"[{i:>3}/{len(gts)}] {gt['doc_id']} {gt['scenario']:<18} -> {r.decision.outcome.value:<13} "
                  f"({r.timings_ms['total']:.0f} ms)", file=sys.stderr)
        chain_ok, chain_msg = pipe.store.verify_chain()

    rep = evaluate(results, policy)
    meta = {"extractor": extractor.name, "mapper": mapper.name, "invoices": len(results),
            "policy_version": policy["version"], "policy_hash": policy.version_hash,
            "run_at": time.strftime("%Y-%m-%d %H:%M:%S"), "audit_chain": chain_msg}
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    stem = f"{args.extractor}_{time.strftime('%Y%m%d_%H%M%S')}"
    (out / f"{stem}.json").write_text(json.dumps({"meta": meta, **rep}, indent=2, default=str))
    md = to_markdown(rep, meta)
    (out / f"{stem}.md").write_text(md)
    (out / f"latest_{args.extractor}.md").write_text(md)
    print(md)
    print(f"\nAudit chain: {chain_msg}\nWrote {out / stem}.json/.md")
    if not chain_ok:
        sys.exit(2)


if __name__ == "__main__":
    main()
