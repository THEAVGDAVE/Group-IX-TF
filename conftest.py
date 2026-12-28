from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import main  # noqa: F401  (mounts the front-end routes on the app)
import tools_api

SAMPLE = Path(__file__).parent / "sample_orders.csv"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(tools_api, "DATA_DIR", tmp_path)
    monkeypatch.setattr(tools_api, "API_KEY", None)
    tools_api._budget.clear()
    return TestClient(tools_api.app)


@pytest.fixture()
def orders(client):
    """dataset_id of sample_orders.csv (12 rows, Jan-Mar 2026)."""
    with open(SAMPLE, "rb") as f:
        r = client.post("/upload", files={"file": ("sample_orders.csv", f, "text/csv")})
    assert r.status_code == 200, r.text
    return r.json()["dataset_id"]
