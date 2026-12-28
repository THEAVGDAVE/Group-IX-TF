import csv
import json
import math
import os
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timezone
from datetime import time as dt_time
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import duckdb
from fastapi import Depends, FastAPI, File, Header, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator

DATA_DIR = Path(os.getenv("HANNAH_DATA_DIR", "./data"))
API_KEY = os.getenv("HANNAH_TOOL_API_KEY")  # unset = auth disabled (local dev only)
MAX_TOOL_CALLS = int(os.getenv("HANNAH_MAX_TOOL_CALLS", "4"))
MAX_UPLOAD_BYTES = int(os.getenv("HANNAH_MAX_UPLOAD_MB", "100")) * 1024 * 1024
MAX_AGG_ROWS = 50
MAX_FILTER_ROWS = 20
MAX_IN_VALUES = 200
TOP_VALUES = 20
STR_LEN = 60

CORS_ORIGINS = [
    o.strip()
    for o in os.getenv(
        "HANNAH_CORS_ORIGINS",
        "http://localhost:5173,http://127.0.0.1:5173,http://localhost:4173,http://127.0.0.1:4173",
    ).split(",")
    if o.strip()
]

app = FastAPI(title="Hannah AI")
app.add_middleware(CORSMiddleware, allow_origins=CORS_ORIGINS, allow_methods=["*"], allow_headers=["*"])


# ---------- errors (every failure is {"ok": false, "error": {...}}) ----------
class ToolError(Exception):
    def __init__(self, code: str, message: str, status: int = 400, **extra: Any):
        self.code, self.message, self.status, self.extra = code, message, status, extra


@app.exception_handler(ToolError)
async def _tool_error(_, e: ToolError):
    return JSONResponse(
        status_code=e.status,
        content={"ok": False, "error": {"code": e.code, "message": e.message, **e.extra}},
    )


@app.exception_handler(RequestValidationError)
async def _validation_error(_, e: RequestValidationError):
    first = e.errors()[0] if e.errors() else {}
    where = ".".join(str(p) for p in first.get("loc", []) if p != "body")
    return JSONResponse(
        status_code=422,
        content={"ok": False, "error": {"code": "INVALID_ARGUMENTS", "message": f"{where}: {first.get('msg', 'invalid')}"}},
    )


# ---------- auth + per-request tool budget ----------
def auth(x_api_key: str | None = Header(default=None)):
    if API_KEY and x_api_key != API_KEY:
        raise ToolError("UNAUTHORIZED", "Missing or invalid API key.", 401)


_budget: dict[str, tuple[int, float]] = {}
_budget_lock = threading.Lock()


def tool_budget(x_request_id: str | None = Header(default=None)):
    """Hard cap on tool calls per n8n execution (X-Request-Id). The agent's own limit is only soft."""
    if not x_request_id:
        return
    now = time.time()
    with _budget_lock:
        for k in [k for k, (_, t) in _budget.items() if now - t > 600]:
            del _budget[k]
        n, _ = _budget.get(x_request_id, (0, now))
        if n >= MAX_TOOL_CALLS:
            raise ToolError(
                "TOOL_BUDGET_EXCEEDED",
                f"Tool call limit of {MAX_TOOL_CALLS} reached for this question. Answer with what you have.",
                429,
            )
        _budget[x_request_id] = (n + 1, now)


# ---------- dataset helpers ----------
def dtype_of(t: str) -> str:
    t = t.upper()
    if t == "BOOLEAN":
        return "boolean"
    if t == "DATE":
        return "date"
    if t.startswith("TIMESTAMP"):
        return "datetime"
    if t.startswith(("TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT", "UTINYINT", "USMALLINT", "UINTEGER", "UBIGINT")):
        return "integer"
    if t.startswith(("DOUBLE", "FLOAT", "REAL", "DECIMAL")):
        return "number"
    return "string"


def jsonable(v: Any) -> Any:
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, float):
        return None if math.isnan(v) or math.isinf(v) else round(v, 6)
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    if isinstance(v, (bytes, bytearray)):
        return v.decode("utf-8", "replace")[:STR_LEN]
    if isinstance(v, (list, dict, tuple, set)):
        return str(v)[:STR_LEN]
    return v


def q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def lit(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


@contextmanager
def open_dataset(dataset_id: str):
    path = DATA_DIR / f"{dataset_id}.parquet"
    # TODO(auth): verify the caller owns dataset_id before opening it.
    if dataset_id == SAMPLE_ID and not path.exists():
        ensure_sample()
    if not path.exists():
        raise ToolError("DATASET_NOT_FOUND", f"Dataset '{dataset_id}' does not exist.", 404)
    con = duckdb.connect(":memory:")
    try:
        con.execute(f"CREATE VIEW t AS SELECT * FROM read_parquet({lit(str(path))})")
        cols = {r[0]: {"type": r[1], "dtype": dtype_of(r[1])} for r in con.execute("DESCRIBE t").fetchall()}
        yield con, cols
    finally:
        con.close()


def need_col(name: str, cols: dict) -> str:
    if name in cols:
        return name
    extra: dict[str, Any] = {"valid_columns": list(cols)}
    match = {c.lower(): c for c in cols}.get(str(name).lower())
    if match:
        extra["did_you_mean"] = match
    raise ToolError("UNKNOWN_COLUMN", f"Column '{name}' not found.", 400, **extra)


def run(con, sql: str, params: list | None = None):
    try:
        cur = con.execute(sql, params or [])
        return [d[0] for d in cur.description], cur.fetchall()
    except duckdb.Error as e:
        raise ToolError("QUERY_FAILED", "The query could not run: " + str(e).splitlines()[0][:200], 400)


def rows_as_dicts(names, rows):
    return [{n: jsonable(v) for n, v in zip(names, r)} for r in rows]


# ---------- filters ----------
class Filter(BaseModel):
    column: str
    op: Literal["eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains", "between"]
    value: Any = None


def _as_list(v):
    if v is None or v == "":
        return []
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            raise ValueError("must be a JSON array")
    return v


_SYM = {"eq": "=", "neq": "<>", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}


def build_where(filters: list[Filter], cols: dict) -> tuple[str, list]:
    parts: list[str] = []
    params: list[Any] = []
    for f in filters:
        c = need_col(f.column, cols)
        ident, t, v = q(c), cols[c]["type"], f.value
        cast = f"CAST(? AS {t})"
        if f.op in ("eq", "neq") and v is None:
            parts.append(f"{ident} IS {'NOT ' if f.op == 'neq' else ''}NULL")
        elif f.op in _SYM:
            if isinstance(v, (list, dict)):
                raise ToolError("INVALID_FILTER", f"op '{f.op}' on '{c}' needs a single value.")
            parts.append(f"{ident} {_SYM[f.op]} {cast}")
            params.append(v)
        elif f.op in ("in", "not_in"):
            if not isinstance(v, list) or not v or len(v) > MAX_IN_VALUES:
                raise ToolError("INVALID_FILTER", f"op '{f.op}' on '{c}' needs a non-empty array (max {MAX_IN_VALUES}).")
            parts.append(f"{ident} {'NOT ' if f.op == 'not_in' else ''}IN ({', '.join([cast] * len(v))})")
            params.extend(v)
        elif f.op == "between":
            if not isinstance(v, list) or len(v) != 2:
                raise ToolError("INVALID_FILTER", f"op 'between' on '{c}' needs [low, high].")
            parts.append(f"{ident} BETWEEN {cast} AND {cast}")
            params.extend(v)
        else:  # contains
            if not isinstance(v, str):
                raise ToolError("INVALID_FILTER", f"op 'contains' on '{c}' needs a text value.")
            esc = v.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            parts.append(f"CAST({ident} AS VARCHAR) ILIKE ? ESCAPE '\\'")
            params.append(f"%{esc}%")
    return (" WHERE " + " AND ".join(parts)) if parts else "", params


def clamp(n: Any, lo: int, hi: int) -> int:
    try:
        return max(lo, min(int(n), hi))
    except (TypeError, ValueError):
        return lo


DatasetId = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")


# ---------- datasets: ingest, sample data, /upload ----------
SAMPLE_ID = "ds_sample"
SAMPLE_NAME = "Sample sales dataset"
SAMPLE_CSV = """Product,Region,Sales,Profit,Orders
Laptop,Lagos,1250000,310000,18
Phone,Abuja,940000,225000,31
Tablet,Lagos,520000,142000,14
Laptop,Ibadan,870000,205000,12
Phone,Lagos,1120000,286000,27
Headphones,Abuja,360000,98000,22
Tablet,Ibadan,430000,116000,11
Headphones,Lagos,290000,76000,19
"""
# A whole text column like "₦1,250,000" or "1,250.50" is converted to a real number column.
NUMERIC_TEXT = r"^[-+]?[₦$£€]?[-+]?(\d{1,3}(,\d{3})+|\d+)(\.\d+)?$"
NULL_TOKENS = "['', 'NA', 'N/A', 'null', 'NULL']"


def write_meta(dataset_id: str, file_name: str, size_bytes: int) -> None:
    meta = {"file_name": file_name, "size_bytes": size_bytes, "uploaded_at": datetime.now(timezone.utc).isoformat()}
    (DATA_DIR / f"{dataset_id}.meta.json").write_text(json.dumps(meta), encoding="utf-8")


def read_meta(dataset_id: str) -> dict:
    if dataset_id == SAMPLE_ID:
        return {"file_name": SAMPLE_NAME}
    try:
        return json.loads((DATA_DIR / f"{dataset_id}.meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"file_name": dataset_id}


def xlsx_to_csv(src: Path, dst: Path) -> None:
    """First sheet of an .xlsx to a temporary CSV, streamed so big sheets stay light on memory."""
    try:
        from openpyxl import load_workbook
    except ImportError:
        raise ToolError("XLSX_UNSUPPORTED", "Excel support needs the openpyxl package: pip install openpyxl", 500)
    try:
        src_file = src.open("rb")  # a file object, because openpyxl refuses paths that do not end in .xlsx
        wb = load_workbook(src_file, read_only=True, data_only=True)
        try:
            with dst.open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                for row in wb.worksheets[0].iter_rows(values_only=True):
                    if row is None or all(v is None or v == "" for v in row):
                        continue
                    out = []
                    for v in row:
                        if isinstance(v, datetime):
                            v = v.date().isoformat() if v.time() == dt_time(0) else v.isoformat(sep=" ")
                        elif isinstance(v, date):
                            v = v.isoformat()
                        out.append("" if v is None else v)
                    w.writerow(out)
        finally:
            wb.close()
            src_file.close()
    except ToolError:
        raise
    except Exception:
        raise ToolError("UNREADABLE_FILE", "Could not read this Excel file. Check that it is a valid .xlsx file.", 400)


def ingest_csv(csv_path: Path, pq_path: Path) -> None:
    """CSV to Parquet. Text columns that are really numbers become numbers; other text is trimmed."""
    tmp_pq = pq_path.with_name(pq_path.name + ".tmp")
    con = duckdb.connect(":memory:")
    try:
        try:
            con.execute(
                f"CREATE TABLE raw AS SELECT * FROM read_csv({lit(str(csv_path))}, header=true, "
                f"sample_size=-1, null_padding=true, nullstr={NULL_TOKENS})"
            )
        except duckdb.Error as e:
            raise ToolError("UNREADABLE_FILE", "Could not read this file as a spreadsheet: " + str(e).splitlines()[0][:200], 400)
        cols = con.execute("DESCRIBE raw").fetchall()
        if not cols or con.execute("SELECT COUNT(*) FROM raw").fetchone()[0] == 0:
            raise ToolError("EMPTY_DATASET", "The file has no data rows.", 400)
        text_cols = [r[0] for r in cols if r[1].upper() == "VARCHAR"]
        numeric_like: set[str] = set()
        if text_cols:
            checks = ", ".join(
                f"COUNT(*) FILTER (WHERE trim({q(n)}) <> '') AS ne{i}, "
                f"COUNT(*) FILTER (WHERE regexp_full_match(trim({q(n)}), {lit(NUMERIC_TEXT)})) AS ok{i}"
                for i, n in enumerate(text_cols)
            )
            row = con.execute(f"SELECT {checks} FROM raw").fetchone()
            for i, n in enumerate(text_cols):
                if row[2 * i] > 0 and row[2 * i] == row[2 * i + 1]:
                    numeric_like.add(n)
        parts = []
        for name, typ, *_ in cols:
            if name in numeric_like:
                parts.append(f"TRY_CAST(replace(regexp_replace(trim({q(name)}), '[₦$£€]', '', 'g'), ',', '') AS DOUBLE) AS {q(name)}")
            elif typ.upper() == "VARCHAR":
                parts.append(f"NULLIF(trim({q(name)}), '') AS {q(name)}")
            else:
                parts.append(q(name))
        try:
            con.execute(f"COPY (SELECT {', '.join(parts)} FROM raw) TO {lit(str(tmp_pq))} (FORMAT PARQUET)")
            os.replace(tmp_pq, pq_path)
        except duckdb.Error as e:
            raise ToolError("UNREADABLE_FILE", "Could not store this file: " + str(e).splitlines()[0][:200], 400)
    finally:
        con.close()
        tmp_pq.unlink(missing_ok=True)


_sample_lock = threading.Lock()


def ensure_sample() -> None:
    """The built-in sample dataset (same rows as the front end's demo data), created on first use.

    The web app asks for several things about it at once on first load, so creation is serialised."""
    pq = DATA_DIR / f"{SAMPLE_ID}.parquet"
    if pq.exists():
        return
    with _sample_lock:
        if pq.exists():  # another request finished it while we waited
            return
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = DATA_DIR / f"{SAMPLE_ID}.csv.tmp"
        try:
            tmp.write_text(SAMPLE_CSV, encoding="utf-8")
            ingest_csv(tmp, pq)
        finally:
            tmp.unlink(missing_ok=True)
        write_meta(SAMPLE_ID, SAMPLE_NAME, len(SAMPLE_CSV))


def describe_schema(dataset_id: str) -> dict:
    with open_dataset(dataset_id) as (con, cols):
        row_count = con.execute("SELECT COUNT(*) FROM t").fetchone()[0]
        names, rows = run(con, "SELECT * FROM t LIMIT 5")
        return {
            "row_count": row_count,
            "columns": [{"name": n, "dtype": c["dtype"]} for n, c in cols.items()],
            "samples": [{k: (v[:STR_LEN] if isinstance(v, str) else v) for k, v in r.items()} for r in rows_as_dicts(names, rows)],
        }


@app.post("/upload")
def upload(file: UploadFile = File(...), _=Depends(auth)):
    name = Path(file.filename or "").name
    ext = Path(name).suffix.lower()
    if ext not in (".csv", ".xlsx"):
        raise ToolError("UNSUPPORTED_FILE", "Only .csv and .xlsx files are supported.", 400)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    dataset_id = "ds_" + uuid.uuid4().hex[:12]
    raw_path = DATA_DIR / f"{dataset_id}.upload.tmp"
    csv_path = DATA_DIR / f"{dataset_id}.csv.tmp"
    pq_path = DATA_DIR / f"{dataset_id}.parquet"
    size = 0
    try:
        with raw_path.open("wb") as out:
            while chunk := file.file.read(1 << 20):
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    raise ToolError("FILE_TOO_LARGE", f"File exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.", 413)
                out.write(chunk)
        source = raw_path
        if ext == ".xlsx":
            xlsx_to_csv(raw_path, csv_path)
            source = csv_path
        ingest_csv(source, pq_path)
        write_meta(dataset_id, name[:200], size)
    except BaseException:
        pq_path.unlink(missing_ok=True)
        raise
    finally:
        raw_path.unlink(missing_ok=True)
        csv_path.unlink(missing_ok=True)
    return {"ok": True, "dataset_id": dataset_id, "file_name": name, "schema": describe_schema(dataset_id)}


# ---------- tool: inspect_dataset ----------
class InspectIn(BaseModel):
    dataset_id: str = DatasetId
    columns: list[str] = []

    _c = field_validator("columns", mode="before")(_as_list)


@app.post("/tools/inspect_dataset", dependencies=[Depends(auth), Depends(tool_budget)])
def inspect_dataset(body: InspectIn):
    with open_dataset(body.dataset_id) as (con, cols):
        wanted = [need_col(c, cols) for c in body.columns] or list(cols)
        row_count = con.execute("SELECT COUNT(*) FROM t").fetchone()[0]
        out = []
        for name in wanted:
            ident, info = q(name), cols[name]
            _, r = run(con, f"SELECT COUNT(*) - COUNT({ident}), COUNT(DISTINCT {ident}), MIN({ident}), MAX({ident}) FROM t")
            nulls, distinct, mn, mx = r[0]
            item = {"name": name, "dtype": info["dtype"], "null_count": nulls, "distinct_count": distinct}
            if info["dtype"] != "string":
                item.update(min=jsonable(mn), max=jsonable(mx))
            else:
                _, tv = run(
                    con,
                    f"SELECT {ident}, COUNT(*) c FROM t WHERE {ident} IS NOT NULL GROUP BY 1 ORDER BY c DESC, 1 LIMIT {TOP_VALUES}",
                )
                item["top_values"] = [str(v[0])[:STR_LEN] for v in tv]
                item["top_values_truncated"] = distinct > TOP_VALUES
            out.append(item)
        return {"ok": True, "dataset_id": body.dataset_id, "row_count": row_count, "columns": out}


# ---------- tool: aggregate_metric ----------
class AggIn(BaseModel):
    dataset_id: str = DatasetId
    metric_column: str
    aggregation: Literal["sum", "avg", "min", "max", "median", "count", "count_distinct"]
    group_by: list[str] = []
    filters: list[Filter] = []
    sort_order: Literal["asc", "desc"] = "desc"
    limit: int = 10

    _g = field_validator("group_by", "filters", mode="before")(_as_list)


@app.post("/tools/aggregate_metric", dependencies=[Depends(auth), Depends(tool_budget)])
def aggregate_metric(body: AggIn):
    with open_dataset(body.dataset_id) as (con, cols):
        groups = [need_col(g, cols) for g in body.group_by]
        agg = body.aggregation
        if body.metric_column == "*":
            if agg != "count":
                raise ToolError("INVALID_ARGUMENTS", "metric_column '*' is only valid with aggregation 'count'.")
            expr, alias = "COUNT(*)", "row_count"
        else:
            m = need_col(body.metric_column, cols)
            if agg in ("sum", "avg", "median") and cols[m]["dtype"] not in ("integer", "number"):
                numeric = [c for c, i in cols.items() if i["dtype"] in ("integer", "number")]
                raise ToolError("NOT_NUMERIC", f"'{m}' is {cols[m]['dtype']}; '{agg}' needs a numeric column.", 400, numeric_columns=numeric)
            fn = "COUNT(DISTINCT {})" if agg == "count_distinct" else agg.upper() + "({})"
            expr, alias = fn.format(q(m)), f"{agg}_{m}"
        if alias in cols:
            alias += "_value"
        where, params = build_where(body.filters, cols)
        limit = clamp(body.limit, 1, MAX_AGG_ROWS)
        select = ", ".join([q(g) for g in groups] + [f"{expr} AS {q(alias)}"])
        group_sql = f" GROUP BY {', '.join(q(g) for g in groups)}" if groups else ""
        order = f" ORDER BY {q(alias)} {body.sort_order.upper()} NULLS LAST" + "".join(f", {q(g)}" for g in groups)
        names, rows = run(con, f"SELECT {select} FROM t{where}{group_sql}{order} LIMIT {limit + 1}", params)
        truncated = len(rows) > limit
        return {
            "ok": True,
            "columns": names,
            "rows": rows_as_dicts(names, rows[:limit]),
            "row_count": min(len(rows), limit),
            "truncated": truncated,
            "limit_applied": limit,
        }


# ---------- tool: filter_and_rank ----------
class FilterRankIn(BaseModel):
    dataset_id: str = DatasetId
    filters: list[Filter] = []
    sort_by: str
    sort_order: Literal["asc", "desc"] = "desc"
    limit: int = 5
    select_columns: list[str] = []

    _l = field_validator("filters", "select_columns", mode="before")(_as_list)


@app.post("/tools/filter_and_rank", dependencies=[Depends(auth), Depends(tool_budget)])
def filter_and_rank(body: FilterRankIn):
    with open_dataset(body.dataset_id) as (con, cols):
        sort_col = need_col(body.sort_by, cols)
        picked = [need_col(c, cols) for c in body.select_columns] or list(cols)
        where, params = build_where(body.filters, cols)
        limit = clamp(body.limit, 1, MAX_FILTER_ROWS)
        total = run(con, f"SELECT COUNT(*) FROM t{where}", params)[1][0][0]
        names, rows = run(
            con,
            f"SELECT {', '.join(q(c) for c in picked)} FROM t{where} "
            f"ORDER BY {q(sort_col)} {body.sort_order.upper()} NULLS LAST LIMIT {limit}",
            params,
        )
        return {
            "ok": True,
            "columns": names,
            "rows": rows_as_dicts(names, rows),
            "row_count": len(rows),
            "total_matches": total,
            "truncated": total > len(rows),
            "limit_applied": limit,
        }


@app.get("/health")
def health():
    return {"ok": True}
