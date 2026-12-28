import csv
import random
import time
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import tools_api

SAMPLE = Path(__file__).parent / "sample_orders.csv"  # the shared `client` fixture lives in conftest.py


def upload(client, path=SAMPLE):
    with open(path, "rb") as f:
        r = client.post("/upload", files={"file": (Path(path).name, f, "text/csv")})
    assert r.status_code == 200, r.text
    return r.json()


def test_upload_returns_schema(client):
    j = upload(client)
    assert j["ok"] and j["dataset_id"].startswith("ds_")
    s = j["schema"]
    assert s["row_count"] == 12
    dt = {c["name"]: c["dtype"] for c in s["columns"]}
    assert dt["category"] == "string" and dt["revenue"] == "number" and dt["order_date"] == "date" and dt["units"] == "integer"
    assert len(s["samples"]) == 5


def test_example_question_two_step_flow(client):
    ds = upload(client)["dataset_id"]
    r = client.post("/tools/aggregate_metric", json={
        "dataset_id": ds, "metric_column": "revenue", "aggregation": "sum",
        "group_by": ["category"], "filters": [], "sort_order": "desc", "limit": 3})
    j = r.json()
    assert j["ok"] and j["rows"][0] == {"category": "Electronics", "sum_revenue": 196000.75}
    assert j["truncated"] is True and len(j["rows"]) == 3

    r = client.post("/tools/filter_and_rank", json={
        "dataset_id": ds, "filters": [{"column": "category", "op": "eq", "value": "Electronics"}],
        "sort_by": "revenue", "sort_order": "desc", "limit": 5, "select_columns": []})
    j = r.json()
    assert j["ok"] and j["total_matches"] == 4 and j["rows"][0]["revenue"] == 61000.0
    assert [x["revenue"] for x in j["rows"]] == sorted([x["revenue"] for x in j["rows"]], reverse=True)


def test_filters_dates_in_between_contains(client):
    ds = upload(client)["dataset_id"]
    def count(filters):
        r = client.post("/tools/aggregate_metric", json={"dataset_id": ds, "metric_column": "*", "aggregation": "count", "filters": filters}).json()
        assert r["ok"], r
        return r["rows"][0]["row_count"]
    assert count([{"column": "order_date", "op": "between", "value": ["2026-02-01", "2026-02-28"]}]) == 3
    assert count([{"column": "region", "op": "in", "value": ["Lagos", "Kano"]}]) == 8
    assert count([{"column": "category", "op": "contains", "value": "elec"}]) == 4
    assert count([{"column": "revenue", "op": "gt", "value": 40000}, {"column": "region", "op": "neq", "value": "Kano"}]) == 2


def test_json_string_args_from_n8n_are_coerced(client):
    ds = upload(client)["dataset_id"]
    r = client.post("/tools/aggregate_metric", json={
        "dataset_id": ds, "metric_column": "units", "aggregation": "sum",
        "group_by": '["region"]', "filters": "[]", "limit": 10.0}).json()
    assert r["ok"] and {x["region"] for x in r["rows"]} == {"Lagos", "Abuja", "Kano"}


def test_unknown_column_gives_hints(client):
    ds = upload(client)["dataset_id"]
    r = client.post("/tools/aggregate_metric", json={"dataset_id": ds, "metric_column": "Profit", "aggregation": "sum"})
    j = r.json()
    assert r.status_code == 400 and j["ok"] is False and j["error"]["code"] == "UNKNOWN_COLUMN"
    assert "revenue" in j["error"]["valid_columns"]
    r = client.post("/tools/aggregate_metric", json={"dataset_id": ds, "metric_column": "Revenue", "aggregation": "sum"}).json()
    assert r["error"]["did_you_mean"] == "revenue"


def test_non_numeric_sum_rejected(client):
    ds = upload(client)["dataset_id"]
    j = client.post("/tools/aggregate_metric", json={"dataset_id": ds, "metric_column": "category", "aggregation": "sum"}).json()
    assert j["error"]["code"] == "NOT_NUMERIC" and "revenue" in j["error"]["numeric_columns"]


def test_bad_filter_value_is_clean_error(client):
    ds = upload(client)["dataset_id"]
    j = client.post("/tools/filter_and_rank", json={"dataset_id": ds, "sort_by": "revenue",
        "filters": [{"column": "revenue", "op": "gt", "value": "abc"}]}).json()
    assert j["ok"] is False and j["error"]["code"] == "QUERY_FAILED"


def test_sql_injection_attempts_are_inert(client):
    ds = upload(client)["dataset_id"]
    j = client.post("/tools/filter_and_rank", json={"dataset_id": ds, "sort_by": "revenue; DROP VIEW t",
        "filters": []}).json()
    assert j["error"]["code"] == "UNKNOWN_COLUMN"
    j = client.post("/tools/filter_and_rank", json={"dataset_id": ds, "sort_by": "revenue",
        "filters": [{"column": "category", "op": "eq", "value": "x' OR '1'='1"}]}).json()
    assert j["ok"] and j["total_matches"] == 0
    r = client.post("/tools/inspect_dataset", json={"dataset_id": "../etc/passwd"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "INVALID_ARGUMENTS"


def test_limits_are_clamped(client):
    ds = upload(client)["dataset_id"]
    j = client.post("/tools/filter_and_rank", json={"dataset_id": ds, "sort_by": "revenue", "limit": 9999}).json()
    assert j["limit_applied"] == 20 and j["row_count"] == 12


def test_inspect_dataset(client):
    ds = upload(client)["dataset_id"]
    j = client.post("/tools/inspect_dataset", json={"dataset_id": ds, "columns": []}).json()
    assert j["ok"] and j["row_count"] == 12
    cat = next(c for c in j["columns"] if c["name"] == "category")
    assert cat["distinct_count"] == 4 and "Electronics" in cat["top_values"]
    rev = next(c for c in j["columns"] if c["name"] == "revenue")
    assert rev["min"] == 1500.0 and rev["max"] == 61000.0
    one = client.post("/tools/inspect_dataset", json={"dataset_id": ds, "columns": ["region"]}).json()
    assert [c["name"] for c in one["columns"]] == ["region"]


def test_missing_dataset(client):
    r = client.post("/tools/inspect_dataset", json={"dataset_id": "ds_nope"})
    assert r.status_code == 404 and r.json()["error"]["code"] == "DATASET_NOT_FOUND"


def test_tool_budget_hard_cap(client):
    ds = upload(client)["dataset_id"]
    h = {"X-Request-Id": "exec-1"}
    for _ in range(4):
        assert client.post("/tools/inspect_dataset", json={"dataset_id": ds}, headers=h).status_code == 200
    r = client.post("/tools/inspect_dataset", json={"dataset_id": ds}, headers=h)
    assert r.status_code == 429 and r.json()["error"]["code"] == "TOOL_BUDGET_EXCEEDED"
    assert client.post("/tools/inspect_dataset", json={"dataset_id": ds}, headers={"X-Request-Id": "exec-2"}).status_code == 200


def test_api_key(client, monkeypatch):
    monkeypatch.setattr(tools_api, "API_KEY", "secret")
    assert client.post("/tools/inspect_dataset", json={"dataset_id": "x"}).status_code == 401
    assert client.get("/health").status_code == 200


def test_bad_uploads(client):
    r = client.post("/upload", files={"file": ("x.txt", b"a,b\n1,2\n", "text/plain")})
    assert r.json()["error"]["code"] == "UNSUPPORTED_FILE"
    r = client.post("/upload", files={"file": ("x.csv", b"", "text/csv")})
    assert r.status_code == 400 and r.json()["ok"] is False
    assert list(tools_api.DATA_DIR.glob("*")) == []  # no leftovers


def test_60k_rows_fast(client, tmp_path):
    random.seed(1)
    p = tmp_path / "big.csv"
    cats = [f"cat{i}" for i in range(20)]
    with p.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["category", "revenue", "order_date"])
        for i in range(60000):
            w.writerow([random.choice(cats), round(random.uniform(1, 5000), 2), date(2026, 1, 1) + timedelta(days=i % 300)])
    ds = upload(client, p)["dataset_id"]
    t = time.time()
    j = client.post("/tools/aggregate_metric", json={"dataset_id": ds, "metric_column": "revenue", "aggregation": "avg", "group_by": ["category"], "limit": 50}).json()
    k = client.post("/tools/filter_and_rank", json={"dataset_id": ds, "sort_by": "revenue", "limit": 5}).json()
    dt = time.time() - t
    assert j["ok"] and len(j["rows"]) == 20 and k["total_matches"] == 60000
    print(f"60k-row aggregate+rank: {dt:.3f}s")
    assert dt < 2
