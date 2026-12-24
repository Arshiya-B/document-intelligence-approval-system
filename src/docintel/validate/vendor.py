"""R-VEN: who is this vendor, and is the remit-to bank account the one we have on file?"""
from __future__ import annotations

import re

from rapidfuzz import fuzz

from docintel.config import Policy
from docintel.master import MasterData, norm_key
from docintel.models import CheckResult, NormalizedInvoice, VendorMatch

_SUFFIXES = r"\b(inc|incorporated|llc|ltd|limited|corp|corporation|co|company|group|gmbh|plc)\b"


def _norm_name(s: str) -> str:
    s = re.sub(r"[^\w\s]", " ", s.lower())
    s = re.sub(_SUFFIXES, " ", s)
    return re.sub(r"\s+", " ", s).strip()


def match_vendor(norm: NormalizedInvoice, master: MasterData, policy: Policy) -> tuple[VendorMatch, list[CheckResult]]:
    cfg = policy["vendor"]
    checks: list[CheckResult] = []
    by_tax = next((v for v in master.vendors if norm.vendor_tax_id and norm_key(v.tax_id) == norm_key(norm.vendor_tax_id)), None)

    best, best_score = None, 0.0
    if norm.vendor_name:
        q = _norm_name(norm.vendor_name)
        for v in master.vendors:
            for cand in [v.name, *v.aliases]:
                sc = fuzz.token_sort_ratio(q, _norm_name(cand))
                if sc > best_score:
                    best, best_score = v, sc

    ev = {"printed_name": norm.vendor_name, "printed_tax_id": norm.vendor_tax_id,
          "best_name_match": best.name if best else None, "name_score": round(best_score, 1),
          "tax_id_match": by_tax.vendor_id if by_tax else None,
          "accept": cfg["name_match_accept"], "uncertain": cfg["name_match_uncertain"]}

    if by_tax and (best is None or best.vendor_id == by_tax.vendor_id or best_score < cfg["name_match_uncertain"]):
        if best is not None and best.vendor_id != by_tax.vendor_id and norm.vendor_name:
            checks.append(CheckResult(rule_id="R-VEN-02", name="vendor identity", passed=False,
                                      code="VENDOR_MATCH_UNCERTAIN", field="vendor_name",
                                      message=f"tax id matches {by_tax.name} but printed name {norm.vendor_name!r} "
                                              f"does not resemble it", evidence=ev))
        else:
            checks.append(CheckResult(rule_id="R-VEN-01", name="vendor identity", passed=True, field="vendor_name",
                                      message=f"vendor {by_tax.vendor_id} {by_tax.name} identified by tax id"
                                              + (f" and name ({best_score:.0f})" if best_score else ""), evidence=ev))
        vm = VendorMatch(vendor_id=by_tax.vendor_id, vendor_name=by_tax.name, score=max(best_score, 95.0), method="tax_id")
    elif best and best_score >= cfg["name_match_accept"]:
        vm = VendorMatch(vendor_id=best.vendor_id, vendor_name=best.name, score=best_score, method="name")
        if norm.vendor_tax_id and norm_key(norm.vendor_tax_id) != norm_key(best.tax_id):
            checks.append(CheckResult(rule_id="R-VEN-04", name="vendor tax id", passed=False, code="TAX_ID_MISMATCH",
                                      field="vendor_tax_id",
                                      message=f"name matches {best.name} but tax id {norm.vendor_tax_id} != master "
                                              f"{best.tax_id}", evidence=ev))
        else:
            checks.append(CheckResult(rule_id="R-VEN-01", name="vendor identity", passed=True, field="vendor_name",
                                      message=f"vendor {best.vendor_id} {best.name} matched by name ({best_score:.0f})",
                                      evidence=ev))
    elif best and best_score >= cfg["name_match_uncertain"]:
        vm = VendorMatch(vendor_id=None, vendor_name=best.name, score=best_score, method="name_uncertain")
        checks.append(CheckResult(rule_id="R-VEN-02", name="vendor identity", passed=False,
                                  code="VENDOR_MATCH_UNCERTAIN", field="vendor_name",
                                  message=f"{norm.vendor_name!r} resembles {best.name} ({best_score:.0f}) but below "
                                          f"accept threshold {cfg['name_match_accept']}", evidence=ev))
    else:
        vm = VendorMatch(vendor_id=None, vendor_name=None, score=best_score, method="none")
        if not norm.vendor_name and not norm.vendor_tax_id:
            msg = "Vendor could not be identified: neither a vendor name nor a tax ID was read from the invoice"
        else:
            who = norm.vendor_name or "(name unreadable)"
            tid = f"tax ID {norm.vendor_tax_id}" if norm.vendor_tax_id else "no tax ID printed"
            near = (f"; closest master record is {best.name} at {best_score:.0f}/100, below the "
                    f"{cfg['name_match_uncertain']} needed to even suggest it") if best else ""
            msg = (f"Vendor {who} ({tid}) is not in the vendor master{near}. An unknown payee must be onboarded "
                   f"and verified (W-9/tax ID, bank details by call-back) before any payment")
        checks.append(CheckResult(rule_id="R-VEN-03", name="vendor in master", passed=False, code="VENDOR_UNKNOWN",
                                  field="vendor_name", message=msg, evidence=ev))

    vendor = master.vendor(vm.vendor_id)
    if vendor and norm.bank_account:
        same = norm_key(norm.bank_account) == norm_key(vendor.bank_account)
        checks.append(CheckResult(
            rule_id="R-VEN-05", name="remit-to bank account", passed=same,
            code=None if same else "BANK_ACCOUNT_CHANGED", field="bank_account",
            message=("bank account matches vendor master" if same else
                     f"bank account {norm.bank_account} differs from master {norm_key(vendor.bank_account)}; "
                     f"verify by call-back to a known contact before paying"),
            evidence={"invoice": norm.bank_account, "master": norm_key(vendor.bank_account)}))
    return vm, checks
