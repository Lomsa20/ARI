"""Live tests: real stores over the network. Skipped by default; run with `pytest -m live`.

They check that the generic pipeline still works on the real sites (stores change their
pages). No LLM is used, so they cost nothing but a few polite requests.
"""

import pytest

from higgs_agent.catalog import db
from higgs_agent.config import select_stores
from higgs_agent.scrapers.pipeline import run_store


@pytest.mark.live
def test_pcshop_end_to_end():
    """pcshop.ge (the M1 store): a 3-page sample must come back as 'works' with products."""
    conn = db.connect(":memory:")
    status = run_store(select_stores(["pcshop.ge"])[0], conn, limit=3, use_cache=False)
    assert status.status == "works", status.notes
    assert status.product_count >= 2
