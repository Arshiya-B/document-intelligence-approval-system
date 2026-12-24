"""Master data access (vendor master, open POs, payment ledger). JSON files stand in for the ERP."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from docintel.config import MASTER_DIR
from docintel.models import LedgerEntry, PurchaseOrder, Vendor


def norm_key(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", s.upper())


@dataclass
class MasterData:
    vendors: list[Vendor]
    pos: dict[str, PurchaseOrder]
    ledger: list[LedgerEntry] = field(default_factory=list)

    @classmethod
    def load(cls, directory: Path | str = MASTER_DIR) -> "MasterData":
        d = Path(directory)
        vendors = [Vendor(**v) for v in json.loads((d / "vendors.json").read_text())]
        pos = {norm_key(p["po_number"]): PurchaseOrder(**p) for p in json.loads((d / "purchase_orders.json").read_text())}
        ledger_path = d / "invoice_ledger.json"
        ledger = [LedgerEntry(**e) for e in json.loads(ledger_path.read_text())] if ledger_path.exists() else []
        return cls(vendors=vendors, pos=pos, ledger=ledger)

    def vendor(self, vendor_id: str | None) -> Vendor | None:
        return next((v for v in self.vendors if v.vendor_id == vendor_id), None)

    def po(self, po_number: str | None) -> PurchaseOrder | None:
        return self.pos.get(norm_key(po_number)) if po_number else None
