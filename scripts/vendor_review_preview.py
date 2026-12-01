"""Local preview of the Vendor review tab against MOCKED data (no Xano, no secrets, writes are dry-run).
    streamlit run scripts/vendor_review_preview.py
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.setdefault("STATE_DIR", str(ROOT / ".preview_state"))
os.environ["VENDOR_REVIEW_DRY_RUN"] = "1"
Path(os.environ["STATE_DIR"]).mkdir(exist_ok=True)

import streamlit as st  # noqa: E402

import vendor_review_core as core  # noqa: E402
from vendor_review_fixtures import BIZ, INTEL, raw_queue  # noqa: E402

done = dict(INTEL, id=54, status="approved", reviewed_by="slack:Des (U1)", reviewed_at=1796200000000, vendor_id="V1")
core.fetch_queue = lambda status=None, get=None, timeout=30: core.parse_queue(raw_queue(BIZ, INTEL, done))

st.set_page_config(page_title="Vendor review preview", layout="wide")
from vendor_review_tab import render_vendor_review_tab  # noqa: E402

render_vendor_review_tab("des@example.invalid")
