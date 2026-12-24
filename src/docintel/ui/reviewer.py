"""Streamlit reviewer workstation.

Run: streamlit run src/docintel/ui/reviewer.py
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import streamlit as st  # noqa: E402
from PIL import ImageDraw  # noqa: E402

from docintel.audit.explain import explain  # noqa: E402
from docintel.audit.summary import GROUPS, reviewer_summary  # noqa: E402
from docintel.config import DATA_DIR, INVOICE_DIR, load_policy  # noqa: E402
from docintel.ingest.layout import load_layout, render_page  # noqa: E402
from docintel.models import ProcessResult  # noqa: E402
from docintel.pipeline import Pipeline  # noqa: E402
from docintel.review import REVIEWABLE, ReviewError, reprocess, submit_review  # noqa: E402

st.set_page_config(page_title="AP Invoice Review", layout="wide")
policy = load_policy()
ROLES = sorted(policy["approval"]["role_rank"], key=policy.role_rank)
ROLE_NAME = {"ap_clerk": "AP clerk", "ap_manager": "AP manager", "controller": "Controller", "cfo": "CFO"}
STATUS = {  # status -> (icon, label shown to reviewers)
    "PENDING_REVIEW": ("🟡", "Waiting for review"), "BLOCKED": ("⛔", "Payment blocked"),
    "AUTO_APPROVED": ("🟢", "Auto-approved"), "APPROVED": ("✅", "Approved"), "REJECTED": ("❌", "Rejected"),
    "SUPERSEDED": ("♻️", "Replaced by a newer run"), "PROCESSING": ("⏳", "Processing"),
}
VIEWS = {
    "To review": ["PENDING_REVIEW", "BLOCKED"],
    "Approved": ["APPROVED", "AUTO_APPROVED"],
    "Rejected": ["REJECTED"],
    "All": None,
}


@st.cache_resource
def get_pipeline() -> Pipeline:
    return Pipeline()


pipe = get_pipeline()
store = pipe.store


def role_name(r: str | None) -> str:
    return ROLE_NAME.get(r or "", r or "?")


def when(ts: str | None) -> str:
    try:
        return datetime.fromisoformat(ts).astimezone().strftime("%b %d, %H:%M")
    except Exception:
        return ts or ""


def label(row: dict) -> str:
    icon = STATUS.get(row["status"], ("", ""))[0]
    vendor = row.get("master_vendor_name") or row.get("vendor_name") or "Unknown vendor"
    total = f"${float(row['total']):,.2f}" if row.get("total") else "amount unreadable"
    num = row.get("invoice_number") or "no invoice #"
    old = " · ⚠️ old check, reprocess" if row.get("stale") else ""
    return f"{icon} {vendor} · {total} · {num} · {row['doc_id'][:28]} · {when(row['created_at'])}{old}"


# ------------------------------------------------------------------ sidebar: intake
with st.sidebar:
    st.header("Add invoices")
    st.caption(f"Reader: **{pipe.extractor.name}** · line matcher: **{pipe.mapper.name}**")
    up = st.file_uploader("Upload an invoice (PDF / PNG / JPG)", type=["pdf", "png", "jpg", "jpeg"])
    if up is not None and st.button("Process upload", type="primary"):
        dest = DATA_DIR / "uploads" / up.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(up.getvalue())
        with st.spinner("Reading and checking…"):
            r = pipe.process(dest)
        st.session_state["select"] = r.invoice_id
        st.session_state["view"] = "To review" if r.decision.outcome.value != "AUTO_APPROVE" else "Approved"
        st.rerun()
    samples = sorted([p for p in INVOICE_DIR.glob("inv_*") if p.suffix in (".pdf", ".png")])
    if samples:
        with st.expander("Load sample invoices"):
            n = st.number_input("How many", 1, len(samples), min(10, len(samples)))
            if st.button("Process samples"):
                for p in samples[: int(n)]:
                    pipe.process(p)
                st.rerun()
    ok, msg = store.verify_chain()
    st.markdown(f"**Audit log:** {'✅ intact' if ok else '❌ ' + msg}")

# ------------------------------------------------------------------ flash message from last action
if "flash" in st.session_state:
    kind, text = st.session_state.pop("flash")
    getattr(st, kind)(text)

st.title("Invoice review")
everything = store.list_invoices()
count = {v: sum(r["status"] in (s or [r["status"]]) for r in everything) for v, s in VIEWS.items()}
view = st.radio("Show", list(VIEWS), horizontal=True, key="view",
                format_func=lambda v: f"{v} ({count[v]})")
rows = store.list_invoices(VIEWS[view])
if not rows:
    st.info({"To review": "Nothing waiting for review. 🎉 Upload an invoice from the sidebar.",
             "Approved": "No approved invoices yet.", "Rejected": "No rejected invoices yet."}.get(view, "No invoices yet."))
    st.stop()

ids = [r["id"] for r in reversed(rows)]  # newest first
labels = {r["id"]: label(r) for r in rows}
want = st.session_state.get("select")
idx = ids.index(want) if want in ids else 0
sel = st.selectbox("Invoice", ids, index=idx, format_func=lambda i: labels[i])
st.session_state["select"] = sel
inv = store.invoice(sel)
res = ProcessResult.model_validate(inv["result"])
d = res.decision
summary = reviewer_summary(res)
reviews = store.reviews(sel)
stale = not d.approval_basis  # produced before the current checks existed

# ------------------------------------------------------------------ header + verdict
icon, status_text = STATUS.get(inv["status"], ("", inv["status"]))
vendor = res.vendor.vendor_name or res.normalized.vendor_name or "Unknown vendor"
total = f"${res.normalized.total:,.2f}" if res.normalized.total is not None else "amount unreadable"
st.subheader(f"{vendor} · {total}")
st.caption(f"{icon} **{status_text}** · invoice {res.normalized.invoice_number or '—'} · "
           f"PO {res.po_number or res.normalized.po_number or '—'} · file `{Path(res.source_path).name}` · "
           f"received {when(inv['created_at'])}")
if stale:
    st.warning("This invoice was checked by an **older version** of the system, so its findings may be wrong or "
               "incomplete. Use **Reprocess** below to check it again with the current rules.")
kind, text = summary["verdict"]
{"ok": st.success, "stop": st.error, "hold": st.warning}[kind](text)

left, right = st.columns([1.05, 1])

# ------------------------------------------------------------------ right: issues + decision
with right:
    for g, issues in summary["groups"].items():
        gi, gname = GROUPS[g]
        st.markdown(f"#### {gi} {gname}")
        for i in issues:
            with st.container(border=True):
                st.markdown(f"**{i.title}**  \n{i.detail}")
                if i.action:
                    st.markdown(f"👉 *{i.action}*")
                st.caption(f"rule {i.rule_id} · {i.code}")
        if summary["group_action"].get(g):
            st.markdown(f"👉 **For all of the above:** *{summary['group_action'][g]}*")

    # ---- approval progress
    st.markdown("#### 👤 Who needs to sign off")
    need, req = d.approvals_required, d.required_role
    approvals = [r for r in reviews if r["action"] == "approve"]
    rejections = [r for r in reviews if r["action"] == "reject"]
    if inv["status"] == "AUTO_APPROVED":
        st.markdown("No one — approved automatically by policy.")
    else:
        eligible = [role_name(r) for r in ROLES if policy.role_rank(r) >= policy.role_rank(req)]
        st.markdown(f"**{need} approval{'s' if need > 1 else ''}** from a **{role_name(req)}** or above "
                    f"({', '.join(eligible)})" + (" — by two different people." if need > 1 else "."))
        st.progress(min(1.0, len(approvals) / max(need, 1)),
                    text=f"{len(approvals)} of {need} approval{'s' if need > 1 else ''} done")
        with st.expander("Why this level?"):
            for step in d.approval_basis or ["(not recorded: processed by an older version)"]:
                st.markdown(f"- {step}")
    for rv in reviews:
        mark = "✅ approved" if rv["action"] == "approve" else "❌ rejected"
        st.caption(f"{when(rv['ts'])} · **{rv['reviewer']}** ({role_name(rv['role'])}) {mark}: “{rv['reason']}”")

    # ---- decision form
    if inv["status"] in REVIEWABLE:
        st.markdown("#### ✍️ Your decision")
        with st.form("review", clear_on_submit=True):
            c1, c2 = st.columns(2)
            reviewer = c1.text_input("Your name")
            default_role = ROLES.index(req) if req in ROLES else 0
            role = c2.selectbox("Your role", ROLES, index=default_role, format_func=role_name)
            reason = st.text_area("Reason (saved to the audit log)",
                                  placeholder="e.g. Called vendor on file number; bank change confirmed")
            b1, b2 = st.columns(2)
            do_approve = b1.form_submit_button("✅ Approve", type="primary", width="stretch")
            do_reject = b2.form_submit_button("❌ Reject", width="stretch")
            if do_approve or do_reject:
                action = "approve" if do_approve else "reject"
                try:
                    out = submit_review(store, sel, reviewer, role, action, reason, policy)
                    if out["status"] == "REJECTED":
                        msg = (f"❌ Rejected {vendor} {total}. It has left the review queue and is in the "
                               f"**Rejected** tab.")
                    elif out["status"] == "APPROVED":
                        msg = f"✅ Approved {vendor} {total}. It is now in the **Approved** tab."
                    else:
                        left_n = need - len([r for r in out["reviews"] if r["action"] == "approve"])
                        msg = (f"✅ Your approval is recorded. {left_n} more approval from a different "
                               f"{role_name(req)} or above is needed, so it stays in **To review**.")
                    st.session_state["flash"] = ("success", msg)
                    if out["status"] != inv["status"]:
                        st.session_state.pop("select", None)  # move on to the next invoice
                    st.rerun()
                except ReviewError as e:
                    st.error(str(e))
        if st.button("♻️ Reprocess with current rules", help="Checks the same file again. This record is kept in "
                     "the audit log and marked as replaced."):
            new_id = reprocess(pipe, sel)
            st.session_state["select"] = new_id
            st.session_state["flash"] = ("info", "Reprocessed. The old record is marked “Replaced by a newer run” "
                                                 "(see the All tab).")
            st.rerun()
    elif inv["status"] in ("REJECTED", "APPROVED"):
        st.info(f"Decision is final: **{status_text.lower()}**. Every action is in the audit log below.")

# ------------------------------------------------------------------ left: page image
with left:
    layout = load_layout(res.source_path)
    img = render_page(layout).convert("RGB")
    draw = ImageDraw.Draw(img, "RGBA")
    flagged = {f.field for f in res.findings if f.field}
    s = layout.image_scale
    for name, f in res.extracted.fields.items():
        if f.bbox:
            x0, y0, x1, y1 = [v * s for v in f.bbox]
            bad = name in flagged
            draw.rectangle([x0 - 3, y0 - 3, x1 + 3, y1 + 3], outline=(220, 40, 40, 255) if bad else (40, 160, 90, 200),
                           width=3 if bad else 2, fill=(220, 40, 40, 40) if bad else None)
    for i, ln in enumerate(res.extracted.lines):
        for attr in ("quantity", "unit_price", "amount", "description"):
            f = getattr(ln, attr)
            if f.bbox and f"line{i}.{attr}" in flagged:
                x0, y0, x1, y1 = [v * s for v in f.bbox]
                draw.rectangle([x0 - 3, y0 - 3, x1 + 3, y1 + 3], outline=(220, 40, 40, 255), width=3,
                               fill=(220, 40, 40, 40))
    for c in res.codes:
        x0, y0, x1, y1 = [v * s for v in c["bbox"]]
        draw.rectangle([x0 - 4, y0 - 4, x1 + 4, y1 + 4], outline=(40, 160, 90, 255) if c["decoded"] else (220, 40, 40, 255),
                       width=4, fill=None if c["decoded"] else (220, 40, 40, 40))
    st.image(img, caption="Red = problem found here · green = read OK", width="stretch")
    with st.expander("What was read from the invoice"):
        st.dataframe([{"field": k.replace("_", " "), "value": v.value, "confidence": f"{v.confidence:.0%}",
                       "": "⚠️" if k in flagged else ""} for k, v in res.extracted.fields.items() if v.value],
                     hide_index=True, width="stretch")
    if res.line_matches:
        with st.expander(f"Matched against {res.po_number}", expanded=True):
            st.dataframe([{"invoice line": res.normalized.lines[m.invoice_line].description,
                           "PO line": m.po_line_no, "qty (inv / PO)": f"{m.invoice_qty} / {m.po_qty}",
                           "price (inv / PO)": f"{m.invoice_price} / {m.po_price}",
                           "qty": "✅" if m.qty_ok else ("❌" if m.qty_ok is False else "—"),
                           "price": "✅" if m.price_ok else ("❌" if m.price_ok is False else "—"),
                           "match confidence": f"{m.mapping_score:.0%}"} for m in res.line_matches],
                         hide_index=True, width="stretch")

# ------------------------------------------------------------------ audit detail
with st.expander("For auditors: every check that ran (pass and fail)"):
    st.code(explain(res), language="text")
with st.expander("For auditors: event log"):
    for ev in store.events(sel):
        st.markdown(f"`#{ev['seq']}` **{ev['event_type']}** by `{ev['actor']}` · {when(ev['ts'])} · "
                    f"hash `{ev['hash'][:12]}…`")
        st.json(ev["payload"], expanded=False)
