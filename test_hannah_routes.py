import csv
import io
import random
import time
from datetime import date, datetime, timedelta

import httpx
import pytest

import hannah_routes
import tools_api


def up(client, name, content, mime="text/csv"):
    data = content.encode("utf-8") if isinstance(content, str) else content
    r = client.post("/upload", files={"file": (name, data, mime)})
    assert r.status_code == 200, r.text
    return r.json()


def analyze(client, ds, **body):
    return client.post(f"/datasets/{ds}/analyze", json=body)


# ---------- upload and ingest ----------
def test_upload_returns_file_name_and_schema(client):
    j = up(client, "my data.csv", "a,b\n1,x\n2,y\n")
    assert j["file_name"] == "my data.csv" and j["schema"]["row_count"] == 2


def test_text_numbers_with_currency_and_commas_become_numbers(client):
    csvtext = 'item,price,qty,note\nA,"₦1,250,000",3," hello "\nB,"₦980,500.50",4,world\nC,,5,\n'
    ds = up(client, "p.csv", csvtext)["dataset_id"]
    cols = {c["name"]: c for c in client.get(f"/datasets/{ds}/profile").json()["columns"]}
    assert cols["price"]["kind"] == "number" and cols["price"]["null_count"] == 1
    assert cols["note"]["kind"] == "text" and cols["note"]["null_count"] == 1  # blank and whitespace-only trimmed to NULL
    j = analyze(client, ds, action="highest", column="price").json()
    assert j["headline"]["value"] == 1250000.0
    top = client.post("/tools/filter_and_rank", json={"dataset_id": ds, "sort_by": "item", "sort_order": "asc", "limit": 1, "filters": []}).json()
    assert top["rows"][0]["item"] == "A" and top["rows"][0]["note"] == "hello"  # surrounding spaces trimmed


def test_na_tokens_are_blank_not_text(client):
    ds = up(client, "q.csv", "qty\n1\nN/A\n3\nNA\n")["dataset_id"]
    col = client.get(f"/datasets/{ds}/profile").json()["columns"][0]
    assert col["kind"] == "number" and col["null_count"] == 2


def test_semicolon_and_tab_files_are_detected(client):
    a = up(client, "s.csv", "name;score\nann;5\nbob;7\n")["schema"]
    b = up(client, "t.csv", "name\tscore\nann\t5\nbob\t7\n")["schema"]
    for s in (a, b):
        assert [c["name"] for c in s["columns"]] == ["name", "score"] and s["row_count"] == 2


def test_xlsx_upload(client):
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["Region", "Sales", "Day"])
    ws.append(["Lagos", 1500.5, datetime(2026, 1, 5)])
    ws.append(["Abuja", 900, datetime(2026, 2, 9)])
    ws.append([None, None, None])  # fully blank rows are skipped
    buf = io.BytesIO()
    wb.save(buf)
    j = up(client, "book.xlsx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    assert j["schema"]["row_count"] == 2
    kinds = {c["name"]: c["kind"] for c in client.get(f"/datasets/{j['dataset_id']}/profile").json()["columns"]}
    assert kinds == {"Region": "text", "Sales": "number", "Day": "date"}


def test_bad_uploads_are_clean_errors(client):
    r = client.post("/upload", files={"file": ("x.xlsx", b"not really excel", "application/octet-stream")})
    assert r.status_code == 400 and r.json()["error"]["code"] == "UNREADABLE_FILE"
    r = client.post("/upload", files={"file": ("h.csv", b"a,b,c\n", "text/csv")})
    assert r.status_code == 400 and r.json()["error"]["code"] == "EMPTY_DATASET"
    assert list(tools_api.DATA_DIR.glob("*")) == []  # nothing left behind


# ---------- sample dataset and profile ----------
def test_sample_dataset_is_built_in(client):
    j = client.get("/datasets/ds_sample/profile").json()
    assert j["ok"] and j["row_count"] == 8 and j["file_name"] == "Sample sales dataset"
    assert {c["name"]: c["kind"] for c in j["columns"]} == {"Product": "text", "Region": "text", "Sales": "number", "Profit": "number", "Orders": "number"}
    top = analyze(client, "ds_sample", action="highest", column="Sales").json()
    assert top["headline"]["value"] == 1250000 and top["headline"]["display"] == "₦1,250,000"


def test_profile(client, orders):
    j = client.get(f"/datasets/{orders}/profile").json()
    assert j["row_count"] == 12 and j["file_name"] == "sample_orders.csv"
    kinds = {c["name"]: c["kind"] for c in j["columns"]}
    assert kinds["revenue"] == "number" and kinds["category"] == "text" and kinds["order_date"] == "date"
    cat = next(c for c in j["columns"] if c["name"] == "category")
    assert cat["distinct_count"] == 4 and cat["null_pct"] == 0


# ---------- the quick buttons ----------
def test_highest_and_lowest(client, orders):
    hi = analyze(client, orders, action="highest", column="revenue").json()
    assert hi["ok"] and hi["headline"]["value"] == 61000.0 and hi["table"]["rows"][0]["order_id"] == 11
    assert hi["title"] == "Highest revenue" and len(hi["table"]["rows"]) == 5 and hi["summary"].startswith("The highest revenue is ₦61,000")
    lo = analyze(client, orders, action="lowest", column="revenue").json()
    assert lo["headline"]["value"] == 1500.0 and lo["table"]["rows"][0]["order_id"] == 9


def test_ties_are_mentioned(client):
    ds = up(client, "t.csv", "n,v\na,5\nb,5\nc,2\n")["dataset_id"]
    j = analyze(client, ds, action="highest", column="v").json()
    assert any("2 rows share this value" in n for n in j["notes"])


def test_average_has_total_median_count(client, orders):
    j = analyze(client, orders, action="average", column="revenue").json()
    assert j["headline"]["value"] == pytest.approx(245952.25 / 12, rel=1e-6)
    extras = {e["label"]: e["value"] for e in j["extras"]}
    assert extras["Total"] == 245952.25 and extras["Median"] == 10750.375 and extras["Records"] == 12


def test_units_are_not_formatted_as_money(client, orders):
    j = analyze(client, orders, action="average", column="units").json()
    assert j["headline"]["format"] == "number" and "₦" not in j["headline"]["display"]


def test_compare_groups(client, orders):
    j = analyze(client, orders, action="compare_groups", column="revenue", by="category").json()
    assert j["chart"]["type"] == "bar" and j["chart"]["x"] == ["Electronics", "Furniture", "Clothing", "Groceries"]
    assert j["chart"]["series"][0]["values"][0] == 196000.75
    assert j["table"]["rows"][0]["Share of total (%)"] == 79.7
    assert "Electronics has the highest revenue" in j["summary"]


def test_top_categories(client, orders):
    j = analyze(client, orders, action="top_categories", column="category").json()
    assert j["chart"]["x"] == ["Electronics", "Clothing", "Furniture", "Groceries"] and j["chart"]["series"][0]["values"] == [4, 3, 3, 2]


def test_trend_monthly(client, orders):
    j = analyze(client, orders, action="trend", column="revenue", by="order_date").json()
    assert j["chart"]["type"] == "line" and j["chart"]["x"] == ["Jan 2026", "Feb 2026", "Mar 2026"]
    assert j["chart"]["series"][0]["values"] == [98200.5, 65601.5, 82150.25]
    assert [r["Change vs previous (%)"] for r in j["table"]["rows"]] == [None, -33.2, 25.2]
    assert "highest in Jan 2026" in j["summary"] and "up 25.2%" in j["summary"]
    w = analyze(client, orders, action="trend", column="revenue", by="order_date", grain="week").json()
    assert w["title"] == "revenue by week" and len(w["chart"]["x"]) >= 10


def test_trend_fills_gaps_with_zero(client):
    ds = up(client, "g.csv", "d,v\n2026-01-05,100\n2026-03-05,200\n")["dataset_id"]
    j = analyze(client, ds, action="trend", column="v", by="d").json()
    assert j["chart"]["x"] == ["Jan 2026", "Feb 2026", "Mar 2026"] and j["chart"]["series"][0]["values"] == [100, 0, 200]


def test_trend_with_one_date_is_an_honest_error(client):
    ds = up(client, "o.csv", "d,v\n2026-01-05,100\n2026-01-05,200\n")["dataset_id"]
    j = analyze(client, ds, action="trend", column="v", by="d").json()
    assert j["ok"] is False and j["error"]["code"] == "TOO_FEW_PERIODS"


def test_trend_coarsens_when_too_many_points(client):
    start = date(2016, 1, 1)
    body = "d,v\n" + "".join(f"{start + timedelta(days=i)},1\n" for i in range(3700))
    ds = up(client, "long.csv", body)["dataset_id"]
    j = analyze(client, ds, action="trend", column="v", by="d", grain="day").json()
    assert j["ok"] and j["title"].endswith("by quarter") and any("too many days" in n for n in j["notes"])
    assert len(j["chart"]["x"]) <= 120


def test_health_check_clean_and_messy(client, orders):
    clean = analyze(client, orders, action="health_check").json()
    assert clean["headline"]["display"] == "Looks clean" and clean["summary"].startswith("Looks clean")
    messy = up(client, "m.csv", "a,b,c\n1,,x\n1,,x\n-5,,x\n")["dataset_id"]
    j = analyze(client, messy, action="health_check").json()
    extras = {e["label"]: e["value"] for e in j["extras"]}
    assert extras["Duplicate rows"] == 1 and extras["Blank cells"] == 3
    notes = {r["Column"]: r["Notes"] for r in j["table"]["rows"]}
    assert "negative" in notes["a"] and notes["b"] == "Completely empty" and "same" in notes["c"]
    assert "duplicate" in j["summary"]


def test_button_errors_are_helpful(client, orders):
    j = analyze(client, orders, action="highest", column="category").json()
    assert j["error"]["code"] == "NOT_NUMERIC" and "revenue" in j["error"]["numeric_columns"]
    j = analyze(client, orders, action="average", column="Revenue").json()
    assert j["error"]["code"] == "UNKNOWN_COLUMN" and j["error"]["did_you_mean"] == "revenue"
    j = analyze(client, orders, action="trend", column="revenue", by="region").json()
    assert j["error"]["code"] == "NOT_A_DATE" and j["error"]["date_columns"] == ["order_date"]
    j = analyze(client, orders, action="compare_groups", column="revenue").json()
    assert j["error"]["code"] == "MISSING_ARGUMENT"
    j = analyze(client, orders, action="highest").json()
    assert j["error"]["code"] == "MISSING_ARGUMENT"
    r = analyze(client, orders, action="explode", column="revenue")
    assert r.status_code == 422 and r.json()["error"]["code"] == "INVALID_ARGUMENTS"
    r = analyze(client, "ds_missing", action="health_check")
    assert r.status_code == 404 and r.json()["error"]["code"] == "DATASET_NOT_FOUND"


def test_front_end_routes_do_not_need_the_tool_key(client, orders, monkeypatch):
    monkeypatch.setattr(tools_api, "API_KEY", "secret")
    assert analyze(client, orders, action="health_check").status_code == 200
    assert client.get(f"/datasets/{orders}/profile").status_code == 200
    assert client.post("/tools/inspect_dataset", json={"dataset_id": orders}).status_code == 401


def test_sql_injection_in_column_names_is_inert(client, orders):
    j = analyze(client, orders, action="average", column='revenue"; DROP VIEW t; --').json()
    assert j["error"]["code"] == "UNKNOWN_COLUMN"
    assert analyze(client, orders, action="health_check").status_code == 200


# ---------- ask (n8n is stubbed) ----------
N8N_ANSWER = {"ok": True, "dataset_id": "x", "status": "answered", "answer": "Electronics led.", "assumptions": [], "missing": [],
              "evidence": [], "tool_calls": [], "meta": {}}


def stub_n8n(monkeypatch, result=None, exc=None):
    calls = []

    async def fake(payload):
        calls.append(payload)
        if exc:
            raise exc
        return result

    monkeypatch.setattr(hannah_routes, "call_n8n", fake)
    return calls


def test_ask_forwards_question_with_schema_and_returns_answer(client, orders, monkeypatch):
    calls = stub_n8n(monkeypatch, (200, N8N_ANSWER))
    r = client.post("/ask", json={"dataset_id": orders, "question": "  Which category earns most?  "})
    assert r.status_code == 200 and r.json()["answer"] == "Electronics led."
    sent = calls[0]
    assert sent["dataset_id"] == orders and sent["question"] == "Which category earns most?"
    assert sent["schema"]["row_count"] == 12 and len(sent["schema"]["samples"]) == 5
    assert {c["name"] for c in sent["schema"]["columns"]} >= {"category", "revenue", "order_date"}


@pytest.mark.parametrize(
    "result,exc,status,code",
    [
        (None, httpx.ConnectError("refused"), 503, "AI_UNAVAILABLE"),
        (None, httpx.ReadTimeout("slow"), 504, "AI_TIMEOUT"),
        (None, httpx.RemoteProtocolError("Server disconnected without sending a response."), 502, "AI_FAILED"),
        ((404, {"code": 404, "message": "webhook not registered"}), None, 503, "AI_UNAVAILABLE"),
        ((500, {"ok": False, "error": {"code": "AGENT_ERROR", "detail": "model quota exceeded"}}), None, 502, "AI_FAILED"),
        ((200, "not json"), None, 502, "AI_FAILED"),
    ],
)
def test_ask_failures_are_friendly(client, orders, monkeypatch, result, exc, status, code):
    stub_n8n(monkeypatch, result, exc)
    r = client.post("/ask", json={"dataset_id": orders, "question": "Total revenue?"})
    assert r.status_code == status and r.json()["ok"] is False and r.json()["error"]["code"] == code
    assert "buttons" in r.json()["error"]["message"] or "workflow" in r.json()["error"]["message"] or "try again" in r.json()["error"]["message"].lower()
    if code == "AI_FAILED" and result and isinstance(result[1], dict):
        assert r.json()["error"]["detail"] == "model quota exceeded"
    if exc is not None and code == "AI_FAILED":
        assert r.json()["error"]["detail"] == "RemoteProtocolError"


def test_ask_validates_before_calling_n8n(client, orders, monkeypatch):
    calls = stub_n8n(monkeypatch, (200, N8N_ANSWER))
    assert client.post("/ask", json={"dataset_id": orders, "question": "hi"}).status_code == 422
    assert client.post("/ask", json={"dataset_id": "ds_nope", "question": "Total revenue?"}).status_code == 404
    assert calls == []


# ---------- delete and cors ----------
def test_delete_dataset(client):
    ds = up(client, "d.csv", "a\n1\n")["dataset_id"]
    assert client.delete(f"/datasets/{ds}").json() == {"ok": True, "deleted": True}
    assert client.get(f"/datasets/{ds}/profile").status_code == 404
    assert client.delete(f"/datasets/{ds}").status_code == 404
    assert not list(tools_api.DATA_DIR.glob(f"{ds}*"))  # data and metadata files are both gone
    assert client.delete("/datasets/ds_sample").json()["deleted"] is False


def test_cors_allows_the_vite_dev_server_only(client):
    ok = client.options("/ask", headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type"})
    assert ok.status_code == 200 and ok.headers["access-control-allow-origin"] == "http://localhost:5173"
    bad = client.options("/ask", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
    assert "access-control-allow-origin" not in bad.headers
    assert client.get("/datasets/ds_sample/profile", headers={"Origin": "http://localhost:5173"}).headers["access-control-allow-origin"] == "http://localhost:5173"


# ---------- scale ----------
def test_60k_rows_every_button_is_fast(client, tmp_path):
    random.seed(7)
    p = tmp_path / "big.csv"
    cats = [f"cat{i}" for i in range(25)]
    with p.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["category", "revenue", "units", "order_date"])
        for i in range(60000):
            w.writerow([random.choice(cats), round(random.uniform(1, 5000), 2), random.randint(1, 9), date(2023, 1, 1) + timedelta(days=i % 900)])
    ds = up(client, "big.csv", p.read_bytes())["dataset_id"]
    t = time.time()
    results = [
        analyze(client, ds, action="highest", column="revenue"), analyze(client, ds, action="lowest", column="revenue"),
        analyze(client, ds, action="average", column="revenue"),
        analyze(client, ds, action="compare_groups", column="revenue", by="category"),
        analyze(client, ds, action="top_categories", column="category"),
        analyze(client, ds, action="trend", column="revenue", by="order_date"),
        analyze(client, ds, action="health_check"), client.get(f"/datasets/{ds}/profile"),
    ]
    elapsed = time.time() - t
    assert all(r.status_code == 200 for r in results), [r.text[:200] for r in results if r.status_code != 200]
    print(f"8 calls on 60k rows: {elapsed:.2f}s")
    assert elapsed < 4
    assert results[3].json()["table"]["rows"][0]["Share of total (%)"] < 10 and len(results[5].json()["chart"]["x"]) <= 120


def test_display_rounding_is_half_up_not_bankers():
    assert hannah_routes.fmt_value(98200.5, "currency") == "₦98,201"
    assert hannah_routes.fmt_value(65601.5, "currency") == "₦65,602"
    assert hannah_routes.fmt_value(2.5, "currency") == "₦2.50"
    assert hannah_routes.fmt_value(1234567, "number") == "1,234,567"
    assert hannah_routes.fmt_value(0.125, "number") == "0.13"
    assert hannah_routes.fmt_value(-98200.5, "currency") == "-₦98,201"
    assert hannah_routes.fmt_value(None) == "—"
    assert hannah_routes.fmt_value(-0.001, "currency") == "₦0.00"
