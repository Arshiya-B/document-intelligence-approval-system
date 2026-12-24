import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


@pytest.fixture(scope="session")
def dataset(tmp_path_factory) -> Path:
    """Generate a fresh synthetic dataset once per test session (isolated from data/)."""
    out = tmp_path_factory.mktemp("data")
    subprocess.run([sys.executable, str(ROOT / "synth" / "generate.py"), "--out", str(out)], check=True,
                   capture_output=True)
    return out


@pytest.fixture(scope="session")
def processed(dataset):
    from docintel.audit.store import AuditStore
    from docintel.extract.mock_extractor import MockExtractor
    from docintel.master import MasterData
    from docintel.match.line_mapper import FuzzyLineMapper
    from docintel.pipeline import Pipeline

    store = AuditStore(dataset / "test.db")
    pipe = Pipeline(MockExtractor(), FuzzyLineMapper(), store, MasterData.load(dataset / "master"))
    out = []
    for gt_file in sorted((dataset / "invoices" / "ground_truth").glob("*.json")):
        gt = json.loads(gt_file.read_text())
        out.append((gt, pipe.process(dataset / "invoices" / gt["file"])))
    return pipe, out
