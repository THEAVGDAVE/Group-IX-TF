# Hannah AI backend (run on your laptop)

```
pip install -r requirements.txt
uvicorn main:app --reload --host 0.0.0.0 --port 8000
python -m pytest -q          # 76 tests, optional
```

`main.py` = the n8n tool endpoints (`tools_api.py`) + the endpoints the web app uses (`hannah_routes.py`).
Uploaded files are stored under `./data` (set `HANNAH_DATA_DIR` to move it). The sample dataset appears automatically.

| Endpoint | Used by | What it does |
|---|---|---|
| `GET /health` | web app | is the server up |
| `POST /upload` | web app | CSV/XLSX in, `dataset_id` + schema out |
| `GET /datasets/{id}/profile` | web app | column types, blanks, distinct counts |
| `GET /datasets/{id}/insights` | web app | "Hannah found N things": swings over time, unusual values, dependence on a few groups, duplicates, blanks. Plain statistics, no AI |
| `POST /datasets/{id}/analyze` | web app | quick buttons: `highest, lowest, average, compare_groups, trend, why_changed, health_check` (+`top_categories`) |
| `GET /datasets/{id}/periods?by=col` | web app | months/weeks/etc. in a date column, for "Why it changed" |
| `GET /datasets/{id}/profit` | web app | profit for the Overview card: read from a profit column, or calculated (Sales − Cost, or (unit price − unit cost) × quantity); `ambiguous`/`not_available` instead of guessing |
| `POST /datasets/{id}/rows` | web app | the exact rows behind a number (filters + sort + paging, or `mode: "duplicates"`) |
| `POST /ask` | web app | forwards the question + schema (never rows) to n8n and returns the answer |
| `DELETE /datasets/{id}` | web app | remove an upload |
| `POST /tools/*` | n8n | `inspect_dataset`, `aggregate_metric`, `filter_and_rank` |

Files: `tools_api.py` (core + n8n tools), `hannah_routes.py` (what the app calls), `hannah_insights.py` (the insights feed), `main.py` (mounts them all).

Every analysis result carries `drill` links (a request you can POST to `/rows` unchanged), so any number can be traced to its rows.

Environment (all optional): `N8N_WEBHOOK_URL` (default `http://localhost:5678/webhook/hannah-ask`), `N8N_WEBHOOK_AUTH_HEADER` / `N8N_WEBHOOK_AUTH_VALUE`, `HANNAH_CURRENCY_SYMBOL` (default ₦), `HANNAH_CORS_ORIGINS`, `HANNAH_TOOL_API_KEY`.

---

# Hannah AI: n8n `/ask` orchestrator (MVP)

Import `hannah_ai_ask_workflow.json` into n8n (Workflows > Import from file).

## Flow

```
POST /ask (webhook, header auth)
  -> Config (set backend URL + limits)
  -> Validate & Sanitize Input (code)
  -> Input Valid?
       no  -> Build Validation Error (400) ----------------------+
       yes -> Hannah Agent (LLM + 3 HTTP tools, max 4 iterations) |
                 ok    -> Format Response (200)  -----------------+-> Respond to Webhook
                 error -> Build Agent Error (200 limit / 500) ----+
```

## Setup placeholders

| Placeholder | Where |
|---|---|
| `BACKEND_TOOL_BASE_URL` | `Config` node, field `backend_tool_base_url` (default `http://host.docker.internal:8000`; use your tunnel URL when n8n is remote). No trailing slash. |
| `YOUR_LLM_CREDENTIAL` | Anthropic Chat Model node. Swap in OpenAI etc. if preferred; reconnect to the agent's model input. |
| `YOUR_BACKEND_TOOL_AUTH_CREDENTIAL` | Header Auth credential on the 3 tool nodes. Set Authentication to None on them if your backend is open. |
| `YOUR_WEBHOOK_AUTH_CREDENTIAL` | Header Auth credential on the webhook. Set Authentication to None for local tests. |

Keep the tool node names exactly `inspect_dataset`, `aggregate_metric`, `filter_and_rank`: the node name is the tool name the model sees, and the formatter reads it from the agent's intermediate steps.

## Contract: `POST /ask` (backend layer -> n8n)

Request:

```json
{
  "dataset_id": "ds_12345",
  "question": "Which category brought in the highest total revenue, and what are the top 5 rows in that category?",
  "schema": {
    "row_count": 50000,
    "columns": [{ "name": "category", "dtype": "string" }],
    "samples": [{ "category": "Electronics", "revenue": 45000, "order_date": "2026-01-12" }]
  }
}
```

Sanitizing: question capped at 1000 chars; at most 100 columns; dtype one of `string|number|integer|date|datetime|boolean` else `unknown`; at most 5 sample rows, keys not in `columns` dropped, strings truncated to 60 chars, nested values masked. Nothing else reaches the LLM.

Response (always this shape):

```json
{
  "ok": true,
  "dataset_id": "ds_12345",
  "request_id": "<n8n execution id>",
  "status": "answered | partial | needs_clarification | cannot_answer",
  "answer": "Plain-language answer.",
  "assumptions": ["..."],
  "missing": [{ "type": "column | ambiguity | tool_error | out_of_scope | tool_limit", "detail": "..." }],
  "evidence": [
    { "tool": "filter_and_rank", "columns": ["..."], "rows": [{}], "total_rows": 123, "truncated": false }
  ],
  "tool_calls": [{ "tool": "aggregate_metric", "input": {}, "ok": true, "error": null }],
  "meta": { "tool_call_count": 2, "max_tool_calls": 4, "warnings": [] }
}
```

- `evidence` is copied from tool results by code, not written by the LLM, so the table the user sees is exact.
- HTTP 200 with `ok: true` covers every answer, including `cannot_answer` and the tool-limit stop.
- HTTP 400 `{ ok: false, error: { code: "INVALID_REQUEST", details: [...] } }` for bad payloads.
- HTTP 500 `{ ok: false, error: { code: "AGENT_ERROR", message, detail } }` for LLM or workflow failures. Strip `detail` in your backend before it reaches the browser if you prefer.
- Warnings you may see: `agent_output_not_valid_json`, `unbacked_numbers_blocked`, `tool_call_budget_exceeded`.

## Contract: backend tool endpoints (n8n -> your Python service)

All are `POST {BACKEND_TOOL_BASE_URL}/tools/<name>`, JSON in, JSON out, with headers `X-Request-Id` (n8n execution id) and `X-Tool-Budget` (4). `dataset_id` is injected by n8n from the validated request, never chosen by the LLM. Always return HTTP 200 or 4xx with a JSON body; n8n passes the body to the agent as is.

Success: `{ "ok": true, ... }`. Failure: `{ "ok": false, "error": { "code": "UNKNOWN_COLUMN", "message": "Column 'profit' not found.", "valid_columns": ["category", "revenue"] } }`. Including `valid_columns` or hints lets the agent do a single self-correction.

Filter object (shared): `{ "column": "category", "op": "eq", "value": "Electronics" }`, ops `eq neq gt gte lt lte in not_in contains between` (`in`/`not_in` take an array, `between` takes `[low, high]`, dates `YYYY-MM-DD`).

| Endpoint | Request body | Success body |
|---|---|---|
| `inspect_dataset` | `{ dataset_id, columns: [] }` (empty = all) | `{ ok, row_count, columns: [{ name, dtype, null_count, distinct_count, min, max, top_values }] }` |
| `aggregate_metric` | `{ dataset_id, metric_column, aggregation, group_by: [], filters: [], sort_order, limit }` | `{ ok, columns: [..names], rows: [{..}], row_count, truncated }` |
| `filter_and_rank` | `{ dataset_id, filters: [], sort_by, sort_order, limit, select_columns: [] }` | `{ ok, columns: [..names], rows: [{..}], total_matches, truncated }` |

`aggregation` is one of `sum avg min max median count count_distinct`; `metric_column` may be `*` with `count`.

Backend must enforce (do not rely on n8n): `limit` clamps (aggregate 50, filter 20), column names validated against the real dataset (not the client-sent schema), `dataset_id` ownership for the caller, and optionally a per-`X-Request-Id` call counter that rejects the 5th call with `ok: false, error.code: "TOOL_BUDGET_EXCEEDED"`.

## Limits and known edges

- Tool budget: Agent `maxIterations` is 4 and the prompt says at most 4 calls. An iteration can issue parallel tool calls, so the server-side counter above is the hard cap. Hitting the iteration cap returns `cannot_answer` with a `tool_limit` entry instead of an error.
- The model has no memory between questions (stateless per request). Add a Memory node later if you want follow-ups like "now by month".
- `$fromAI(..., 'json', [])` is used for array parameters. If your n8n version or model provider rejects the json type, change those tool inputs to strings and parse them in the backend.
- Migration to Python: the contracts above map 1:1 to a `/ask` handler plus tool functions; the system prompt is in the Agent node's `systemMessage`.
