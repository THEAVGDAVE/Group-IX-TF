import csv
import statistics
import time
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

import pytest

SAMPLE = Path(__file__).parent / "sample_orders.csv"


def make_csv(tmp_path, header, rows, name="data.csv"):
    p = tmp_path / name
    with p.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    return p


def upload(client, path):
    with open(path, "rb") as f:
        r = client.post("/upload", files={"file": (Path(path).name, f, "text/csv")})
    assert r.status_code == 200, r.text
    return r.json()["dataset_id"]


def analyze(client, ds, **body):
    return client.post(f"/datasets/{ds}/analyze", json=body)


def rows(client, ds, **body):
    r = client.post(f"/datasets/{ds}/rows", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def orders_rows():
    with open(SAMPLE) as f:
        return list(csv.DictReader(f))


# ---------------------------------------------------------------- rows behind a number
def test_rows_filter_sort_scope_and_total(client, orders):
    j = rows(client, orders, filters=[{"column": "category", "op": "eq", "value": "Electronics"}], sort_by="revenue")
    want = sorted((float(r["revenue"]) for r in orders_rows() if r["category"] == "Electronics"), reverse=True)
    assert j["total_matches"] == 4 and [r["revenue"] for r in j["rows"]] == want
    assert j["scope"] == "category is Electronics" and j["sorted_by"] == "revenue (highest first)"
    assert j["columns"] == ["order_id", "category", "revenue", "units", "order_date", "region"]


def test_rows_pagination_is_stable_and_complete(client, orders):
    seen = []
    offset = 0
    while True:
        j = rows(client, orders, sort_by="units", sort_order="asc", limit=5, offset=offset)
        seen += [r["order_id"] for r in j["rows"]]
        if not j["has_more"]:
            break
        offset += 5
    assert sorted(seen) == list(range(1, 13)) and len(set(seen)) == 12  # every row exactly once


def test_rows_limit_is_capped(client, orders):
    assert rows(client, orders, limit=100000)["limit"] == 100


def test_rows_describes_blank_and_date_window_filters(client, orders):
    j = rows(client, orders, filters=[{"column": "order_date", "op": "gte", "value": "2026-02-01"},
                                      {"column": "order_date", "op": "lt", "value": "2026-03-01"}])
    assert j["scope"] == "order_date is from 2026-02-01 to 2026-02-28" and j["total_matches"] == 3
    j = rows(client, orders, filters=[{"column": "region", "op": "eq", "value": None}])
    assert j["scope"] == "region is blank" and j["total_matches"] == 0


def test_rows_errors_are_clean(client, orders):
    r = client.post(f"/datasets/{orders}/rows", json={"filters": [{"column": "nope", "op": "eq", "value": 1}]})
    assert r.status_code == 400 and r.json()["error"]["code"] == "UNKNOWN_COLUMN"
    r = client.post(f"/datasets/{orders}/rows", json={"filters": [{"column": "revenue", "op": "gt", "value": "abc"}]})
    assert r.status_code == 400 and r.json()["error"]["code"] == "QUERY_FAILED"
    r = client.post(f"/datasets/{orders}/rows", json={"sort_by": "revenue; DROP VIEW t"})
    assert r.json()["error"]["code"] == "UNKNOWN_COLUMN"
    r = client.post("/datasets/ds_missing/rows", json={})
    assert r.status_code == 404
    j = rows(client, orders, filters=[{"column": "category", "op": "eq", "value": "x' OR '1'='1"}])
    assert j["total_matches"] == 0


def test_duplicates_mode(client, tmp_path):
    body = [["Ada", 100, "2026-01-01"], ["Bola", 200, "2026-01-02"], ["Ada", 100, "2026-01-01"], ["Chi", 300, "2026-01-03"],
            ["Ada", 100, "2026-01-01"], ["Bola", 250, "2026-01-02"]]
    ds = upload(client, make_csv(tmp_path, ["customer", "amount", "day"], body))
    j = rows(client, ds, mode="duplicates")
    assert j["total_matches"] == 3 and {r["customer"] for r in j["rows"]} == {"Ada"}  # all three copies of Ada/100
    assert j["columns"][-1] == "Copies" and all(r["Copies"] == 3 for r in j["rows"])


def test_every_table_row_link_matches_what_the_table_says(client, orders):
    a = analyze(client, orders, action="compare_groups", column="revenue", by="category").json()
    for row, req in zip(a["table"]["rows"], a["table"]["row_requests"]):
        j = rows(client, orders, **req)
        assert j["total_matches"] == sum(1 for r in orders_rows() if r["category"] == row["category"])
        assert abs(sum(r["revenue"] for r in rows(client, orders, **{**req, "limit": 100})["rows"]) - row["Total revenue"]) < 1e-6

    t = analyze(client, orders, action="trend", column="revenue", by="order_date").json()
    per_month = defaultdict(int)
    for r in orders_rows():
        per_month[r["order_date"][:7]] += 1
    got = [rows(client, orders, **req)["total_matches"] for req in t["table"]["row_requests"]]
    assert got == [per_month["2026-01"], per_month["2026-02"], per_month["2026-03"]] == [4, 3, 5]


def test_extreme_and_average_links_and_health_links(client, tmp_path, orders):
    hi = analyze(client, orders, action="highest", column="revenue").json()
    top = rows(client, orders, **hi["drill"]["request"])["rows"][0]
    assert top["revenue"] == 61000.0
    lo = analyze(client, orders, action="lowest", column="revenue").json()
    assert rows(client, orders, **lo["drill"]["request"])["rows"][0]["revenue"] == 1500.0

    body = [["Ada", 100], ["Bola", None], ["Chi", None], ["Dayo", 50], ["Ada", 100]]
    ds = upload(client, make_csv(tmp_path, ["name", "amount"], body))
    h = analyze(client, ds, action="health_check").json()
    amount_row = next(i for i, r in enumerate(h["table"]["rows"]) if r["Column"] == "amount")
    assert rows(client, ds, **h["table"]["row_requests"][amount_row])["total_matches"] == 2
    name_row = next(i for i, r in enumerate(h["table"]["rows"]) if r["Column"] == "name")
    assert h["table"]["row_requests"][name_row] is None  # nothing blank, so no link
    assert rows(client, ds, **h["drill"]["request"])["total_matches"] == 2  # the two Ada/100 rows
    clean = analyze(client, orders, action="health_check").json()
    assert clean["drill"] is None


# ---------------------------------------------------------------- why did this change?
def month_sums(key, month):
    out = defaultdict(float)
    for r in orders_rows():
        if r["order_date"].startswith(month):
            out[r[key]] += float(r["revenue"])
    return out


def why(client, ds, **kw):
    return analyze(client, ds, action="why_changed", column="revenue", by="order_date", **kw)


def test_why_default_compares_last_two_complete_months_and_says_so(client, orders):
    j = why(client, orders).json()
    jan, feb = month_sums("category", "2026-01"), month_sums("category", "2026-02")
    ta, tb = sum(jan.values()), sum(feb.values())
    assert j["headline"]["value"] == pytest.approx(tb - ta) and j["headline"]["display"] == "-₦32,599 (-33.2%)"
    assert any("Mar 2026 was left out" in n for n in j["notes"])
    deltas = {r["category"]: r["Change"] for r in j["table"]["rows"]}
    for c in set(jan) | set(feb):
        assert deltas[c] == pytest.approx(feb.get(c, 0) - jan.get(c, 0))
    assert j["table"]["rows"][0]["category"] == "Electronics"  # |-30,999.75| is the biggest mover
    assert "Electronics" in j["summary"] and "95%" in j["summary"]


def test_why_waterfall_adds_up(client, orders):
    for kw in ({}, {"period_a": "2026-02-01", "period_b": "2026-03-01"}, {"dimension": "region"}):
        c = why(client, orders, **kw).json()["chart"]
        vals, kinds = c["series"][0]["values"], c["kinds"]
        assert c["type"] == "waterfall" and kinds[0] == "total" and kinds[-1] == "total" and set(kinds[1:-1]) == {"delta"}
        assert vals[0] + sum(vals[1:-1]) == pytest.approx(vals[-1])  # start + every step = end
        assert len(c["x"]) == len(vals) == len(c["series"][0]["display"]) == len(kinds)


def test_why_explicit_periods_dimension_and_partial_period_warning(client, orders):
    j = why(client, orders, period_a="2026-02-17", period_b="2026-03-05").json()  # any date inside the month works
    feb, mar = month_sums("category", "2026-02"), month_sums("category", "2026-03")
    assert j["headline"]["value"] == pytest.approx(sum(mar.values()) - sum(feb.values()))
    assert any("Mar 2026 may be incomplete" in n and "22 Mar 2026" in n for n in j["notes"])
    new = next(r for r in j["table"]["rows"] if r["category"] == "Groceries")
    assert new["Change (%)"] == "new" and new["Feb 2026"] == 0  # no Groceries in Feb at all
    j = why(client, orders, dimension="region").json()
    assert j["table"]["columns"][0] == "region" and "Abuja" in j["summary"]


def test_why_row_links_show_the_rows_of_that_group_and_period(client, orders):
    j = why(client, orders, period_a="2026-02-01", period_b="2026-03-01").json()
    for row, req in zip(j["table"]["rows"], j["table"]["row_requests"]):
        got = rows(client, orders, **req)
        wanted = [r for r in orders_rows() if r["category"] == row["category"] and r["order_date"].startswith("2026-03")]
        assert got["total_matches"] == len(wanted)
    assert rows(client, orders, **j["drill"]["request"])["total_matches"] == 5  # March has five orders


def test_why_groups_beyond_the_top_are_combined(client, tmp_path):
    cats = [f"c{i}" for i in range(9)]
    data = []
    for i, c in enumerate(cats):
        data += [[c, 100 * (i + 1), "2026-01-10"], [c, 100 * (i + 1) + 10 * (i + 1), "2026-02-10"], [c, 1, "2026-03-31"]]
    ds = upload(client, make_csv(tmp_path, ["category", "sales", "day"], data))
    j = analyze(client, ds, action="why_changed", column="sales", by="day", period_a="2026-01-01", period_b="2026-02-01").json()
    assert len(j["chart"]["x"]) == 1 + 6 + 1 + 1 and j["chart"]["x"][-2] == "All other groups (3)"
    assert len(j["table"]["rows"]) == 9 and j["table"]["rows"][0]["category"] == "c8"  # 9 groups fit the table; c8 moved most (+90)
    assert j["chart"]["series"][0]["values"][0] + sum(j["chart"]["series"][0]["values"][1:-1]) == pytest.approx(j["chart"]["series"][0]["values"][-1])
    shares = sum(r["Share of change (%)"] for r in j["table"]["rows"])
    assert shares == pytest.approx(100, abs=0.5)


def test_why_with_no_change_and_no_text_column(client, tmp_path):
    ds = upload(client, make_csv(tmp_path, ["sales", "day"], [[10, "2026-01-05"], [10, "2026-02-05"], [10, "2026-03-31"]]))
    j = analyze(client, ds, action="why_changed", column="sales", by="day", period_a="2026-01-01", period_b="2026-02-01").json()
    assert j["ok"] and "same in Jan 2026 and Feb 2026" in j["summary"] and j["chart"] is None and j["table"] is None
    ds = upload(client, make_csv(tmp_path, ["sales", "day"], [[10, "2026-01-05"], [30, "2026-02-05"], [5, "2026-03-31"]], "b.csv"))
    j = analyze(client, ds, action="why_changed", column="sales", by="day", period_a="2026-01-01", period_b="2026-02-01").json()
    assert "rose by ₦20" in j["summary"] and any("no text column" in n for n in j["notes"]) and j["chart"] is None


def test_why_errors_are_helpful(client, orders, tmp_path):
    def err(**kw):
        r = why(client, orders, **kw)
        assert r.status_code == 400
        return r.json()["error"]
    assert err(period_a="2026-02-01", period_b="2026-02-20")["code"] == "INVALID_PERIOD"
    assert err(period_a="2030-01-01")["code"] == "PERIOD_OUT_OF_RANGE"
    assert err(period_a="not a date")["code"] == "INVALID_PERIOD"
    assert err(dimension="revenue")["code"] == "INVALID_ARGUMENTS"
    assert err(period_b="2026-01-01")["code"] == "INVALID_PERIOD"  # nothing before January
    r = analyze(client, orders, action="why_changed", column="category", by="order_date")
    assert r.json()["error"]["code"] == "NOT_NUMERIC"
    r = analyze(client, orders, action="why_changed", column="revenue", by="category")
    assert r.json()["error"]["code"] == "NOT_A_DATE"
    r = analyze(client, "ds_sample", action="why_changed", column="Sales")
    assert r.json()["error"]["code"] == "MISSING_ARGUMENT" and "no date column" in r.json()["error"]["message"]


def test_periods_endpoint(client, orders):
    j = client.get(f"/datasets/{orders}/periods", params={"by": "order_date"}).json()
    assert [p["label"] for p in j["periods"]] == ["Jan 2026", "Feb 2026", "Mar 2026"]
    assert [p["complete"] for p in j["periods"]] == [True, True, False] and j["grain"] == "month"
    assert client.get(f"/datasets/{orders}/periods").json()["by"] == "order_date"  # only one date column: no need to say which
    assert client.get(f"/datasets/{orders}/periods", params={"by": "category"}).json()["error"]["code"] == "NOT_A_DATE"


# ---------------------------------------------------------------- insights
def insights(client, ds):
    r = client.get(f"/datasets/{ds}/insights")
    assert r.status_code == 200, r.text
    return r.json()


def test_insights_on_the_orders_file(client, orders):
    j = insights(client, orders)
    kinds = [i["kind"] for i in j["insights"]]
    assert kinds == ["swing", "concentration"] and j["summary"] == "Hannah found 2 things worth a look"
    swing, conc = j["insights"]
    jan = sum(float(r["revenue"]) for r in orders_rows() if r["order_date"].startswith("2026-01"))
    feb = sum(float(r["revenue"]) for r in orders_rows() if r["order_date"].startswith("2026-02"))
    assert swing["title"] == f"Revenue fell {round(100 * (jan - feb) / jan)}% in Feb 2026 compared with Jan 2026"
    assert "Electronics" in swing["detail"] and "Mar 2026 is still in progress" in swing["detail"]
    total = sum(float(r["revenue"]) for r in orders_rows())
    elec = sum(float(r["revenue"]) for r in orders_rows() if r["category"] == "Electronics")
    assert conc["title"] == f"Electronics makes up {round(100 * elec / total)}% of all revenue"


def test_every_insight_button_works_and_matches_its_claim(client, orders):
    for item in insights(client, orders)["insights"]:
        for a in item["actions"]:
            if a["type"] == "rows":
                assert rows(client, orders, **a["request"])["total_matches"] >= 1, a["label"]
            else:
                r = analyze(client, orders, **a["request"])
                assert r.status_code == 200 and r.json()["ok"], a["label"]
    conc = next(i for i in insights(client, orders)["insights"] if i["kind"] == "concentration")
    assert rows(client, orders, **conc["actions"][0]["request"])["total_matches"] == 4  # Electronics rows


def test_insights_outliers_and_the_id_column_is_ignored(client, tmp_path):
    amounts = [100 + i for i in range(30)] + [9000]
    data = [[i + 1, a, f"2026-01-{(i % 28) + 1:02d}"] for i, a in enumerate(amounts)]
    ds = upload(client, make_csv(tmp_path, ["order_id", "amount", "day"], data))
    q1, _, q3 = statistics.quantiles(amounts, n=4, method="inclusive")
    assert 9000 > q3 + 3 * (q3 - q1) and max(amounts[:-1]) < q3 + 3 * (q3 - q1)
    items = [i for i in insights(client, ds)["insights"] if i["kind"] == "outliers"]
    assert len(items) == 1 and items[0]["id"] == "outliers:amount"  # order_id (1..31, all different) is not flagged
    assert items[0]["title"] == "1 unusually large value in “amount”"
    got = rows(client, ds, **items[0]["actions"][0]["request"])
    assert got["total_matches"] == 1 and got["rows"][0]["amount"] == 9000.0


def test_insights_a_long_natural_tail_is_not_an_outlier(client, tmp_path):
    amounts = [round(1.1 ** k, 2) for k in range(81)]  # smoothly skewed, like sales: many small, a few big, no gaps
    q1, _, q3 = statistics.quantiles(amounts, n=4, method="inclusive")
    assert sum(1 for a in amounts if a > q3 + 3 * (q3 - q1)) >= 1  # the plain fence rule WOULD flag the top of the tail
    data = [[f"c{i % 7}", a, f"2026-01-{(i % 28) + 1:02d}"] for i, a in enumerate(amounts)]
    ds = upload(client, make_csv(tmp_path, ["customer", "amount", "day"], data))
    assert not [i for i in insights(client, ds)["insights"] if i["kind"] == "outliers"]


def test_insights_duplicates_and_blanks_and_ranking(client, tmp_path):
    data = [[f"cust{i}", 100 + i, "2026-01-10", "Lagos" if i % 4 else ""] for i in range(20)]
    data += [data[3], data[7]]  # two exact copies
    ds = upload(client, make_csv(tmp_path, ["customer", "amount", "day", "region"], data))
    j = insights(client, ds)
    by_kind = {i["kind"]: i for i in j["insights"]}
    blanks = sum(1 for r in data if r[3] == "")
    assert by_kind["duplicates"]["title"] == "2 duplicate rows"
    assert by_kind["blanks"]["title"] == f"“region” is blank in {round(100 * blanks / 22)}% of rows"
    assert rows(client, ds, **by_kind["blanks"]["actions"][0]["request"])["total_matches"] == blanks
    assert rows(client, ds, **by_kind["duplicates"]["actions"][0]["request"])["total_matches"] == 4  # the 2 originals + 2 copies
    order = [i["kind"] for i in j["insights"]]
    assert order.index("duplicates") < order.index("blanks")  # duplicates (notable) before blanks (info)


def test_insights_stay_quiet_when_there_is_nothing_to_say(client, tmp_path, orders):
    j = insights(client, "ds_sample")  # 8 rows: too few for statistics, no duplicates, no blanks
    assert j["insights"] == [] and j["summary"] == "Hannah checked 5 things and found nothing unusual"
    data = [[f"c{i % 5}", 100 + (i % 7), f"2026-0{1 + i % 3}-{10 + i % 10}"] for i in range(60)]
    ds = upload(client, make_csv(tmp_path, ["customer", "amount", "day"], data))
    assert insights(client, ds)["insights"] == []  # evenly spread, steady: nothing to flag


def test_insights_negative_amounts_never_produce_shares(client, tmp_path):
    data = [[f"c{i % 6}", (-500 if i == 0 else 10 + i), "2026-01-10"] for i in range(30)]
    ds = upload(client, make_csv(tmp_path, ["customer", "amount", "day"], data))
    assert not [i for i in insights(client, ds)["insights"] if i["kind"] == "concentration"]


def test_insights_swing_ignores_tiny_periods(client, tmp_path):
    data = [["a", 1000, f"2026-01-{d:02d}"] for d in range(1, 11)] + [["a", 10, "2026-02-03"], ["a", 20, "2026-02-04"]]
    data += [["a", 1000, f"2026-03-{d:02d}"] for d in range(1, 11)] + [["a", 5, "2026-04-30"]]
    ds = upload(client, make_csv(tmp_path, ["customer", "amount", "day"], data))
    # Feb has 2 rows (below the minimum), so a 99% "drop" in Feb must not be reported
    assert not [i for i in insights(client, ds)["insights"] if i["kind"] == "swing"]


def test_insights_unknown_dataset(client):
    assert client.get("/datasets/ds_nope/insights").status_code == 404


def test_new_endpoints_are_fast_on_60k_rows(client, tmp_path):
    import random
    random.seed(3)
    cats = [f"cat{i}" for i in range(25)]
    regions = ["Lagos", "Abuja", "Kano", "Ibadan"]
    data = [[random.choice(cats), random.choice(regions), round(random.uniform(1, 5000), 2), date(2024, 1, 1) + timedelta(days=i % 700)]
            for i in range(60000)]
    ds = upload(client, make_csv(tmp_path, ["category", "region", "revenue", "order_date"], data, "big.csv"))
    t = time.time()
    ins = insights(client, ds)
    t_ins = time.time() - t
    t = time.time()
    w = why(client, ds).json()
    t_why = time.time() - t
    t = time.time()
    r = rows(client, ds, filters=[{"column": "region", "op": "eq", "value": "Kano"}], sort_by="revenue", limit=50)
    t_rows = time.time() - t
    print(f"60k rows: insights {t_ins:.2f}s, why {t_why:.2f}s, rows {t_rows:.2f}s")
    assert w["ok"] and r["total_matches"] == sum(1 for x in data if x[1] == "Kano") and ins["ok"]
    assert t_ins < 3 and t_why < 2 and t_rows < 1


def test_first_visit_requests_made_at_the_same_time_do_not_collide(client):
    """The app asks for profile, insights and rows at once on first load; the sample file must be created only once."""
    from concurrent.futures import ThreadPoolExecutor

    urls = ["/datasets/ds_sample/profile", "/datasets/ds_sample/insights", "/datasets/ds_sample/profile", "/datasets/ds_sample/insights"] * 3
    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(lambda u: client.get(u).status_code, urls))
    assert codes == [200] * len(urls)
