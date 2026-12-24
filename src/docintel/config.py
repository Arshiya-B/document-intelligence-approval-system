"""Paths and policy loading. Policy is data, not code: every threshold lives in config/policy.yaml."""
from __future__ import annotations

import hashlib
import os
from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = ROOT / "config"
DATA_DIR = ROOT / "data"
MASTER_DIR = DATA_DIR / "master"
INVOICE_DIR = DATA_DIR / "invoices"
GROUND_TRUTH_DIR = INVOICE_DIR / "ground_truth"

try:  # optional .env support
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
except Exception:  # pragma: no cover
    pass


def db_path() -> Path:
    p = Path(os.environ.get("DOCINTEL_DB", DATA_DIR / "docintel.db"))
    return p if p.is_absolute() else ROOT / p


class Policy(dict):
    """Policy dict plus a content hash, so each decision records exactly which policy produced it."""

    version_hash: str = ""

    def finding_cfg(self, code: str) -> dict:
        return self["findings"].get(code, {"category": "other", "action": "review"})

    def role_rank(self, role: str) -> int:
        return self["approval"]["role_rank"].get(role, 0)


@lru_cache(maxsize=4)
def load_policy(path: str | None = None) -> Policy:
    p = Path(path) if path else CONFIG_DIR / "policy.yaml"
    raw = p.read_bytes()
    pol = Policy(yaml.safe_load(raw))
    pol.version_hash = hashlib.sha256(raw).hexdigest()[:16]
    return pol
