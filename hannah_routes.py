"""Hannah AI front-end routes (what the React app calls).

  GET    /datasets/{id}/profile   column types, blanks, distinct counts
  POST   /datasets/{id}/analyze   the quick-analysis buttons (no AI involved)
  POST   /datasets/{id}/rows      the exact rows behind a number (filters from a result's "drill" links)
  GET    /datasets/{id}/periods   the time periods available for "why did this change?"
  GET    /datasets/{id}/profit    total profit, read from a profit column or calculated from sales and cost (never guessed)
  POST   /ask                     question -> n8n agent (adds the schema, forwards, returns its answer)
  DELETE /datasets/{id}           remove an uploaded dataset

These routes are for the browser, so they do NOT require the tool API key. The /tools/* endpoints
(called only by n8n) keep that protection. Mounted by main.py.
"""
import os
import re
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal

import httpx
from fastapi import APIRouter, Path
from pydantic import BaseModel, Field

import tools_api as core
from tools_api import ToolError, jsonable, lit, need_col, q, run

router = APIRouter()

CURRENCY = os.getenv("HANNAH_CURRENCY_SYMBOL", "₦")
N8N_URL = os.getenv("N8N_WEBHOOK_URL", "http://localhost:5678/webhook/hannah-ask")
N8N_AUTH_HEADER = os.getenv("N8N_WEBHOOK_AUTH_HEADER", "")  # e.g. X-API-Key (optional)
N8N_AUTH_VALUE = os.getenv("N8N_WEBHOOK_AUTH_VALUE", "")

DS_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"
MONEY_WORDS = re.compile(r"sales|revenue|amount|profit|price|cost|income|spend|salary|fee|expense|turnover|balance|payment", re.I)
MAX_GROUPS = 10
MAX_POINTS = 120
TABLE_ROWS = 5
ROWS_DEFAULT = 25
ROWS_MAX = 100
CELL_LEN = 200
MAX_SHOWN_COLUMNS = 30


# ---------- small helpers ----------
def kind_of(dtype: str) -> str:
    return {"integer": "number", "number": "number", "string": "text", "date": "date", "datetime": "date", "boolean": "yesno"}.get(dtype, "text")


def value_format(column: str) -> str:
    return "currency" if MONEY_WORDS.search(column) else "number"


def _group(v: float, places: int) -> str:
    """Thousands separators with 'normal' rounding (98,200.5 -> 98,201), not Python's round-half-to-even."""
    d = Decimal(repr(v)).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
    return f"{d:,.{places}f}"


def fmt_value(v: Any, fmt: str = "number") -> str:
    if v is None:
        return "—"
    v = float(v)
    whole = abs(v - round(v)) < 1e-9
    if fmt == "currency":
        text = _group(abs(v), 0) if (whole or abs(v) >= 1000) else _group(abs(v), 2)
        return f"{'-' if v < 0 and text.strip('0.,') else ''}{CURRENCY}{text}"
    return _group(round(v), 0) if whole else _group(v, 2)


def numeric_columns(cols: dict) -> list[str]:
    return [c for c, i in cols.items() if i["dtype"] in ("integer", "number")]


def date_columns(cols: dict) -> list[str]:
    return [c for c, i in cols.items() if i["dtype"] in ("date", "datetime")]


def need_numeric(name: str | None, cols: dict, what: str) -> str:
    if not name:
        raise ToolError("MISSING_ARGUMENT", f"Choose a column for '{what}'.", 400, numeric_columns=numeric_columns(cols))
    c = need_col(name, cols)
    if cols[c]["dtype"] not in ("integer", "number"):
        nums = numeric_columns(cols)
        hint = f" Try one of: {', '.join(nums[:6])}." if nums else " This file has no number columns."
        raise ToolError("NOT_NUMERIC", f"'{c}' is not a number column, so Hannah can't do this with it.{hint}", 400, numeric_columns=nums)
    return c


def result(action: str, title: str, summary: str, *, headline=None, extras=None, chart=None, table=None,
           assumptions=None, notes=None, method: str = "", rows_used: int | None = None, drill=None) -> dict:
    return {
        "ok": True, "action": action, "title": title, "summary": summary, "headline": headline,
        "extras": extras or [], "chart": chart, "table": table, "assumptions": assumptions or [],
        "notes": notes or [], "method": method, "rows_used": rows_used, "drill": drill,
    }


# ---------- "show me the rows behind this": requests the front end can send to /rows as they are ----------
def rows_req(filters=None, sort_by: str | None = None, sort_order: str = "desc", mode: str = "rows") -> dict:
    return {"filters": filters or [], "sort_by": sort_by, "sort_order": sort_order, "mode": mode}


def drill_link(label: str, request: dict) -> dict:
    return {"label": label, "request": request}


def eq_filter(column: str, label: Any) -> dict:
    """Match a group label produced by the analyses (a blank group is labelled '(blank)')."""
    return {"column": column, "op": "eq", "value": None if label == "(blank)" else label}


def not_blank(column: str) -> dict:
    return {"column": column, "op": "neq", "value": None}


def period_filters(column: str, start: date, end_exclusive: date) -> list[dict]:
    return [{"column": column, "op": "gte", "value": start.isoformat()}, {"column": column, "op": "lt", "value": end_exclusive.isoformat()}]


def hv(label: str, value: Any, fmt: str = "number") -> dict:
    return {"label": label, "value": jsonable(value), "display": fmt_value(value, fmt), "format": fmt}


def chart_of(kind: str, labels: list, values: list, name: str, fmt: str) -> dict:
    return {
        "type": kind, "x": labels,
        "series": [{"name": name, "values": [jsonable(v) for v in values], "display": [fmt_value(v, fmt) for v in values]}],
    }


def blank_note(nulls: int) -> list[str]:
    return [f"{nulls:,} blank value{'s' if nulls != 1 else ''} skipped"] if nulls else []


# ---------- profile ----------
@router.get("/datasets/{dataset_id}/profile")
def profile(dataset_id: str = Path(pattern=DS_PATTERN)):
    with core.open_dataset(dataset_id) as (con, cols):
        n = con.execute("SELECT COUNT(*) FROM t").fetchone()[0]
        sel = ", ".join(f"COUNT(*) - COUNT({q(c)}), COUNT(DISTINCT {q(c)})" for c in cols)
        _, r = run(con, f"SELECT {sel} FROM t")
        vals, out = r[0], []
        for i, (c, info) in enumerate(cols.items()):
            nulls, distinct = vals[2 * i], vals[2 * i + 1]
            out.append({
                "name": c, "dtype": info["dtype"], "kind": kind_of(info["dtype"]),
                "null_count": nulls, "null_pct": round(100 * nulls / n, 1) if n else 0.0, "distinct_count": distinct,
            })
        return {"ok": True, "dataset_id": dataset_id, "file_name": core.read_meta(dataset_id).get("file_name"), "row_count": n, "columns": out}


# ---------- analyze: the quick buttons ----------
class AnalyzeIn(BaseModel):
    action: Literal["highest", "lowest", "average", "compare_groups", "top_categories", "trend", "health_check", "why_changed"]
    column: str | None = None
    by: str | None = None
    grain: Literal["day", "week", "month", "quarter", "year"] | None = None
    period_a: str | None = None   # why_changed: start date of the "before" period (any date inside it works)
    period_b: str | None = None   # why_changed: start date of the "after" period
    dimension: str | None = None  # why_changed: column to break the change down by (default: the clearest one)


def a_extreme(con, cols, column, which):
    m = need_numeric(column, cols, which)
    fmt, big = value_format(m), which == "highest"
    _, r = run(con, f"SELECT COUNT({q(m)}), {'MAX' if big else 'MIN'}({q(m)}), COUNT(*) - COUNT({q(m)}) FROM t")
    used, val, nulls = r[0]
    if not used:
        raise ToolError("NO_VALUES", f"'{m}' has no values to compare.", 400)
    shown = [m] + [c for c in cols if c != m][:7]
    names, rows = run(
        con,
        f"SELECT {', '.join(q(c) for c in shown)} FROM t WHERE {q(m)} IS NOT NULL "
        f"ORDER BY {q(m)} {'DESC' if big else 'ASC'}, {', '.join(q(c) for c in shown[1:]) or q(m)} LIMIT {TABLE_ROWS}",
    )
    ties = run(con, f"SELECT COUNT(*) FROM t WHERE {q(m)} = ?", [val])[1][0][0]
    word = "highest" if big else "lowest"
    summary = f"The {word} {m} is {fmt_value(val, fmt)}."
    notes = blank_note(nulls)
    if ties > 1:
        notes.append(f"{ties:,} rows share this value; {min(ties, TABLE_ROWS)} shown")
    return result(
        which, f"{word.capitalize()} {m}", summary, headline=hv(f"{word.capitalize()} {m}", val, fmt),
        extras=[{"label": "Rows checked", "value": used, "display": f"{used:,}", "format": "number"}],
        table={"columns": names, "rows": core.rows_as_dicts(names, rows)},
        assumptions=[f"Uses the “{m}” column"], notes=notes,
        method=f"Looked through all {used:,} values of {m} and picked the {word} one.", rows_used=used,
        drill=drill_link("See the rows behind this", rows_req([not_blank(m)], m, "desc" if big else "asc")),
    )


def a_average(con, cols, column):
    m = need_numeric(column, cols, "average")
    fmt = value_format(m)
    _, r = run(con, f"SELECT COUNT({q(m)}), AVG({q(m)}), SUM({q(m)}), MEDIAN({q(m)}), COUNT(*) - COUNT({q(m)}) FROM t")
    used, avg, total, med, nulls = r[0]
    if not used:
        raise ToolError("NO_VALUES", f"'{m}' has no values to average.", 400)
    return result(
        "average", f"Average {m}", f"On average, {m} is {fmt_value(avg, fmt)} across {used:,} records "
        f"(total {fmt_value(total, fmt)}, middle value {fmt_value(med, fmt)}).",
        headline=hv(f"Average {m}", avg, fmt),
        extras=[hv("Total", total, fmt), hv("Median", med, fmt), {"label": "Records", "value": used, "display": f"{used:,}", "format": "number"}],
        assumptions=[f"Uses the “{m}” column"], notes=blank_note(nulls),
        method=f"Added up all {used:,} values of {m} and divided by {used:,}.", rows_used=used,
        drill=drill_link("See the rows used", rows_req([not_blank(m)], m, "desc")),
    )


def a_compare(con, cols, column, by):
    m = need_numeric(column, cols, "compare groups")
    if not by:
        raise ToolError("MISSING_ARGUMENT", "Choose a column to compare by (for example a category or region).", 400,
                        valid_columns=[c for c in cols if c != m])
    g = need_col(by, cols)
    if g == m:
        raise ToolError("INVALID_ARGUMENTS", "Pick a different column to compare by.", 400)
    fmt = value_format(m)
    _, rows = run(
        con,
        f"WITH g AS (SELECT COALESCE(CAST({q(g)} AS VARCHAR), '(blank)') AS label, SUM({q(m)}) AS v FROM t GROUP BY 1) "
        f"SELECT label, v, SUM(v) OVER () AS total, COUNT(*) OVER () AS n FROM g ORDER BY v DESC NULLS LAST, label LIMIT {MAX_GROUPS}",
    )
    if not rows:
        raise ToolError("NO_VALUES", "There is nothing to compare.", 400)
    labels, values = [r[0] for r in rows], [r[1] for r in rows]
    total, n = rows[0][2], rows[0][3]
    share = [round(100 * (v or 0) / total, 1) if total else None for v in values]
    notes = [f"Showing the top {MAX_GROUPS} of {n:,} groups"] if n > MAX_GROUPS else []
    if n > 200:
        notes.append(f"“{g}” has {n:,} different values, so each group is small")
    lead = f"{labels[0]} has the highest {m} at {fmt_value(values[0], fmt)}"
    summary = lead + (f", {share[0]}% of the total." if share[0] is not None and n > 1 else ".")
    return result(
        "compare_groups", f"{m} by {g}", summary, headline=hv(f"Top {g}: {labels[0]}", values[0], fmt),
        extras=[hv("Total", total, fmt), {"label": "Groups", "value": n, "display": f"{n:,}", "format": "number"}],
        chart=chart_of("bar", labels, values, f"Total {m}", fmt),
        table={"columns": [g, f"Total {m}", "Share of total (%)"],
               "rows": [{g: l, f"Total {m}": jsonable(v), "Share of total (%)": s} for l, v, s in zip(labels, values, share)],
               "row_requests": [rows_req([eq_filter(g, l)], m, "desc") for l in labels]},
        assumptions=[f"Adds up “{m}” for each “{g}”", "Blank groups are shown as (blank)"] , notes=notes,
        method=f"Added up {m} for each {g}, then ranked the groups from highest to lowest.",
    )


def a_top_categories(con, cols, column):
    if not column:
        raise ToolError("MISSING_ARGUMENT", "Choose a column to count.", 400, valid_columns=list(cols))
    c = need_col(column, cols)
    _, rows = run(
        con,
        f"WITH g AS (SELECT COALESCE(CAST({q(c)} AS VARCHAR), '(blank)') AS label, COUNT(*) AS v FROM t GROUP BY 1) "
        f"SELECT label, v, SUM(v) OVER () AS total, COUNT(*) OVER () AS n FROM g ORDER BY v DESC, label LIMIT {MAX_GROUPS}",
    )
    labels, values = [r[0] for r in rows], [r[1] for r in rows]
    total, n = rows[0][2], rows[0][3]
    share = [round(100 * v / total, 1) for v in values]
    notes = [f"Showing the top {MAX_GROUPS} of {n:,} different values"] if n > MAX_GROUPS else []
    return result(
        "top_categories", f"Most common {c}", f"“{labels[0]}” appears most often in {c}: {values[0]:,} of {total:,} rows ({share[0]}%).",
        headline=hv(f"Most common: {labels[0]}", values[0]),
        extras=[{"label": "Different values", "value": n, "display": f"{n:,}", "format": "number"}],
        chart=chart_of("bar", labels, values, "Rows", "number"),
        table={"columns": [c, "Rows", "Share of rows (%)"], "rows": [{c: l, "Rows": v, "Share of rows (%)": s} for l, v, s in zip(labels, values, share)],
               "row_requests": [rows_req([eq_filter(c, l)]) for l in labels]},
        assumptions=[f"Counts rows for each value of “{c}”"], notes=notes,
        method=f"Counted how many rows have each value of {c} and ranked them.", rows_used=total,
    )


GRAIN_ORDER = ["day", "week", "month", "quarter", "year"]
GRAIN_STEP = {"day": "1 day", "week": "7 days", "month": "1 month", "quarter": "3 months", "year": "1 year"}
GRAIN_DAYS = {"day": 1, "week": 7, "month": 30, "quarter": 91, "year": 365}


def pick_grain(span_days: int) -> str:
    if span_days <= 21:
        return "day"
    if span_days <= 59:
        return "week"
    if span_days <= 1100:
        return "month"
    if span_days <= 5500:
        return "quarter"
    return "year"


def period_label(d, grain: str) -> str:
    if grain in ("day", "week"):
        return d.isoformat()
    if grain == "month":
        return d.strftime("%b %Y")
    if grain == "quarter":
        return f"{d.year} Q{(d.month - 1) // 3 + 1}"
    return str(d.year)


def period_start(d: date, grain: str) -> date:
    """First day of the calendar period containing d (weeks start on Monday, like DuckDB)."""
    if grain == "day":
        return d
    if grain == "week":
        return d - timedelta(days=d.weekday())
    if grain == "month":
        return d.replace(day=1)
    if grain == "quarter":
        return d.replace(month=3 * ((d.month - 1) // 3) + 1, day=1)
    return d.replace(month=1, day=1)


def next_period(d: date, grain: str) -> date:
    """First day of the period after the one that starts on d."""
    if grain == "day":
        return d + timedelta(days=1)
    if grain == "week":
        return d + timedelta(days=7)
    if grain == "month":
        return date(d.year + d.month // 12, d.month % 12 + 1, 1)
    if grain == "quarter":
        month = d.month + 3
        return date(d.year + (month - 1) // 12, (month - 1) % 12 + 1, 1)
    return date(d.year + 1, 1, 1)


def choose_grain(span_days: int, grain: str | None) -> tuple[str, list[str]]:
    """The time step to use, coarsened when there would be too many points to read."""
    chosen, notes = grain or pick_grain(span_days), []
    while span_days / GRAIN_DAYS[chosen] + 1 > MAX_POINTS and chosen != "year":
        nxt = GRAIN_ORDER[GRAIN_ORDER.index(chosen) + 1]
        notes.append(f"Grouped by {nxt} instead of {chosen} because there were too many {chosen}s to show")
        chosen = nxt
    return chosen, notes


def need_date_col(by: str | None, cols: dict, what: str) -> str:
    dates = date_columns(cols)
    if not by:
        if len(dates) == 1:
            return dates[0]
        raise ToolError("MISSING_ARGUMENT", f"Choose a date column for the {what}." if dates else f"This file has no date column, so Hannah can't show a {what}.",
                        400, date_columns=dates)
    d = need_col(by, cols)
    if cols[d]["dtype"] not in ("date", "datetime"):
        hint = f" Try: {', '.join(dates)}." if dates else " This file has no date column."
        raise ToolError("NOT_A_DATE", f"'{d}' is not a date column.{hint}", 400, date_columns=dates)
    return d


def series_for(con, d, m, grain):
    unit = grain
    lo, hi = run(
        con,
        f"SELECT CAST(date_trunc('{unit}', CAST(MIN({q(d)}) AS TIMESTAMP)) AS DATE), "
        f"CAST(date_trunc('{unit}', CAST(MAX({q(d)}) AS TIMESTAMP)) AS DATE) FROM t",
    )[1][0]
    _, rows = run(
        con,
        f"WITH b AS (SELECT CAST(date_trunc('{unit}', CAST({q(d)} AS TIMESTAMP)) AS DATE) AS p, SUM({q(m)}) AS v "
        f"FROM t WHERE {q(d)} IS NOT NULL GROUP BY 1), "
        f"s AS (SELECT CAST(x AS DATE) AS p FROM generate_series(DATE '{lo}', DATE '{hi}', INTERVAL '{GRAIN_STEP[grain]}') AS g(x)) "
        f"SELECT s.p, COALESCE(b.v, 0) FROM s LEFT JOIN b ON b.p = s.p ORDER BY s.p",
    )
    return rows


def a_trend(con, cols, column, by, grain):
    m = need_numeric(column, cols, "trend")
    if not by:
        dates = date_columns(cols)
        raise ToolError("MISSING_ARGUMENT", "Choose a date column for the trend." if dates else "This file has no date column, so Hannah can't show a trend.",
                        400, date_columns=dates)
    d = need_date_col(by, cols, "trend")
    fmt = value_format(m)
    _, r = run(con, f"SELECT CAST(MIN({q(d)}) AS DATE), CAST(MAX({q(d)}) AS DATE), COUNT({q(d)}), COUNT(*) - COUNT({q(d)}) FROM t")
    lo, hi, with_dates, no_dates = r[0]
    if not with_dates:
        raise ToolError("NO_VALUES", f"'{d}' has no dates.", 400)
    span = (hi - lo).days + 1
    chosen, notes = choose_grain(span, grain)
    rows = series_for(con, d, m, chosen)
    while len(rows) < 2 and not grain and chosen != "day":  # automatic choice too coarse for this date range
        chosen = GRAIN_ORDER[GRAIN_ORDER.index(chosen) - 1]
        rows = series_for(con, d, m, chosen)
    if len(rows) < 2:
        raise ToolError("TOO_FEW_PERIODS", f"All dates fall in one {chosen}, so there is no trend to show. Try a smaller time step.", 400)
    labels = [period_label(p, chosen) for p, _ in rows]
    values = [v for _, v in rows]
    change = [None] + [round(100 * (values[i] - values[i - 1]) / values[i - 1], 1) if values[i - 1] else None for i in range(1, len(values))]
    best, worst = max(range(len(values)), key=lambda i: values[i]), min(range(len(values)), key=lambda i: values[i])
    last = change[-1]
    summary = (f"{m} was highest in {labels[best]} ({fmt_value(values[best], fmt)}) and lowest in {labels[worst]} ({fmt_value(values[worst], fmt)}).")
    if last is not None:
        summary += f" The latest {chosen} is {'up' if last >= 0 else 'down'} {abs(last)}% on the one before."
    if no_dates:
        notes.append(f"{no_dates:,} rows without a date were left out")
    return result(
        "trend", f"{m} by {chosen}", summary, headline=hv(f"Best {chosen}: {labels[best]}", values[best], fmt),
        extras=[hv(f"Lowest {chosen}: {labels[worst]}", values[worst], fmt), hv("Total", sum(values), fmt)],
        chart=chart_of("line", labels, values, f"Total {m}", fmt),
        table={"columns": [chosen.capitalize(), f"Total {m}", "Change vs previous (%)"],
               "rows": [{chosen.capitalize(): l, f"Total {m}": jsonable(v), "Change vs previous (%)": c} for l, v, c in zip(labels, values, change)],
               "row_requests": [rows_req(period_filters(d, p, next_period(p, chosen)), m, "desc") for p, _ in rows]},
        assumptions=[f"Adds up “{m}” for each {chosen} using “{d}”", f"A {chosen} with no records counts as 0"], notes=notes,
        method=f"Grouped the rows by {chosen} using {d} and added up {m} in each.", rows_used=with_dates,
    )


# ---------- profit: use it if it is there, calculate it only when the columns make that unambiguous ----------
_WORDS = lambda name: re.findall(r"[a-z]+", re.sub(r"([a-z])([A-Z])", r"\1 \2", name).lower())  # noqa: E731  (splits camelCase too)
_NOT_AN_AMOUNT = {"margin", "pct", "percent", "percentage", "rate", "ratio", "target", "budget", "forecast", "avg", "average"}


def _pick(cols: dict, want: set, forbid: set = frozenset(), need: set = frozenset()) -> list[str]:
    out = []
    for c in numeric_columns(cols):
        w = set(_WORDS(c))
        if w & want and not (w & forbid) and (not need or w & need):
            out.append(c)
    return out


def profit_info(con, cols: dict) -> dict:
    """Total profit with the working shown. Reads a profit column, or subtracts cost from sales, or works from unit
    price, unit cost and quantity. If the columns are missing or there are several possible ones, it says so and
    never guesses."""
    n = run(con, "SELECT COUNT(*) FROM t")[1][0][0]
    numbers = numeric_columns(cols)
    revenue = _pick(cols, {"revenue", "sales", "turnover"}, _NOT_AN_AMOUNT | {"unit", "per", "price", "cost", "cogs", "tax", "discount", "return", "returns", "refund"})
    profit = _pick(cols, {"profit", "profits"}, _NOT_AN_AMOUNT)
    cost = _pick(cols, {"cost", "costs", "cogs", "expense", "expenses"}, _NOT_AN_AMOUNT | {"unit", "per", "price"})
    unit_cost = [c for c in numbers if (set(_WORDS(c)) & {"cost", "cogs"}) and (set(_WORDS(c)) & {"unit", "per", "price"}) and not set(_WORDS(c)) & _NOT_AN_AMOUNT]
    unit_price = [c for c in numbers if "price" in _WORDS(c) and not set(_WORDS(c)) & ({"cost", "cogs"} | _NOT_AN_AMOUNT)]
    quantity = _pick(cols, {"qty", "quantity", "units", "sold"})

    def done(status, **kw):
        base = {"ok": True, "status": status, "total": None, "display": None, "margin_pct": None, "how": None, "columns": [],
                "rows_used": 0, "rows_skipped": 0, "notes": [], "hint": None}
        return {**base, **kw}

    def finish(expr, rev_expr, ok_expr, how, used_cols, extra_notes=()):
        total, rev_total, used = run(con, f"SELECT SUM({expr}), SUM({rev_expr}) FILTER (WHERE {ok_expr}), COUNT(*) FILTER (WHERE {ok_expr}) FROM t")[1][0]
        if not used:
            return done("not_available", hint=f"The columns {', '.join('“' + c + '”' for c in used_cols)} have no rows where every value is filled in.")
        notes = list(extra_notes)
        if used < n:
            notes.append(f"{n - used:,} rows are missing a value in these columns and were left out")
        margin = round(100 * total / rev_total, 1) if rev_total else None
        return done("found" if len(used_cols) == 1 else "calculated", total=jsonable(total), display=fmt_value(total, "currency"),
                    margin_pct=margin, how=how, columns=used_cols, rows_used=used, rows_skipped=n - used, notes=notes)

    if len(profit) > 1:
        return done("ambiguous", columns=profit, hint=f"There is more than one profit column ({', '.join(profit)}). Hannah won't pick one for you.")
    if profit:
        p = profit[0]
        rev = revenue[0] if len(revenue) == 1 else None
        ok = f"{q(p)} IS NOT NULL" + (f" AND {q(rev)} IS NOT NULL" if rev else "")
        res = finish(q(p), q(rev) if rev else "NULL", ok, f"Added up the “{p}” column.", [p])
        if rev is None:
            res["margin_pct"] = None
        return res
    if revenue and cost:
        if len(revenue) > 1 or len(cost) > 1:
            return done("ambiguous", columns=revenue + cost, hint="There is more than one possible " + ("sales" if len(revenue) > 1 else "cost") + " column ("
                        + ", ".join(revenue if len(revenue) > 1 else cost) + "), so Hannah can't tell which to use. Rename or remove the extra one and upload again.")
        r, c = revenue[0], cost[0]
        notes = ["The cost column has negative numbers, so check its sign"] if run(con, f"SELECT COUNT(*) FROM t WHERE {q(c)} < 0")[1][0][0] else []
        return finish(f"({q(r)} - {q(c)})", q(r), f"{q(r)} IS NOT NULL AND {q(c)} IS NOT NULL", f"Profit = {r} − {c}, worked out for every row and added up.", [r, c], notes)
    if len(unit_price) == 1 and len(unit_cost) == 1 and len(quantity) == 1:
        pr, uc, qt = unit_price[0], unit_cost[0], quantity[0]
        ok = f"{q(pr)} IS NOT NULL AND {q(uc)} IS NOT NULL AND {q(qt)} IS NOT NULL"
        return finish(f"(({q(pr)} - {q(uc)}) * {q(qt)})", f"({q(pr)} * {q(qt)})", ok,
                      f"Profit = ({pr} − {uc}) × {qt}, worked out for every row and added up.", [pr, uc, qt])
    have = ", ".join(f"“{c}”" for c in numbers) or "none"
    return done("not_available", hint="Hannah can show profit when the file has a profit column, or a sales/revenue column plus a cost column. "
                f"She can't work it out from this file's number columns ({have}), and she won't guess.")


@router.get("/datasets/{dataset_id}/profit")
def profit(dataset_id: str = Path(pattern=DS_PATTERN)):
    with core.open_dataset(dataset_id) as (con, cols):
        return profit_info(con, cols)


# ---------- why did this change? ----------
WHY_MAX_DIMENSIONS = 6
WHY_MAX_DISTINCT = 500
WATERFALL_BARS = 6
WHY_TABLE_ROWS = 10


def fmt_delta(v: float, fmt: str) -> str:
    return ("+" if v > 0 else "-" if v < 0 else "") + fmt_value(abs(v), fmt)


def why_core(con, cols, m, d, grain, period_a, period_b, dimension, *, skip_incomplete_default=False) -> dict:
    """Compare the total of metric m in two periods and split the change by a column. Returns plain numbers."""
    fmt = value_format(m)
    _, r = run(con, f"SELECT CAST(MIN({q(d)}) AS DATE), CAST(MAX({q(d)}) AS DATE), COUNT({q(d)}), COUNT(*) - COUNT({q(d)}) FROM t")
    lo, hi, with_dates, no_dates = r[0]
    if not with_dates:
        raise ToolError("NO_VALUES", f"'{d}' has no dates.", 400)
    chosen, notes = choose_grain((hi - lo).days + 1, grain)
    rows = series_for(con, d, m, chosen)
    while len(rows) < 2 and not grain and chosen != "day":
        chosen = GRAIN_ORDER[GRAIN_ORDER.index(chosen) - 1]
        rows = series_for(con, d, m, chosen)
    if len(rows) < 2:
        raise ToolError("TOO_FEW_PERIODS", f"All dates fall in one {chosen}, so there is nothing to compare. Try a smaller time step.", 400)
    starts = [p for p, _ in rows]
    totals = dict(rows)
    last_incomplete = next_period(starts[-1], chosen) - timedelta(days=1) > hi

    def pick(value):
        if value is None:
            return None
        dt = _iso_date(value)
        if dt is None:
            raise ToolError("INVALID_PERIOD", f"'{value}' is not a valid date. Use a format like 2026-03-01.", 400)
        ps = period_start(dt, chosen)
        if ps not in totals:
            raise ToolError("PERIOD_OUT_OF_RANGE", f"{period_label(ps, chosen)} is outside the dates in this file "
                            f"({period_label(starts[0], chosen)} to {period_label(starts[-1], chosen)}).", 400,
                            valid_periods=[period_label(p, chosen) for p in starts[-12:]])
        return ps

    a, b = pick(period_a), pick(period_b)
    end_text = hi.strftime("%d %b %Y").lstrip("0")
    if a is None and b is None:
        leave_out = skip_incomplete_default and last_incomplete and len(starts) >= 3
        use = starts[:-1] if leave_out else starts
        b, a = use[-1], use[-2]
        if leave_out:
            notes.append(f"{period_label(starts[-1], chosen)} was left out because it is incomplete (the data ends on {end_text}). Pick it yourself to include it")
    elif b is None:
        b = starts[-1] if starts[-1] != a else None
    elif a is None:
        i = starts.index(b)
        a = starts[i - 1] if i > 0 else None
    if a is None or b is None or a == b:
        raise ToolError("INVALID_PERIOD", "Pick two different periods to compare, with an earlier one available.", 400,
                        valid_periods=[period_label(p, chosen) for p in starts[-12:]])
    a_next, b_next = next_period(a, chosen), next_period(b, chosen)
    ta, tb = totals[a], totals[b]
    delta = tb - ta
    for label, start in ((period_label(a, chosen), a), (period_label(b, chosen), b)):
        if start == starts[-1] and last_incomplete:
            notes.append(f"{label} may be incomplete: the data ends on {end_text}, so its total only covers part of the {chosen}")

    # which column to split the change by
    if dimension:
        dim = need_col(dimension, cols)
        if dim in (m, d):
            raise ToolError("INVALID_ARGUMENTS", "Pick a different column to break the change down by.", 400)
        candidates = [dim]
    else:
        text_cols = [c for c, i in cols.items() if i["dtype"] in ("string", "boolean") and c not in (m, d)]
        distinct = run(con, f"SELECT {', '.join(f'COUNT(DISTINCT {q(c)})' for c in text_cols)} FROM t")[1][0] if text_cols else []
        candidates = [c for c, n_d in zip(text_cols, distinct) if 2 <= n_d <= WHY_MAX_DISTINCT][:WHY_MAX_DIMENSIONS]

    win_lo, win_hi = min(a, b), max(a_next, b_next)
    cd = f"CAST({q(d)} AS DATE)"

    def split_by(g):
        _, got = run(
            con,
            f"SELECT COALESCE(CAST({q(g)} AS VARCHAR), '(blank)') AS grp, "
            f"SUM({q(m)}) FILTER (WHERE {cd} >= ? AND {cd} < ?) AS a, SUM({q(m)}) FILTER (WHERE {cd} >= ? AND {cd} < ?) AS b "
            f"FROM t WHERE {q(d)} IS NOT NULL AND {cd} >= ? AND {cd} < ? GROUP BY 1",
            [a, a_next, b, b_next, win_lo, win_hi],
        )
        groups = [{"label": l, "a": va or 0.0, "b": vb or 0.0, "delta": (vb or 0.0) - (va or 0.0)} for l, va, vb in got if va is not None or vb is not None]
        groups.sort(key=lambda x: (-abs(x["delta"]), x["label"]))
        return groups

    best, best_score = None, -1.0
    for g in candidates:
        groups = split_by(g)
        moves = sum(abs(x["delta"]) for x in groups)
        if len(groups) < 2 or not moves:
            continue
        # how much clearer than an even spread is the story? (top 3 groups' share of all movement, minus what an even spread gives)
        score = sum(abs(x["delta"]) for x in groups[:3]) / moves - min(1.0, 3 / len(groups))
        if score > best_score:
            best, best_score = (g, groups), score
    if best is None and candidates and dimension:
        best = (candidates[0], split_by(candidates[0]))
    dim, groups = best if best else (None, [])
    return {
        "metric": m, "date_column": d, "grain": chosen, "fmt": fmt, "a": a, "b": b, "a_next": a_next, "b_next": b_next,
        "a_label": period_label(a, chosen), "b_label": period_label(b, chosen), "ta": ta, "tb": tb, "delta": delta,
        "pct": round(100 * delta / ta, 1) if ta else None, "dimension": dim, "groups": groups,
        "chose_dimension": not dimension, "notes": notes, "rows_used": with_dates, "no_dates": no_dates,
        "valid_periods": [period_label(p, chosen) for p in starts[-12:]],
    }


def a_why(con, cols, column, by, grain, period_a, period_b, dimension):
    m = need_numeric(column, cols, "why did this change")
    d = need_date_col(by, cols, "comparison over time")
    w = why_core(con, cols, m, d, grain, period_a, period_b, dimension, skip_incomplete_default=True)
    fmt, A, B, delta, pct = w["fmt"], w["a_label"], w["b_label"], w["delta"], w["pct"]
    groups, dim, notes = w["groups"], w["dimension"], list(w["notes"])

    if delta == 0:
        summary = f"{m} was the same in {A} and {B} ({fmt_value(w['ta'], fmt)})."
    elif w["ta"] == 0:
        summary = f"{m} went from nothing in {A} to {fmt_value(w['tb'], fmt)} in {B}."
    else:
        summary = f"{m} {'rose' if delta > 0 else 'fell'} by {fmt_value(abs(delta), fmt)} ({abs(pct)}%) from {A} to {B}."
    sign = 1 if delta > 0 else -1
    driver = next((g for g in groups if g["delta"] * sign > 0), None)
    if driver and delta:
        share = round(100 * driver["delta"] / delta)
        summary += f" The biggest driver was {driver['label']} ({fmt_delta(driver['delta'], fmt)}, {share}% of the change)"
        offset = next((g for g in groups if g["delta"] * sign < 0 and abs(g["delta"]) >= 0.1 * abs(delta)), None)
        summary += f", partly offset by {offset['label']} ({fmt_delta(offset['delta'], fmt)})." if offset else "."
    elif not dim:
        notes.append("This file has no text column to break the change down by, so only the totals are shown")

    headline = hv(f"Change from {A} to {B}", delta, fmt)
    headline["display"] = fmt_delta(delta, fmt) + (f" ({'+' if pct > 0 else ''}{pct}%)" if pct is not None else "")
    extras = [hv(f"Total in {A}", w["ta"], fmt), hv(f"Total in {B}", w["tb"], fmt)]
    if dim:
        extras.append({"label": "Broken down by", "value": dim, "display": dim, "format": "text"})

    chart = table = None
    nonzero = [g for g in groups if g["delta"]]
    if nonzero:
        top, rest = nonzero[:WATERFALL_BARS], nonzero[WATERFALL_BARS:]
        xs, vals, disp, kinds = [A], [w["ta"]], [fmt_value(w["ta"], fmt)], ["total"]
        for g in top:
            xs.append(g["label"]); vals.append(g["delta"]); disp.append(fmt_delta(g["delta"], fmt)); kinds.append("delta")
        if rest:
            other = sum(g["delta"] for g in rest)
            xs.append(f"All other groups ({len(rest)})"); vals.append(other); disp.append(fmt_delta(other, fmt)); kinds.append("delta")
        xs.append(B); vals.append(w["tb"]); disp.append(fmt_value(w["tb"], fmt)); kinds.append("total")
        chart = {"type": "waterfall", "x": xs, "kinds": kinds,
                 "series": [{"name": f"Change in {m}", "values": [jsonable(v) for v in vals], "display": disp}]}

        shown = groups[:WHY_TABLE_ROWS]
        in_a = period_filters(w["date_column"], w["a"], w["a_next"])
        in_b = period_filters(w["date_column"], w["b"], w["b_next"])
        trows, requests = [], []
        for g in shown:
            gpct = "new" if (g["a"] == 0 and g["b"] > 0) else (round(100 * g["delta"] / g["a"], 1) if g["a"] else None)
            trows.append({dim: g["label"], A: jsonable(g["a"]), B: jsonable(g["b"]), "Change": jsonable(g["delta"]), "Change (%)": gpct,
                          "Share of change (%)": round(100 * g["delta"] / delta, 1) if delta else None})
            # show the rows from the period where the group has activity (the "after" period unless the group vanished)
            requests.append(rows_req([eq_filter(dim, g["label"])] + (in_b if g["b"] else in_a), m, "desc"))
        if len(groups) > len(shown):
            more = groups[len(shown):]
            trows.append({dim: f"All other groups ({len(more)})", A: jsonable(sum(g["a"] for g in more)), B: jsonable(sum(g["b"] for g in more)),
                          "Change": jsonable(sum(g["delta"] for g in more)), "Change (%)": None,
                          "Share of change (%)": round(100 * sum(g["delta"] for g in more) / delta, 1) if delta else None})
            requests.append(None)
        table = {"columns": [dim, A, B, "Change", "Change (%)", "Share of change (%)"], "rows": trows, "row_requests": requests}
        notes.append("A group's share of the change can be above 100% when other groups moved the opposite way")

    assumptions = [f"Adds up “{m}” for each calendar {w['grain']}, using “{d}”", f"Compares {B} with {A}"]
    if dim:
        assumptions.append(f"Splits the change by “{dim}”" + (" because that split shows the clearest pattern" if w["chose_dimension"] else ""))
    return result(
        "why_changed", f"Why {m} changed", summary, headline=headline, extras=extras, chart=chart, table=table,
        assumptions=assumptions, notes=notes, rows_used=w["rows_used"],
        method=f"Added up {m} in {A} and in {B}, then for every {dim or 'group'} worked out how much of the difference came from it.",
        drill=drill_link(f"See the {B} rows", rows_req(period_filters(d, w["b"], w["b_next"]), m, "desc")),
    )


@router.get("/datasets/{dataset_id}/periods")
def periods(by: str | None = None, grain: Literal["day", "week", "month", "quarter", "year"] | None = None,
            dataset_id: str = Path(pattern=DS_PATTERN)):
    """The calendar periods in a date column (newest last) so the app can offer a 'compare X with Y' choice."""
    with core.open_dataset(dataset_id) as (con, cols):
        d = need_date_col(by, cols, "comparison over time")
        _, r = run(con, f"SELECT CAST(MIN({q(d)}) AS DATE), CAST(MAX({q(d)}) AS DATE), COUNT({q(d)}) FROM t")
        lo, hi, n = r[0]
        if not n:
            raise ToolError("NO_VALUES", f"'{d}' has no dates.", 400)
        chosen, _ = choose_grain((hi - lo).days + 1, grain)
        out, p = [], period_start(lo, chosen)
        while p <= hi:
            nxt = next_period(p, chosen)
            out.append({"value": p.isoformat(), "label": period_label(p, chosen), "complete": nxt - timedelta(days=1) <= hi})
            p = nxt
        return {"ok": True, "by": d, "grain": chosen, "periods": out[-60:], "date_range": [lo.isoformat(), hi.isoformat()]}


def a_health(con, cols):
    n = con.execute("SELECT COUNT(*) FROM t").fetchone()[0]
    parts = []
    for c, info in cols.items():
        parts += [f"COUNT(*) - COUNT({q(c)})", f"COUNT(DISTINCT {q(c)})"]
        parts.append(f"COUNT(*) FILTER (WHERE {q(c)} < 0)" if info["dtype"] in ("integer", "number") else "0")
    vals = run(con, f"SELECT {', '.join(parts)} FROM t")[1][0]
    dup = n - con.execute("SELECT COUNT(*) FROM (SELECT DISTINCT * FROM t)").fetchone()[0]
    rows, blank_cols, issues = [], 0, 0
    total_blanks = 0
    for i, (c, info) in enumerate(cols.items()):
        nulls, distinct, neg = vals[3 * i], vals[3 * i + 1], vals[3 * i + 2]
        total_blanks += nulls
        notes = []
        if nulls:
            blank_cols += 1
        if n > 1 and distinct <= 1 and nulls < n:
            notes.append("Every value is the same")
        if neg:
            notes.append(f"{neg:,} negative value{'s' if neg != 1 else ''}")
        if nulls == n:
            notes.append("Completely empty")
        issues += 1 if (nulls or notes) else 0
        rows.append({"Column": c, "Type": kind_of(info["dtype"]).replace("yesno", "yes/no"), "Blanks": nulls,
                     "Blanks (%)": round(100 * nulls / n, 1) if n else 0.0, "Notes": "; ".join(notes) or "—"})
    rows.sort(key=lambda r: (r["Blanks"] == 0 and r["Notes"] == "—", -r["Blanks"]))
    if dup:
        issues += 1
    shown = rows[:30]
    row_requests = [rows_req([{"column": r["Column"], "op": "eq", "value": None}]) if r["Blanks"] else None for r in shown]
    findings = []
    if blank_cols:
        findings.append(f"{blank_cols} column{'s have' if blank_cols != 1 else ' has'} blanks")
    if dup:
        findings.append(f"{dup:,} duplicate row{'s' if dup != 1 else ''}")
    flagged = sum(1 for r in rows if r["Notes"] != "—")
    if flagged:
        findings.append(f"{flagged} column{'s have' if flagged != 1 else ' has'} unusual values")
    summary = "Looks clean. No blanks, duplicates or unusual values found." if not findings else "Things to check: " + ", ".join(findings) + "."
    headline = {"label": "Health check", "value": issues, "display": "Looks clean" if not issues else f"{issues} thing{'s' if issues != 1 else ''} to check", "format": "text"}
    return result(
        "health_check", "Health check", summary, headline=headline,
        extras=[{"label": "Rows", "value": n, "display": f"{n:,}", "format": "number"},
                {"label": "Columns", "value": len(cols), "display": f"{len(cols):,}", "format": "number"},
                {"label": "Duplicate rows", "value": dup, "display": f"{dup:,}", "format": "number"},
                {"label": "Blank cells", "value": total_blanks, "display": f"{total_blanks:,}", "format": "number"}],
        table={"columns": ["Column", "Type", "Blanks", "Blanks (%)", "Notes"], "rows": shown, "row_requests": row_requests},
        assumptions=["A blank is an empty cell, or the text NA, N/A or null"],
        notes=[f"Showing {len(shown)} of {len(rows)} columns, those needing attention first"] if len(rows) > len(shown) else [],
        method="Counted blank cells, repeated rows, columns where every value is identical and negative numbers.", rows_used=n,
        drill=drill_link("See the duplicated rows", rows_req(mode="duplicates")) if dup else None,
    )


@router.post("/datasets/{dataset_id}/analyze")
def analyze(body: AnalyzeIn, dataset_id: str = Path(pattern=DS_PATTERN)):
    with core.open_dataset(dataset_id) as (con, cols):
        a = body.action
        if a in ("highest", "lowest"):
            return a_extreme(con, cols, body.column, a)
        if a == "average":
            return a_average(con, cols, body.column)
        if a == "compare_groups":
            return a_compare(con, cols, body.column, body.by)
        if a == "top_categories":
            return a_top_categories(con, cols, body.column)
        if a == "trend":
            return a_trend(con, cols, body.column, body.by, body.grain)
        if a == "why_changed":
            return a_why(con, cols, body.column, body.by, body.grain, body.period_a, body.period_b, body.dimension)
        return a_health(con, cols)


# ---------- rows: what is behind a number ----------
class RowsIn(BaseModel):
    filters: list[core.Filter] = []
    sort_by: str | None = None
    sort_order: Literal["asc", "desc"] = "desc"
    mode: Literal["rows", "duplicates"] = "rows"
    limit: int = ROWS_DEFAULT
    offset: int = 0


_OP_WORDS = {"eq": "is", "neq": "is not", "gt": "is above", "gte": "is at least", "lt": "is below", "lte": "is at most",
             "in": "is one of", "not_in": "is none of", "contains": "contains"}


def _value_words(v: Any) -> str:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return fmt_value(v)
    if isinstance(v, list):
        return ", ".join(_value_words(x) for x in v[:6]) + ("…" if len(v) > 6 else "")
    return str(v)


def _iso_date(v: Any) -> date | None:
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def describe_filters(filters: list) -> str:
    """Plain-English version of the filters, shown above the rows so people know what they are looking at."""
    parts, used = [], set()
    for i, f in enumerate(filters):
        if i in used:
            continue
        if f.op == "gte":  # a date window is written as gte + lt on the same column
            j = next((k for k, g in enumerate(filters) if k not in used and k != i and g.column == f.column and g.op == "lt"), None)
            lo, hi = _iso_date(f.value), _iso_date(filters[j].value) if j is not None else None
            if j is not None and lo and hi:
                used.add(j)
                last = hi - timedelta(days=1)
                parts.append(f"{f.column} is {lo.isoformat()}" if last == lo else f"{f.column} is from {lo.isoformat()} to {last.isoformat()}")
                continue
        if f.op in ("eq", "neq") and f.value is None:
            parts.append(f"{f.column} is {'not ' if f.op == 'neq' else ''}blank")
        elif f.op == "between" and isinstance(f.value, list) and len(f.value) == 2:
            parts.append(f"{f.column} is between {_value_words(f.value[0])} and {_value_words(f.value[1])}")
        else:
            parts.append(f"{f.column} {_OP_WORDS.get(f.op, f.op)} {_value_words(f.value)}")
    return " and ".join(parts)


@router.post("/datasets/{dataset_id}/rows")
def rows_view(body: RowsIn, dataset_id: str = Path(pattern=DS_PATTERN)):
    """The actual rows behind a number. Same filter engine as the n8n tools, so what you see is what was counted."""
    with core.open_dataset(dataset_id) as (con, cols):
        limit, offset = core.clamp(body.limit, 1, ROWS_MAX), max(0, core.clamp(body.offset, 0, 10**9))
        names = list(cols)[:MAX_SHOWN_COLUMNS]
        notes = [f"Showing the first {MAX_SHOWN_COLUMNS} of {len(cols)} columns"] if len(cols) > MAX_SHOWN_COLUMNS else []
        sel = ", ".join(q(c) for c in names)
        out_cols = list(names)
        if body.mode == "duplicates":
            everything = ", ".join(q(c) for c in cols)
            copies = "Copies" if "Copies" not in cols else "Number of copies"
            base = f"SELECT {sel}, COUNT(*) OVER (PARTITION BY {everything}) AS _copies FROM t QUALIFY _copies > 1"
            total = run(con, f"SELECT COUNT(*) FROM ({base})")[1][0][0]
            got, rows = run(con, f"{base} ORDER BY {everything} LIMIT {limit} OFFSET {offset}")
            out_cols.append(copies)
            scope, sorted_by = "Rows that appear more than once (exact copies)", None
        else:
            where, params = core.build_where(body.filters, cols)
            order, sorted_by = "", None
            if body.sort_by:
                sc = need_col(body.sort_by, cols)
                direction = "ASC" if body.sort_order == "asc" else "DESC"
                tie = ", ".join(q(c) for c in names if c != sc)
                order = f" ORDER BY {q(sc)} {direction} NULLS LAST" + (f", {tie}" if tie else "")
                sorted_by = f"{sc} ({'lowest' if direction == 'ASC' else 'highest'} first)"
            total = run(con, f"SELECT COUNT(*) FROM t{where}", params)[1][0][0]
            got, rows = run(con, f"SELECT {sel} FROM t{where}{order} LIMIT {limit} OFFSET {offset}", params)
            scope = describe_filters(body.filters) or "All rows"

        def cell(v):
            v = jsonable(v)
            return v[:CELL_LEN] + "…" if isinstance(v, str) and len(v) > CELL_LEN else v

        return {
            "ok": True, "columns": out_cols, "rows": [dict(zip(out_cols, (cell(v) for v in r))) for r in rows],
            "total_matches": total, "offset": offset, "limit": limit, "has_more": offset + len(rows) < total,
            "scope": scope, "sorted_by": sorted_by, "notes": notes,
        }


# ---------- ask: forward to the n8n agent ----------
class AskIn(BaseModel):
    dataset_id: str = Field(pattern=DS_PATTERN)
    question: str = Field(min_length=3, max_length=1000)


async def call_n8n(payload: dict) -> tuple[int, Any]:
    headers = {N8N_AUTH_HEADER: N8N_AUTH_VALUE} if N8N_AUTH_HEADER and N8N_AUTH_VALUE else {}
    async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=5.0)) as client:
        r = await client.post(N8N_URL, json=payload, headers=headers)
    try:
        return r.status_code, r.json()
    except ValueError:
        return r.status_code, None


@router.post("/ask")
async def ask(body: AskIn):
    schema = core.describe_schema(body.dataset_id)  # 404s for an unknown dataset
    payload = {"dataset_id": body.dataset_id, "question": body.question.strip(), "schema": schema}
    try:
        status, data = await call_n8n(payload)
    except httpx.ConnectError:
        raise ToolError("AI_UNAVAILABLE", "Hannah's AI service isn't reachable right now. The quick analysis buttons still work.", 503)
    except httpx.TimeoutException:
        raise ToolError("AI_TIMEOUT", "Hannah took too long to answer. Try a simpler question, or use the quick analysis buttons.", 504)
    except httpx.HTTPError as exc:  # n8n dropped the connection, sent garbage, etc.
        raise ToolError("AI_FAILED", "Hannah's AI ran into a problem answering that. Try again, or use the quick analysis buttons.", 502, detail=type(exc).__name__)
    if status == 404:
        raise ToolError("AI_UNAVAILABLE", "Hannah's AI workflow isn't running. Activate the workflow in n8n and try again.", 503)
    if status >= 400 or not isinstance(data, dict) or data.get("ok") is not True or "status" not in data:
        detail = ""
        if isinstance(data, dict) and isinstance(data.get("error"), dict):
            detail = str(data["error"].get("detail") or data["error"].get("message") or "")[:300]
        raise ToolError("AI_FAILED", "Hannah's AI ran into a problem answering that. Try again, or use the quick analysis buttons.", 502, detail=detail)
    return data


# ---------- delete ----------
@router.delete("/datasets/{dataset_id}")
def delete_dataset(dataset_id: str = Path(pattern=DS_PATTERN)):
    if dataset_id == core.SAMPLE_ID:
        return {"ok": True, "deleted": False, "reason": "The sample dataset is built in."}
    pq = core.DATA_DIR / f"{dataset_id}.parquet"
    if not pq.exists():
        raise ToolError("DATASET_NOT_FOUND", f"Dataset '{dataset_id}' does not exist.", 404)
    pq.unlink(missing_ok=True)
    (core.DATA_DIR / f"{dataset_id}.meta.json").unlink(missing_ok=True)
    return {"ok": True, "deleted": True}
