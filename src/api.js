const BASE = (import.meta.env.VITE_API_BASE_URL || "http://localhost:8000").replace(/\/$/, "");

export class ApiError extends Error {
  constructor(code, message, details = {}) {
    super(message);
    this.code = code;
    this.details = details;
  }
}

async function request(path, options = {}) {
  let response;
  try {
    response = await fetch(`${BASE}${path}`, options);
  } catch {
    throw new ApiError("OFFLINE", "Hannah couldn't reach the server. Check that the backend is running and try again.");
  }

  let data = null;
  try {
    data = await response.json();
  } catch {
    // the body was not JSON; handled below
  }

  if (!response.ok || !data || data.ok === false) {
    const error = data?.error || {};
    throw new ApiError(error.code || "SERVER_ERROR", error.message || "Something went wrong on the server.", error);
  }
  return data;
}

const json = (body) => ({
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

export const checkHealth = () => request("/health");

export function uploadDataset(file) {
  const form = new FormData();
  form.append("file", file);
  return request("/upload", { method: "POST", body: form });
}

export const getProfile = (datasetId) => request(`/datasets/${datasetId}/profile`);
export const analyze = (datasetId, body) => request(`/datasets/${datasetId}/analyze`, json(body));
export const getProfit = (datasetId) => request(`/datasets/${datasetId}/profit`);
export const getInsights = (datasetId) => request(`/datasets/${datasetId}/insights`);
export const getRows = (datasetId, body) => request(`/datasets/${datasetId}/rows`, json(body));
export const getPeriods = (datasetId, by) => request(`/datasets/${datasetId}/periods?by=${encodeURIComponent(by)}`);
export const askHannah = (datasetId, question) => request("/ask", json({ dataset_id: datasetId, question }));
export const deleteDataset = (datasetId) =>
  request(`/datasets/${datasetId}`, { method: "DELETE" }).catch(() => null);

// ---- turning server answers into the "result record" the screens already use ----

const money = new Intl.NumberFormat("en-NG", { style: "currency", currency: "NGN", maximumFractionDigits: 0 });
const plain = new Intl.NumberFormat("en-NG");
const MONEY_WORDS = /sales|revenue|amount|profit|price|cost|income|spend|salary|fee|expense|turnover|balance|payment/i;
const formatByName = (name, value) => (MONEY_WORDS.test(name) ? money.format(value) : plain.format(value));
const newId = () => `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;

// The quick-analysis buttons (POST /datasets/{id}/analyze)
export function analysisToRecord(res) {
  const series = res.chart?.series?.[0];
  const title = res.title.charAt(0).toUpperCase() + res.title.slice(1);
  return {
    id: newId(),
    tag: "Quick analysis",
    question: `Quick analysis: ${title}`,
    title,
    summary: res.summary,
    metric: res.headline?.display ?? "",
    date: new Date().toLocaleString(),
    method: res.method || "",
    assumptions: res.assumptions || [],
    notes: res.notes || [],
    extras: res.extras || [],
    drill: res.drill || null, // "see the rows behind this": a request for POST /rows
    chart: res.chart && series
      ? {
          type: res.chart.type,
          data: res.chart.x.map((label, i) => ({
            label,
            value: series.values[i],
            display: series.display[i],
            kind: res.chart.kinds?.[i],
          })),
        }
      : null,
    tables: res.table
      ? [{ columns: res.table.columns, rows: res.table.rows, rowRequests: res.table.row_requests || null }]
      : [],
  };
}

const ANSWER_TITLES = {
  answered: "Hannah's answer",
  partial: "Partial answer",
  needs_clarification: "Hannah needs a little more detail",
  cannot_answer: "Hannah couldn't answer this",
};
const STEP_WORDS = {
  inspect_dataset: "checked the columns",
  aggregate_metric: "calculated totals",
  filter_and_rank: "found matching rows",
};

// Ask Hannah (POST /ask): the n8n agent's answer plus the exact tables the tools returned
export function askToRecord(res, question) {
  const tables = (res.evidence || [])
    .filter((item) => item.rows?.length)
    .map((item) => ({
      columns: item.columns?.length ? item.columns : Object.keys(item.rows[0]),
      rows: item.rows,
    }));

  let metric = "";
  let chart = null;
  const first = tables[0];
  if (first && first.rows.every((row) => first.columns.slice(1).length <= 1 && typeof row[first.columns[first.columns.length - 1]] === "number")) {
    const valueColumn = first.columns[first.columns.length - 1];
    const labelColumn = first.columns.length === 2 ? first.columns[0] : null;
    if (first.rows.length === 1 && first.columns.length <= 2) {
      metric = formatByName(valueColumn, first.rows[0][valueColumn]);
    } else if (labelColumn) {
      chart = {
        type: "bar",
        data: first.rows.slice(0, 10).map((row) => ({
          label: String(row[labelColumn]),
          value: row[valueColumn],
          display: formatByName(valueColumn, row[valueColumn]),
        })),
      };
    }
  }

  const steps = [...new Set((res.tool_calls || []).filter((call) => call.ok).map((call) => STEP_WORDS[call.tool]).filter(Boolean))];
  return {
    id: newId(),
    tag: "Hannah's answer",
    question,
    title: ANSWER_TITLES[res.status] || ANSWER_TITLES.answered,
    summary: res.answer || "Hannah did not return an answer.",
    metric,
    date: new Date().toLocaleString(),
    method: steps.length ? `Hannah ${steps.join(", then ")} on your full dataset.` : "",
    assumptions: res.assumptions || [],
    notes: (res.missing || []).map((item) => item.detail).filter(Boolean),
    extras: [],
    drill: null,
    chart,
    tables,
  };
}
