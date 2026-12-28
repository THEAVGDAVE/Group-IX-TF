import csv
from pathlib import Path


def up(client, tmp_path, header, rows, name="p.csv"):
    p = tmp_path / name
    with p.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    with open(p, "rb") as f:
        return client.post("/upload", files={"file": (name, f, "text/csv")}).json()["dataset_id"]


def profit(client, ds):
    r = client.get(f"/datasets/{ds}/profit")
    assert r.status_code == 200, r.text
    return r.json()


def test_sample_dataset_reads_its_profit_column(client):
    j = profit(client, "ds_sample")
    assert j["status"] == "found" and j["total"] == 310000 + 225000 + 142000 + 205000 + 286000 + 98000 + 116000 + 76000
    assert j["display"] == "₦1,458,000" and j["columns"] == ["Profit"]
    assert j["margin_pct"] == round(100 * 1458000 / 5780000, 1) == 25.2  # against the Sales column


def test_calculates_profit_from_sales_and_cost_row_by_row(client, tmp_path):
    rows = [["a", 1000, 600], ["b", 500, 700], ["c", 250, 100.5], ["d", 2000, None], ["e", None, 50]]
    j = profit(client, up(client, tmp_path, ["item", "Sales", "Cost"], rows))
    assert j["status"] == "calculated" and j["columns"] == ["Sales", "Cost"]
    assert j["total"] == (1000 - 600) + (500 - 700) + (250 - 100.5) == 349.5  # d and e lack a value, so are left out
    assert j["rows_used"] == 3 and j["rows_skipped"] == 2 and any("2 rows are missing" in n for n in j["notes"])
    assert j["margin_pct"] == round(100 * 349.5 / 1750, 1)  # margin uses the same three rows
    assert j["how"] == "Profit = Sales − Cost, worked out for every row and added up."


def test_a_loss_is_a_negative_number(client, tmp_path):
    j = profit(client, up(client, tmp_path, ["revenue", "cogs"], [[100, 150], [200, 260]]))
    assert j["total"] == -110 and j["display"] == "-₦110"


def test_unit_price_unit_cost_and_quantity(client, tmp_path):
    rows = [["x", 50, 30, 10], ["y", 20, 25, 4], ["z", 100, 40, 1]]
    j = profit(client, up(client, tmp_path, ["item", "Unit Price", "Unit Cost", "Quantity"], rows))
    assert j["status"] == "calculated" and j["total"] == (50 - 30) * 10 + (20 - 25) * 4 + (100 - 40) * 1 == 240
    assert j["margin_pct"] == round(100 * 240 / (500 + 80 + 100), 1)
    assert j["columns"] == ["Unit Price", "Unit Cost", "Quantity"]


def test_a_margin_percentage_is_not_mistaken_for_profit(client, tmp_path):
    j = profit(client, up(client, tmp_path, ["item", "sales", "profit_margin"], [["a", 100, 12.5], ["b", 200, 30]]))
    assert j["status"] == "not_available"  # 12.5 + 30 = 42.5 would be nonsense as a profit amount
    j = profit(client, up(client, tmp_path, ["item", "sales", "profit", "profit_margin_pct"], [["a", 100, 20, 20.0], ["b", 200, 50, 25.0]], "q.csv"))
    assert j["status"] == "found" and j["total"] == 70 and j["columns"] == ["profit"]


def test_several_candidates_are_never_guessed(client, tmp_path):
    j = profit(client, up(client, tmp_path, ["sales", "cogs", "shipping_cost"], [[100, 40, 5], [200, 90, 8]]))
    assert j["status"] == "ambiguous" and set(j["columns"]) == {"sales", "cogs", "shipping_cost"} and j["total"] is None
    assert "won't" in j["hint"] or "can't tell" in j["hint"]
    j = profit(client, up(client, tmp_path, ["gross_profit", "net_profit"], [[10, 7], [20, 12]], "r.csv"))
    assert j["status"] == "ambiguous"


def test_not_available_explains_what_is_missing(client, tmp_path):
    j = profit(client, up(client, tmp_path, ["category", "region", "amount"], [["a", "x", 5], ["b", "y", 7]]))
    assert j["status"] == "not_available" and j["total"] is None and j["display"] is None
    assert "profit column" in j["hint"] and "cost column" in j["hint"] and "“amount”" in j["hint"]
    j = profit(client, up(client, tmp_path, ["sales", "units"], [[5, 1], [7, 2]], "s.csv"))  # sales but no cost
    assert j["status"] == "not_available"


def test_unknown_dataset(client):
    assert client.get("/datasets/ds_nope/profit").status_code == 404
