"""Hannah "found these things" feed: GET /datasets/{id}/insights

Everything here is plain statistics on the full dataset. No AI is involved, so it is instant, free and repeatable.
Each finding is something a careful analyst would flag, written in plain words, with buttons that open the exact
rows or the matching analysis. Hannah never claims a cause: she says what the numbers show and what to check.

Mounted by main.py.
"""
import re
from datetime import timedelta
from typing import Any

import duckdb
from fastapi import APIRouter, Path

import tools_api as core
from hannah_routes import (
    DS_PATTERN, MONEY_WORDS, choose_grain, date_columns, drill_link, eq_filter, fmt_delta, fmt_value, next_period,
    numeric_columns, period_filters, period_label, rows_req, series_for, value_format, why_core,
)
from tools_api import ToolError, q, run

router = APIRouter()

MAX_INSIGHTS = 6
MIN_ROWS_FOR_STATS = 10     # below this, outliers/shares/swings are noise, so Hannah stays quiet
BLANK_PCT = 5.0
OUTLIER_FENCE = 3.0         # far outside the usual range: beyond 3x the middle-50% spread
SWING_LATEST_PCT = 25.0     # latest complete period moved by at least this much
SWING_ANY_PCT = 40.0        # or an earlier period moved by at least this much
MIN_ROWS_PER_PERIOD = 3
SHARE_ONE = 0.40
SHARE_TWO = 0.60
MAX_COLUMNS_CHECKED = 6

CHECKS = ["swings over time", "unusually large or small values", "dependence on a few groups", "duplicate rows", "blank cells"]
PRIORITY = {"swing": 0, "outliers": 1, "concentration": 2, "duplicates": 3, "blanks": 4}


def rows_action(label: str, request: dict) -> dict:
    return {"type": "rows", "label": label, "request": request}


def analyze_action(label: str, request: dict) -> dict:
    return {"type": "analyze", "label": label, "request": request}


def insight(kind: str, key: str, severity: str, title: str, detail: str, actions: list[dict]) -> dict:
    return {"id": f"{kind}:{key}", "kind": kind, "severity": severity, "title": title, "detail": detail, "actions": actions}


def plural(n: int, word: str, many: str | None = None) -> str:
    return f"{n:,} {word if n == 1 else (many or word + 's')}"


ID_NAME = re.compile(r"(^|[_\s-])(id|ref|code|no|num|number|index|key)$|^(id|ref)([_\s-]|$)", re.I)
ID_CAMEL = re.compile(r"[a-z](ID|Id)$")


def column_facts(con, cols: dict, n: int) -> dict[str, dict]:
    """Blank and distinct counts for every column, plus the range of whole-number columns, in one pass."""
    parts = []
    for c, info in cols.items():
        parts += [f"COUNT(*) - COUNT({q(c)})", f"COUNT(DISTINCT {q(c)})"]
        parts += [f"MIN({q(c)})", f"MAX({q(c)})"] if info["dtype"] == "integer" else ["NULL", "NULL"]
    vals = run(con, f"SELECT {', '.join(parts)} FROM t")[1][0]
    return {c: {"nulls": vals[4 * i], "distinct": vals[4 * i + 1], "min": vals[4 * i + 2], "max": vals[4 * i + 3]} for i, c in enumerate(cols)}


def id_like(c: str, cols: dict, facts: dict, n: int) -> bool:
    """Whole numbers that are (nearly) all different AND either named like an ID or a dense 1, 2, 3... run.

    Amounts in whole naira are also mostly different from row to row, so 'all different' alone is not enough."""
    f = facts[c]
    if cols[c]["dtype"] != "integer" or f["distinct"] < 0.95 * max(n, 1):
        return False
    dense = f["min"] is not None and (f["max"] - f["min"] + 1) <= 1.1 * f["distinct"]
    return bool(ID_NAME.search(c) or ID_CAMEL.search(c) or dense)


def primary_metric(con, cols: dict, facts: dict, n: int) -> str | None:
    """The number column most likely to be 'the money': a money-sounding name first, never an ID."""
    nums = [c for c in numeric_columns(cols) if not id_like(c, cols, facts, n)]
    return next((c for c in nums if MONEY_WORDS.search(c)), nums[0] if nums else None)


# ---------- detectors ----------
def find_duplicates(con, cols, facts, n, metric):
    distinct = con.execute("SELECT COUNT(*) FROM (SELECT DISTINCT * FROM t)").fetchone()[0]
    dup = n - distinct
    if not dup:
        return []
    pct = 100 * dup / n
    return [insight(
        "duplicates", "all", "notable" if pct >= 1 else "info",
        plural(dup, "duplicate row"),
        f"{'This row is' if dup == 1 else 'These rows are'} an exact copy of another row ({pct:.1f}% of the file). Copies can make totals too high "
        "if something was entered twice. If the same thing really happened twice they may be fine, so have a look.",
        [rows_action("See the duplicated rows", rows_req(mode="duplicates"))],
    )]


def find_blanks(con, cols, facts, n, metric):
    out = []
    flagged = sorted(
        ((c, f["nulls"]) for c, f in facts.items() if f["nulls"] and 100 * f["nulls"] / n >= BLANK_PCT),
        key=lambda x: -x[1],
    )[:2]
    for c, nulls in flagged:
        pct = 100 * nulls / n
        everything = nulls == n
        out.append(insight(
            "blanks", c, "notable" if pct >= 50 else "info",
            f"“{c}” is empty in every row" if everything else f"“{c}” is blank in {pct:.0f}% of rows",
            f"{nulls:,} of {n:,} rows have no value here, so any total or average of “{c}” leaves them out.",
            [rows_action("See the blank rows", rows_req([{"column": c, "op": "eq", "value": None}]))],
        ))
    return out


def find_outliers(con, cols, facts, n, metric):
    if n < MIN_ROWS_FOR_STATS:
        return []
    found = []
    nums = [c for c in numeric_columns(cols) if not id_like(c, cols, facts, n) and facts[c]["distinct"] > 5][:MAX_COLUMNS_CHECKED]
    for c in nums:
        q1, q3, lo_v, hi_v = run(con, f"SELECT quantile_cont({q(c)}, 0.25), quantile_cont({q(c)}, 0.75), MIN({q(c)}), MAX({q(c)}) FROM t")[1][0]
        if q1 is None or q3 is None or q3 <= q1:
            continue
        spread = q3 - q1
        upper, lower = q3 + OUTLIER_FENCE * spread, q1 - OUTLIER_FENCE * spread
        # Skewed data (a few big customers, many small) always leaves a tail past the fence. Only call a value unusual
        # when it is also at least double the biggest ordinary value, i.e. there is a real gap, not just a long tail.
        ordinary_hi, ordinary_lo = run(con, f"SELECT MAX({q(c)}) FILTER (WHERE {q(c)} <= ?), MIN({q(c)}) FILTER (WHERE {q(c)} >= ?) FROM t", [upper, lower])[1][0]
        if ordinary_hi is None or ordinary_lo is None:
            continue
        upper = max(upper, ordinary_hi + abs(ordinary_hi))
        lower = min(lower, ordinary_lo - abs(ordinary_lo))
        above, below = run(con, f"SELECT COUNT(*) FILTER (WHERE {q(c)} > ?), COUNT(*) FILTER (WHERE {q(c)} < ?) FROM t", [upper, lower])[1][0]
        k = above + below
        if not k or k > 0.05 * n:
            continue
        fmt = value_format(c)
        high = above >= below
        extreme = hi_v if high else lo_v
        side = "large" if above and not below else "small" if below and not above else "large or small"
        count = above if high else below
        shown_note = "" if not (above and below) else f" ({above:,} above, {below:,} below; the rows shown are the {'large' if high else 'small'} ones)"
        found.append((extreme / q3 if (high and q3) else 1.0, insight(
            "outliers", c, "notable",
            f"{plural(k, 'unusually ' + side + ' value')} in “{c}”",
            f"“{c}” is usually between {fmt_value(q1, fmt)} and {fmt_value(q3, fmt)}, but {plural(k, 'row is', 'rows are')} far outside that, "
            f"up to {fmt_value(extreme, fmt)}{shown_note}. It could be a genuinely big one or a typing mistake, so it is worth checking.",
            [rows_action(f"See the {plural(count, 'row')}", rows_req(
                [{"column": c, "op": "gt" if high else "lt", "value": upper if high else lower}], c, "desc" if high else "asc"))],
        )))
    found.sort(key=lambda x: -x[0])
    return [i for _, i in found[:2]]


def find_concentration(con, cols, facts, n, metric):
    if n < MIN_ROWS_FOR_STATS or not metric:
        return []
    total, lowest = run(con, f"SELECT SUM({q(metric)}), MIN({q(metric)}) FROM t")[1][0]
    if not total or total <= 0 or (lowest is not None and lowest < 0):
        return []  # shares only make sense for amounts that are never negative
    fmt = value_format(metric)
    best_one, best_two = None, None
    groups = [c for c, i in cols.items() if i["dtype"] == "string" and 4 <= facts[c]["distinct"] < n][:MAX_COLUMNS_CHECKED]
    for c in groups:
        _, top = run(
            con,
            f"SELECT CAST({q(c)} AS VARCHAR), SUM({q(metric)}) AS v FROM t WHERE {q(c)} IS NOT NULL GROUP BY 1 ORDER BY v DESC, 1 LIMIT 2",
        )
        if len(top) < 2:
            continue
        s1, s2 = top[0][1] / total, (top[0][1] + top[1][1]) / total
        if s1 >= SHARE_ONE and (best_one is None or s1 > best_one[0]):
            best_one = (s1, c, top)
        if s2 >= SHARE_TWO and facts[c]["distinct"] >= 5 and (best_two is None or s2 > best_two[0]):
            best_two = (s2, c, top)

    def compare(c):
        return analyze_action(f"Compare all {c} values", {"action": "compare_groups", "column": metric, "by": c})

    if best_one:
        s1, c, top = best_one
        label = top[0][0]
        return [insight(
            "concentration", c, "notable" if s1 >= 0.5 else "info",
            f"{label} makes up {round(100 * s1)}% of all {metric}",
            f"Out of {facts[c]['distinct']:,} different {c} values, {label} accounts for {fmt_value(top[0][1], fmt)} of the "
            f"{fmt_value(total, fmt)} total. Results depend heavily on this one, so losing it would change the picture a lot.",
            [rows_action(f"See the {label} rows", rows_req([eq_filter(c, label)], metric, "desc")), compare(c)],
        )]
    if best_two:
        s2, c, top = best_two
        a, b = top[0][0], top[1][0]
        return [insight(
            "concentration", c, "notable" if s2 >= 0.75 else "info",
            f"Two {c} values make up {round(100 * s2)}% of all {metric}",
            f"{a} ({fmt_value(top[0][1], fmt)}) and {b} ({fmt_value(top[1][1], fmt)}) together account for most of the "
            f"{fmt_value(total, fmt)} total, out of {facts[c]['distinct']:,} different {c} values.",
            [rows_action(f"See the {a} rows", rows_req([eq_filter(c, a)], metric, "desc")), compare(c)],
        )]
    return []


def rows_in_window(con, d, start, end) -> int:
    cd = f"CAST({q(d)} AS DATE)"
    return run(con, f"SELECT COUNT(*) FROM t WHERE {q(d)} IS NOT NULL AND {cd} >= ? AND {cd} < ?", [start, end])[1][0][0]


def find_swing(con, cols, facts, n, metric):
    dates = date_columns(cols)
    if n < MIN_ROWS_FOR_STATS or not metric or not dates:
        return []
    d = dates[0]
    total, lowest = run(con, f"SELECT SUM({q(metric)}), MIN({q(metric)}) FROM t")[1][0]
    if not total or (lowest is not None and lowest < 0):
        return []
    lo, hi, with_dates = run(con, f"SELECT CAST(MIN({q(d)}) AS DATE), CAST(MAX({q(d)}) AS DATE), COUNT({q(d)}) FROM t")[1][0]
    if not with_dates:
        return []
    chosen, _ = choose_grain((hi - lo).days + 1, None)
    series = series_for(con, d, metric, chosen)
    if len(series) < 3:
        return []
    incomplete = next_period(series[-1][0], chosen) - timedelta(days=1) > hi
    usable = series[:-1] if incomplete else series
    if len(usable) < 2:
        return []

    def change(i):  # change from usable[i-1] to usable[i], or None when it can't be judged fairly
        (pa, va), (pb, vb) = usable[i - 1], usable[i]
        if va <= 0 or rows_in_window(con, d, pa, next_period(pa, chosen)) < MIN_ROWS_PER_PERIOD \
                or rows_in_window(con, d, pb, next_period(pb, chosen)) < MIN_ROWS_PER_PERIOD:
            return None
        return 100 * (vb - va) / va

    pick = None
    latest = change(len(usable) - 1)
    if latest is not None and abs(latest) >= SWING_LATEST_PCT:
        pick = (len(usable) - 1, latest)
    else:
        swings = [(i, c) for i in range(1, len(usable)) if (c := change(i)) is not None and abs(c) >= SWING_ANY_PCT]
        if swings:
            pick = max(swings, key=lambda x: abs(x[1]))
    if not pick:
        return []
    i, pct = pick
    (pa, va), (pb, vb) = usable[i - 1], usable[i]
    fmt, A, B = value_format(metric), period_label(pa, chosen), period_label(pb, chosen)
    detail = f"Total {metric} went from {fmt_value(va, fmt)} in {A} to {fmt_value(vb, fmt)} in {B}."
    try:
        w = why_core(con, cols, metric, d, chosen, pa.isoformat(), pb.isoformat(), None)
        lead = next((g for g in w["groups"] if g["delta"] * (1 if w["delta"] > 0 else -1) > 0), None)
        if lead and w["delta"]:
            detail += (f" Most of the change came from {lead['label']} ({fmt_delta(lead['delta'], fmt)}, "
                       f"{round(100 * lead['delta'] / w['delta'])}% of it), split by {w['dimension']}.")
    except (ToolError, duckdb.Error):
        pass
    if incomplete:
        detail += f" ({period_label(series[-1][0], chosen)} is still in progress, so it was left out of this comparison.)"
    why_request = {"action": "why_changed", "column": metric, "by": d, "grain": chosen, "period_a": pa.isoformat(), "period_b": pb.isoformat()}
    return [insight(
        "swing", f"{metric}:{pb.isoformat()}", "notable",
        f"{metric[:1].upper() + metric[1:]} {'rose' if pct > 0 else 'fell'} {abs(round(pct))}% in {B} compared with {A}", detail,
        [analyze_action("Why did it change?", why_request),
         analyze_action("See the trend", {"action": "trend", "column": metric, "by": d}),
         rows_action(f"See the {B} rows", rows_req(period_filters(d, pb, next_period(pb, chosen)), metric, "desc"))],
    )]


DETECTORS = [find_swing, find_outliers, find_concentration, find_duplicates, find_blanks]


@router.get("/datasets/{dataset_id}/insights")
def insights(dataset_id: str = Path(pattern=DS_PATTERN)):
    with core.open_dataset(dataset_id) as (con, cols):
        n = con.execute("SELECT COUNT(*) FROM t").fetchone()[0]
        facts = column_facts(con, cols, n)
        metric = primary_metric(con, cols, facts, n)
        found: list[dict[str, Any]] = []
        for detector in DETECTORS:
            try:
                found += detector(con, cols, facts, n, metric)
            except (ToolError, duckdb.Error):
                continue  # one failed check must never hide the others
        found.sort(key=lambda i: (0 if i["severity"] == "notable" else 1, PRIORITY[i["kind"]]))
        found = found[:MAX_INSIGHTS]
        k = len(found)
        summary = (f"Hannah found {plural(k, 'thing')} worth a look" if k
                   else f"Hannah checked {len(CHECKS)} things and found nothing unusual")
        return {"ok": True, "dataset_id": dataset_id, "row_count": n, "summary": summary, "insights": found, "checked": CHECKS}
