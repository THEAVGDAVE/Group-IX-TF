import { useEffect, useMemo, useRef, useState } from "react";
import "./index.css";
import {
  analysisToRecord,
  analyze,
  askHannah,
  askToRecord,
  checkHealth,
  deleteDataset,
  getInsights,
  getPeriods,
  getProfile,
  getProfit,
  getRows,
  uploadDataset,
} from "./api";

const SAMPLE_ID = "ds_sample";

const initialRows = [
  { Product: "Laptop", Region: "Lagos", Sales: 1250000, Profit: 310000, Orders: 18 },
  { Product: "Phone", Region: "Abuja", Sales: 940000, Profit: 225000, Orders: 31 },
  { Product: "Tablet", Region: "Lagos", Sales: 520000, Profit: 142000, Orders: 14 },
  { Product: "Laptop", Region: "Ibadan", Sales: 870000, Profit: 205000, Orders: 12 },
  { Product: "Phone", Region: "Lagos", Sales: 1120000, Profit: 286000, Orders: 27 },
  { Product: "Headphones", Region: "Abuja", Sales: 360000, Profit: 98000, Orders: 22 },
  { Product: "Tablet", Region: "Ibadan", Sales: 430000, Profit: 116000, Orders: 11 },
  { Product: "Headphones", Region: "Lagos", Sales: 290000, Profit: 76000, Orders: 19 },
];

const money = (value) =>
  new Intl.NumberFormat("en-NG", {
    style: "currency",
    currency: "NGN",
    maximumFractionDigits: 0,
  }).format(Number(value) || 0);

const number = (value) =>
  new Intl.NumberFormat("en-NG").format(Number(value) || 0);

function parseCSV(text) {
  const firstLine = text.split(/\r?\n/)[0] || "";
  const commas = (firstLine.match(/,/g) || []).length;
  const semicolons = (firstLine.match(/;/g) || []).length;
  const tabs = (firstLine.match(/\t/g) || []).length;
  const delimiter =
    tabs > commas && tabs > semicolons ? "\t" :
    semicolons > commas ? ";" : ",";

  const matrix = [];
  let row = [];
  let cell = "";
  let quoted = false;

  for (let i = 0; i < text.length; i++) {
    const char = text[i];

    if (char === '"' && quoted && text[i + 1] === '"') {
      cell += '"';
      i++;
    } else if (char === '"') {
      quoted = !quoted;
    } else if (char === delimiter && !quoted) {
      row.push(cell.trim());
      cell = "";
    } else if ((char === "\n" || char === "\r") && !quoted) {
      if (char === "\r" && text[i + 1] === "\n") i++;
      row.push(cell.trim());
      if (row.some((value) => value !== "")) matrix.push(row);
      row = [];
      cell = "";
    } else {
      cell += char;
    }
  }

  row.push(cell.trim());
  if (row.some((value) => value !== "")) matrix.push(row);

  if (matrix.length < 2) {
    throw new Error("This file does not contain enough rows to preview.");
  }

  const headers = matrix[0].map((header, index) =>
    header.replace(/^\uFEFF/, "") || `Column ${index + 1}`
  );

  return matrix.slice(1).map((values) => {
    const record = {};
    headers.forEach((header, index) => {
      const value = values[index] ?? "";
      const cleaned = value.replace(/,/g, "");
      record[header] =
        cleaned !== "" && Number.isFinite(Number(cleaned))
          ? Number(cleaned)
          : value;
    });
    return record;
  });
}

function getColumns(rows) {
  return rows.length ? Object.keys(rows[0]) : [];
}

function isNumeric(value) {
  return value !== "" && value !== null && Number.isFinite(Number(value));
}

function getNumericColumns(rows) {
  if (!rows.length) return [];
  return getColumns(rows).filter((column) => {
    const values = rows.map((row) => row[column]).filter((v) => v !== "");
    return values.length > 0 && values.every(isNumeric);
  });
}

function getTotal(rows, column) {
  return rows.reduce((sum, row) => sum + (Number(row[column]) || 0), 0);
}

function groupRows(rows, category, metric) {
  const groups = {};

  rows.forEach((row) => {
    const key = String(row[category] ?? "Unspecified");
    groups[key] = (groups[key] || 0) + (Number(row[metric]) || 0);
  });

  return Object.entries(groups)
    .map(([label, value]) => ({ label, value }))
    .sort((a, b) => b.value - a.value);
}

function App() {
  const [page, setPage] = useState("Overview");
  const [rows, setRows] = useState(initialRows);
  const [fileName, setFileName] = useState("Sample sales dataset");
  const [isSample, setIsSample] = useState(true);
  const [question, setQuestion] = useState("");
  const [messages, setMessages] = useState([]);
  const [history, setHistory] = useState([]);
  const [activeResult, setActiveResult] = useState(null);
  const [showMethod, setShowMethod] = useState(false);
  const [notice, setNotice] = useState("");
  const [search, setSearch] = useState("");
  const [dragging, setDragging] = useState(false);
  const [datasetId, setDatasetId] = useState(SAMPLE_ID); // null = loaded for preview only (server unreachable)
  const [server, setServer] = useState("checking"); // checking | online | offline
  const [profile, setProfile] = useState(null);
  const [asking, setAsking] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [insights, setInsights] = useState({ forId: null, status: "idle", data: null });
  const [profitInfo, setProfitInfo] = useState({ forId: null, data: null });
  const [rowsView, setRowsView] = useState(null); // the "rows behind this number" drawer
  const rowsToken = useRef(0);
  const fileInput = useRef(null);

  // Is the backend running? Re-check on load and whenever the user retries.
  useEffect(() => {
    let cancelled = false;
    checkHealth()
      .then(() => !cancelled && setServer("online"))
      .catch(() => !cancelled && setServer("offline"));
    return () => {
      cancelled = true;
    };
  }, []);

  // The server's own view of the columns (types, blanks) powers the quick analysis pickers.
  useEffect(() => {
    if (server !== "online" || !datasetId) return undefined;
    let cancelled = false;
    getProfile(datasetId)
      .then((data) => !cancelled && setProfile(data))
      .catch(() => !cancelled && setProfile(null));
    return () => {
      cancelled = true;
    };
  }, [server, datasetId]);

  // What Hannah noticed in the file (plain statistics on the whole dataset, computed by the server).
  useEffect(() => {
    if (server !== "online" || !datasetId) return undefined;
    let cancelled = false;
    setInsights({ forId: datasetId, status: "loading", data: null });
    getInsights(datasetId)
      .then((data) => !cancelled && setInsights({ forId: datasetId, status: "ready", data }))
      .catch(() => !cancelled && setInsights({ forId: datasetId, status: "error", data: null }));
    return () => {
      cancelled = true;
    };
  }, [server, datasetId]);

  // Profit: read from a profit column, or calculated from sales and cost when the file allows it (never guessed).
  useEffect(() => {
    if (server !== "online" || !datasetId) return undefined;
    let cancelled = false;
    getProfit(datasetId)
      .then((data) => !cancelled && setProfitInfo({ forId: datasetId, data }))
      .catch(() => !cancelled && setProfitInfo({ forId: datasetId, data: null }));
    return () => {
      cancelled = true;
    };
  }, [server, datasetId]);

  // Esc closes the rows drawer
  useEffect(() => {
    if (!rowsView) return undefined;
    const onKey = (event) => event.key === "Escape" && setRowsView(null);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [rowsView]);

  function retryServer() {
    setServer("checking");
    checkHealth()
      .then(() => setServer("online"))
      .catch(() => setServer("offline"));
  }

  const activeProfile = profile?.dataset_id === datasetId ? profile : null;
  const activeInsights = insights.forId === datasetId ? insights : { status: "idle", data: null };
  const columns = useMemo(() => getColumns(rows), [rows]);
  const numericColumns = useMemo(() => getNumericColumns(rows), [rows]);

  const primaryMetric =
    numericColumns.find((column) =>
      /sales|revenue|amount/i.test(column)
    ) || numericColumns[0];

  // Offline fallback only: a column called "profit" (but not a margin or percentage column)
  const profitColumn = numericColumns.find((column) =>
    /profit/i.test(column) && !/margin|pct|percent|rate|ratio/i.test(column)
  );
  const serverProfit = profitInfo.forId === datasetId ? profitInfo.data : null;
  const profitCard = describeProfit(serverProfit, profitColumn, profitColumn ? getTotal(rows, profitColumn) : 0);

  const totalSales = primaryMetric ? getTotal(rows, primaryMetric) : 0;
  const totalOrders = numericColumns.find((column) =>
    /orders|quantity|units/i.test(column)
  );

  const grouped = primaryMetric && columns.length
    ? groupRows(
        rows,
        columns.find((column) => !numericColumns.includes(column)) || columns[0],
        primaryMetric
      )
    : [];

  const filteredRows = rows.filter((row) =>
    Object.values(row).some((value) =>
      String(value).toLowerCase().includes(search.toLowerCase())
    )
  );

  function openPage(name) {
    setPage(name);
    setNotice("");
  }

  async function handleFile(file) {
    if (!file) return;

    const extension = file.name.split(".").pop().toLowerCase();

    if (!["csv", "xlsx"].includes(extension)) {
      setNotice("Please choose a CSV or Excel (.xlsx) file.");
      return;
    }

    if (file.size > 20 * 1024 * 1024) {
      setNotice("This file is larger than the 20 MB upload limit.");
      return;
    }

    if (extension === "xlsx") {
      setNotice("Excel files are recognised, but XLSX parsing needs the spreadsheet library to be added. CSV preview is available now.");
      return;
    }

    let parsed;
    try {
      parsed = parseCSV(await file.text());
      if (!parsed.length || !Object.keys(parsed[0]).length) {
        throw new Error("No usable data was found in this file.");
      }
    } catch (error) {
      setNotice(error.message || "We could not read this file. Check the file and try again.");
      return;
    }

    // The browser keeps a quick preview; the server holds the full file and does the real analysis.
    setUploading(true);
    let newId = null;
    let uploadNote = `${file.name} was loaded successfully.`;
    try {
      const uploaded = await uploadDataset(file);
      newId = uploaded.dataset_id;
      setServer("online");
    } catch (error) {
      if (error.code === "OFFLINE") setServer("offline");
      uploadNote =
        error.code === "OFFLINE"
          ? `${file.name} is shown as a preview only. Start the Hannah backend to analyse it.`
          : `${file.name} could not be prepared for analysis: ${error.message}`;
    }
    setUploading(false);

    if (datasetId && datasetId !== SAMPLE_ID) deleteDataset(datasetId); // free the previous upload
    setRows(parsed);
    setFileName(file.name);
    setIsSample(false);
    setDatasetId(newId);
    setProfile(null);
    setRowsView(null);
    setHistory([]);
    setMessages([]);
    setActiveResult(null);
    setSearch("");
    setNotice(uploadNote);
    setPage("Datasets");
  }

  function offlineMessage() {
    return datasetId
      ? "Hannah couldn't reach the server. Check that the backend is running and try again."
      : "This file is only a preview. Start the Hannah backend and upload it again to analyse it.";
  }

  async function sendQuestion(value = question) {
    const cleanQuestion = value.trim();
    if (!cleanQuestion || asking) return;

    if (!rows.length) {
      setNotice("Upload a dataset before asking a question.");
      return;
    }

    setQuestion("");
    setPage("Ask Hannah");
    setMessages((current) => [...current, { role: "user", text: cleanQuestion }]);

    if (!datasetId || server === "offline") {
      setMessages((current) => [...current, { role: "assistant", text: offlineMessage(), failed: true }]);
      return;
    }

    setAsking(true);
    try {
      const record = askToRecord(await askHannah(datasetId, cleanQuestion), cleanQuestion);
      setMessages((current) => [...current, { role: "assistant", text: record.summary, result: record }]);
      setHistory((current) => [record, ...current]);
      setActiveResult(record);
      setShowMethod(false);
    } catch (error) {
      if (error.code === "OFFLINE") setServer("offline");
      setMessages((current) => [...current, { role: "assistant", text: error.message, failed: true }]);
    } finally {
      setAsking(false);
    }
  }

  // One of the quick analysis buttons. Returns an error message to show next to the buttons, or "".
  async function runQuickAnalysis(request) {
    if (!datasetId || server !== "online") return offlineMessage();
    try {
      const record = analysisToRecord(await analyze(datasetId, request));
      setHistory((current) => [record, ...current]);
      setActiveResult(record);
      setShowMethod(false);
      setNotice("");
      setPage("Analytics");
      return "";
    } catch (error) {
      if (error.code === "OFFLINE") setServer("offline");
      return error.message;
    }
  }

  function openHistoryItem(item) {
    setActiveResult(item);
    setShowMethod(false);
    setPage("Analytics");
  }

  // "Show me the rows behind this number": opens the drawer and asks the server for the exact rows.
  async function openRows(request, title) {
    if (!datasetId || server !== "online") {
      setNotice(offlineMessage());
      return;
    }
    const token = ++rowsToken.current;
    setRowsView({ title, request, status: "loading", rows: [], columns: [], total: 0, scope: "", sortedBy: null, notes: [], hasMore: false, error: "" });
    try {
      const data = await getRows(datasetId, request);
      if (token !== rowsToken.current) return;
      setRowsView((view) => view && {
        ...view, status: "ready", rows: data.rows, columns: data.columns, total: data.total_matches,
        scope: data.scope, sortedBy: data.sorted_by, notes: data.notes, hasMore: data.has_more,
      });
    } catch (error) {
      if (token !== rowsToken.current) return;
      setRowsView((view) => view && { ...view, status: "error", error: error.message });
    }
  }

  async function moreRows() {
    if (!rowsView || rowsView.status !== "ready") return;
    const token = rowsToken.current;
    const view = rowsView;
    setRowsView({ ...view, status: "loadingMore" });
    try {
      const data = await getRows(datasetId, { ...view.request, offset: view.rows.length });
      if (token !== rowsToken.current) return;
      setRowsView((current) => current && {
        ...current, status: "ready", rows: [...current.rows, ...data.rows], hasMore: data.has_more, total: data.total_matches,
      });
    } catch (error) {
      if (token !== rowsToken.current) return;
      setRowsView((current) => current && { ...current, status: "ready", error: error.message });
    }
  }

  // Buttons on an insight card: open rows, or run the matching analysis.
  async function runInsightAction(item, action) {
    if (action.type === "rows") {
      openRows(action.request, item.title);
      return;
    }
    const message = await runQuickAnalysis(action.request);
    if (message) setNotice(message);
  }

  function resetDataset() {
    if (datasetId && datasetId !== SAMPLE_ID) deleteDataset(datasetId);
    setRows(initialRows);
    setFileName("Sample sales dataset");
    setIsSample(true);
    setDatasetId(SAMPLE_ID);
    setProfile(null);
    setRowsView(null);
    setHistory([]);
    setMessages([]);
    setActiveResult(null);
    setNotice("Sample dataset restored.");
    setPage("Overview");
  }

  const navGroups = [
    {
      label: "WORKSPACE",
      items: [
        { name: "Overview", symbol: "▦" },
        { name: "Datasets", symbol: "▤" },
        { name: "Ask Hannah", symbol: "⌕" },
      ],
    },
    {
      label: "ANALYSIS",
      items: [
        { name: "Analytics", symbol: "▥" },
        { name: "History", symbol: "◷" },
      ],
    },
  ];

  function renderQuickAnalysis() {
    return (
      <QuickAnalysis
        key={datasetId || "preview"}
        profile={activeProfile}
        datasetId={datasetId}
        server={server}
        previewOnly={!datasetId}
        onRun={runQuickAnalysis}
        onRetry={retryServer}
      />
    );
  }

  function renderInsights() {
    return <InsightsPanel state={activeInsights} onAction={runInsightAction} />;
  }

  function renderOverview() {
    return (
      <>
        <div className="page-heading">
          <div>
            <p className="eyebrow">WORKSPACE OVERVIEW</p>
            <h1>Good to see you.</h1>
            <p className="subheading">
              Here is a summary of the business data in your workspace.
            </p>
          </div>
          <button className="button button-primary" onClick={() => openPage("Datasets")}>
            <span>＋</span> Add a dataset
          </button>
        </div>

        {isSample && (
          <div className="sample-notice">
            <span className="status-dot" />
            You are viewing sample data. Upload your own spreadsheet to begin.
            <button onClick={() => openPage("Datasets")}>Upload data</button>
          </div>
        )}

        <div className="section-heading">
          <div>
            <h2>Business snapshot</h2>
            <p>Based on {number(rows.length)} records in {fileName}.</p>
          </div>
          <span className="period-label">CURRENT DATASET</span>
        </div>

        <div className="metrics-grid">
          <MetricCard
            label={primaryMetric || "Numeric data"}
            value={primaryMetric ? money(totalSales) : "—"}
            detail="Total across all records"
            symbol="₦"
          />
          <MetricCard label="Profit" value={profitCard.value} detail={profitCard.detail} symbol="↗" />
          <MetricCard
            label="Records"
            value={number(rows.length)}
            detail="Rows in this dataset"
            symbol="▤"
          />
          <MetricCard
            label={totalOrders || "Columns"}
            value={totalOrders ? number(getTotal(rows, totalOrders)) : number(columns.length)}
            detail={totalOrders ? "Total recorded orders" : "Detected data fields"}
            symbol="⌗"
          />
        </div>

        {serverProfit && <p className="metric-note">{profitNote(serverProfit)}</p>}

        {renderInsights()}

        {renderQuickAnalysis()}

        <div className="dashboard-grid">
          <section className="panel chart-panel">
            <div className="panel-heading">
              <div>
                <h2>Performance by category</h2>
                <p>
                  {primaryMetric ? `Grouped by ${grouped.length ? "category" : "record"}` : "No numeric data available"}
                </p>
              </div>
              <button className="text-button" onClick={() => openPage("Analytics")}>
                View analysis →
              </button>
            </div>
            {grouped.length ? (
              <BarChart data={grouped.slice(0, 6)} />
            ) : (
              <EmptyState title="No chart available" text="Upload a dataset with numeric values to see a comparison." />
            )}
          </section>

          <section className="panel">
            <div className="panel-heading">
              <div>
                <h2>Ask Hannah</h2>
                <p>Get an answer from your dataset.</p>
              </div>
              <span className="small-symbol">H</span>
            </div>
            <p className="question-intro">
              What would you like to understand about this data?
            </p>
            <div className="quick-questions">
              {[
                "Which product has the highest sales?",
                "What is the total sales value?",
                "Compare the categories.",
              ].map((item) => (
                <button key={item} onClick={() => sendQuestion(item)}>
                  {item} <span>↗</span>
                </button>
              ))}
            </div>
            <button className="button button-secondary full-button" onClick={() => openPage("Ask Hannah")}>
              Open Hannah's workspace
            </button>
          </section>
        </div>

        <section className="panel recent-panel">
          <div className="panel-heading">
            <div>
              <h2>Recent activity</h2>
              <p>Your latest analysis sessions.</p>
            </div>
            <button className="text-button" onClick={() => openPage("History")}>
              View history →
            </button>
          </div>
          {history.length ? (
            <div className="activity-list">
              {history.slice(0, 4).map((item) => (
                <button className="activity-row" key={item.id} onClick={() => openHistoryItem(item)}>
                  <span className="activity-icon">↗</span>
                  <span className="activity-copy">
                    <strong>{item.question}</strong>
                    <small>{item.date}</small>
                  </span>
                  <span className="activity-arrow">→</span>
                </button>
              ))}
            </div>
          ) : (
            <EmptyState title="No analysis yet" text="Your questions and results will appear here." />
          )}
        </section>
      </>
    );
  }

  function renderDatasets() {
    return (
      <>
        <div className="page-heading">
          <div>
            <p className="eyebrow">YOUR WORKSPACE</p>
            <h1>Datasets</h1>
            <p className="subheading">
              Manage your files and inspect the data Hannah can work with.
            </p>
          </div>
          <button className="button button-primary" onClick={() => fileInput.current?.click()}>
            <span>＋</span> Upload file
          </button>
        </div>

        <input
          ref={fileInput}
          type="file"
          accept=".csv,.xlsx"
          hidden
          onChange={(event) => handleFile(event.target.files?.[0])}
        />

        {notice && <div className="notice">{notice}</div>}

        <section
          className={`upload-area ${dragging ? "upload-area-active" : ""}`}
          onDragOver={(event) => {
            event.preventDefault();
            setDragging(true);
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={(event) => {
            event.preventDefault();
            setDragging(false);
            handleFile(event.dataTransfer.files?.[0]);
          }}
          onClick={() => fileInput.current?.click()}
          role="button"
          tabIndex={0}
          onKeyDown={(event) => {
            if (event.key === "Enter" || event.key === " ") fileInput.current?.click();
          }}
        >
          <div className="upload-icon">{uploading ? "…" : "↑"}</div>
          <strong>{uploading ? "Preparing your file…" : "Drop a spreadsheet here, or browse files"}</strong>
          <p>CSV and XLSX files · Maximum file size: 20 MB</p>
          <span className="upload-link">{uploading ? "Please wait" : "Choose a file"}</span>
        </section>

        {renderInsights()}

        <div className="section-heading dataset-section-heading">
          <div>
            <h2>Available datasets</h2>
            <p>Files currently loaded in this workspace.</p>
          </div>
          <span className="period-label">1 ACTIVE DATASET</span>
        </div>

        <section className="panel dataset-file-panel">
          <div className="file-row">
            <div className="file-icon">CSV</div>
            <div className="file-details">
              <strong>{fileName}</strong>
              <small>{number(rows.length)} rows · {columns.length} columns</small>
            </div>
            <span className="file-status">
              <span className={`status-dot ${datasetId && server === "online" ? "" : "status-dot-off"}`} />
              {datasetId && server === "online" ? "Ready" : "Preview only"}
            </span>
            <button className="text-button" onClick={resetDataset}>Reset</button>
          </div>
        </section>

        <div className="section-heading">
          <div>
            <h2>Data preview</h2>
            <p>A look at the records in your selected dataset.</p>
          </div>
          <button className="text-button" onClick={() => openPage("Ask Hannah")}>
            Ask about this data →
          </button>
        </div>

        <section className="panel table-panel">
          <div className="table-toolbar">
            <div>
              <strong>{fileName}</strong>
              <small>{number(rows.length)} records</small>
            </div>
            <input
              className="search-input"
              placeholder="Search records..."
              value={search}
              onChange={(event) => setSearch(event.target.value)}
            />
          </div>
          <DataTable rows={filteredRows.slice(0, 10)} columns={columns} />
          {filteredRows.length > 10 && (
            <p className="table-footer">Showing 10 of {number(filteredRows.length)} matching records.</p>
          )}
        </section>

        <section className="panel schema-panel">
          <div className="panel-heading">
            <div>
              <h2>Dataset structure</h2>
              <p>Detected fields and their data types.</p>
            </div>
          </div>
          <div className="schema-grid">
            {columns.map((column) => {
              const numeric = numericColumns.includes(column);
              return (
                <div className="schema-item" key={column}>
                  <span className="schema-type">{numeric ? "123" : "Aa"}</span>
                  <span><strong>{column}</strong><small>{numeric ? "Number" : "Text"}</small></span>
                </div>
              );
            })}
          </div>
        </section>
      </>
    );
  }

  function renderAskHannah() {
    return (
      <>
        <div className="page-heading">
          <div>
            <p className="eyebrow">DATA ASSISTANT</p>
            <h1>Ask Hannah</h1>
            <p className="subheading">
              Ask a question about your selected dataset in everyday language.
            </p>
          </div>
          <button className="button button-secondary" onClick={() => setMessages([])}>
            New conversation
          </button>
        </div>

        <div className="selected-dataset">
          <span className="file-icon small-file-icon">CSV</span>
          <span><strong>{fileName}</strong><small>{number(rows.length)} records · {columns.length} fields</small></span>
          <button className="text-button" onClick={() => openPage("Datasets")}>Change dataset</button>
        </div>

        <section className="conversation-panel">
          {messages.length === 0 ? (
            <div className="conversation-welcome">
              <div className="hannah-mark large-mark">H</div>
              <p className="eyebrow">YOUR DATA, MADE CLEARER</p>
              <h2>What would you like to find out?</h2>
              <p className="welcome-copy">
                Ask a business question. Hannah will use the selected dataset to help you explore it.
              </p>
              <div className="suggestion-grid">
                {[
                  "Which product has the highest sales?",
                  "What is the total sales value?",
                  "Compare sales across regions.",
                  "Which category is performing best?",
                ].map((item) => (
                  <button key={item} onClick={() => sendQuestion(item)}>
                    <span>↗</span>{item}
                  </button>
                ))}
              </div>
            </div>
          ) : (
            <div className="message-list">
              {messages.map((message, index) => (
                <div className={`message message-${message.role} ${message.failed ? "message-failed" : ""}`} key={index}>
                  {message.role === "assistant" && <div className="hannah-mark message-mark">H</div>}
                  <div className="message-body">
                    <small>{message.role === "assistant" ? "HANNAH" : "YOU"}</small>
                    <p>{message.text}</p>
                    {message.result && (
                      <div className="inline-result">
                        <span className="eyebrow">RESULT</span>
                        <strong>{message.result.metric}</strong>
                        <button className="text-button" onClick={() => openHistoryItem(message.result)}>
                          View full analysis →
                        </button>
                      </div>
                    )}
                  </div>
                </div>
              ))}
              {asking && (
                <div className="message message-assistant">
                  <div className="hannah-mark message-mark">H</div>
                  <div className="message-body">
                    <small>HANNAH</small>
                    <p className="thinking">Hannah is working through your data<span>.</span><span>.</span><span>.</span></p>
                  </div>
                </div>
              )}
            </div>
          )}

          <div className="composer">
            <textarea
              value={question}
              onChange={(event) => setQuestion(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.shiftKey) {
                  event.preventDefault();
                  sendQuestion();
                }
              }}
              placeholder="Ask a question about your data..."
              rows={2}
            />
            <div className="composer-footer">
              <span>Press Enter to send · Shift + Enter for a new line</span>
              <button className="button button-primary" onClick={() => sendQuestion()} disabled={!question.trim() || asking}>
                Send question <span>↑</span>
              </button>
            </div>
          </div>
        </section>
        <p className="prototype-note">
          Hannah calculates every number on your full dataset. If a question needs a column that isn't there, she'll say so instead of guessing.
        </p>
      </>
    );
  }

  function renderAnalytics() {
    return (
      <>
        <div className="page-heading">
          <div>
            <p className="eyebrow">REPORTING</p>
            <h1>Analytics</h1>
            <p className="subheading">
              Explore the results of your questions and the patterns in your data.
            </p>
          </div>
          <button className="button button-secondary" onClick={() => openPage("Ask Hannah")}>
            Ask another question
          </button>
        </div>

        {renderQuickAnalysis()}

        {activeResult ? (
          <ResultCard
            result={activeResult}
            showMethod={showMethod}
            onToggleMethod={() => setShowMethod(!showMethod)}
            onRows={openRows}
          />
        ) : (
          <section className="panel empty-analysis">
            <div className="empty-icon">▥</div>
            <h2>No analysis selected</h2>
            <p>Press one of the quick analysis buttons above, ask Hannah a question, or choose a previous result from your history.</p>
            <button className="button button-primary" onClick={() => openPage("Ask Hannah")}>
              Start an analysis
            </button>
          </section>
        )}
      </>
    );
  }

  function renderHistory() {
    return (
      <>
        <div className="page-heading">
          <div>
            <p className="eyebrow">YOUR WORKSPACE</p>
            <h1>Analysis history</h1>
            <p className="subheading">
              Return to questions and results from previous sessions.
            </p>
          </div>
        </div>

        <section className="panel history-panel">
          {history.length ? (
            history.map((item) => (
              <button className="history-row" key={item.id} onClick={() => openHistoryItem(item)}>
                <span className="activity-icon">↗</span>
                <span className="history-copy">
                  <strong>{item.question}</strong>
                  <small>{item.date} · {item.title}</small>
                  <span>{item.summary}</span>
                </span>
                <span className="activity-arrow">→</span>
              </button>
            ))
          ) : (
            <EmptyState title="Your history is empty" text="When you ask questions and analyse a dataset, your results will be saved here." />
          )}
        </section>
      </>
    );
  }

  function renderSettings() {
    return (
      <>
        <div className="page-heading">
          <div>
            <p className="eyebrow">PREFERENCES</p>
            <h1>Settings</h1>
            <p className="subheading">Workspace information and preferences.</p>
          </div>
        </div>
        <section className="panel settings-panel">
          <h2>Workspace</h2>
          <div className="settings-row"><span>Workspace name</span><strong>Hannah AI</strong></div>
          <div className="settings-row"><span>Current dataset</span><strong>{fileName}</strong></div>
          <div className="settings-row"><span>Dataset records</span><strong>{number(rows.length)}</strong></div>
          <div className="settings-row"><span>Data fields</span><strong>{number(columns.length)}</strong></div>
          <p className="settings-footnote">
            Account management and saved preferences will be connected when authentication and the backend are integrated.
          </p>
        </section>
      </>
    );
  }

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand">
          <div className="hannah-mark">H</div>
          <div><strong>hannah</strong><small>BUSINESS ANALYTICS</small></div>
        </div>

        <div className="workspace-switcher">
          <div className="workspace-avatar">W</div>
          <span><strong>My workspace</strong><small>Personal workspace</small></span>
          <span className="switcher-arrow">⌄</span>
        </div>

        {navGroups.map((group) => (
          <div className="nav-group" key={group.label}>
            <p className="nav-label">{group.label}</p>
            {group.items.map((item) => (
              <button
                key={item.name}
                className={`nav-item ${page === item.name ? "nav-item-active" : ""}`}
                onClick={() => openPage(item.name)}
              >
                <span className="nav-symbol">{item.symbol}</span>
                {item.name}
              </button>
            ))}
          </div>
        ))}

        <div className="sidebar-bottom">
          <button className={`nav-item ${page === "Settings" ? "nav-item-active" : ""}`} onClick={() => openPage("Settings")}>
            <span className="nav-symbol">⚙</span> Settings
          </button>
          <div className="sidebar-user">
            <div className="user-avatar">U</div>
            <span><strong>Workspace user</strong><small>Personal account</small></span>
            <span className="user-menu">···</span>
          </div>
        </div>
      </aside>

      <main className="main-area">
        <header className="topbar">
          <div className="breadcrumbs">
            <span>Workspace</span><span>/</span><strong>{page}</strong>
          </div>
          <div className="topbar-right">
            <button className="workspace-status" onClick={retryServer} title="Check the connection to Hannah's server">
              <span className={`status-dot ${server === "online" ? "" : "status-dot-off"}`} />
              {server === "online" ? "Hannah connected" : server === "checking" ? "Connecting…" : "Server offline · retry"}
            </button>
            <div className="topbar-avatar">U</div>
          </div>
        </header>

        <div className="content-area">
          {notice && page !== "Datasets" && <div className="notice">{notice}</div>}
          {page === "Overview" && renderOverview()}
          {page === "Datasets" && renderDatasets()}
          {page === "Ask Hannah" && renderAskHannah()}
          {page === "Analytics" && renderAnalytics()}
          {page === "History" && renderHistory()}
          {page === "Settings" && renderSettings()}
          <footer className="app-footer">
            <span>Hannah AI</span>
            <span>Business data, made understandable.</span>
          </footer>
        </div>
      </main>
      {rowsView && <RowsDrawer view={rowsView} onClose={() => setRowsView(null)} onMore={moreRows} />}
    </div>
  );
}

// The profit card. The server decides (and shows its working); the browser only guesses when the server is unreachable.
function describeProfit(server, localColumn, localTotal) {
  if (server) {
    if (server.status === "found" || server.status === "calculated") {
      const [a, b, c] = server.columns;
      const how = server.status === "found" ? `From “${a}”` : c ? `(${a} − ${b}) × ${c}` : `${a} − ${b}`;
      return { value: server.display, detail: server.margin_pct != null ? `${how} · ${server.margin_pct}% margin` : how };
    }
    if (server.status === "ambiguous") return { value: "Unclear", detail: "Several possible columns" };
    return { value: "Not available", detail: "Needs a profit column, or sales and cost" };
  }
  return localColumn
    ? { value: money(localTotal), detail: "Total recorded profit" }
    : { value: "Not available", detail: "No profit column detected" };
}

function profitNote(server) {
  if (server.status === "found" || server.status === "calculated") {
    return `${server.how}${server.notes.length ? ` ${server.notes.join(". ")}.` : ""}`;
  }
  return server.hint;
}

function MetricCard({ label, value, detail, symbol }) {
  return (
    <section className="metric-card">
      <div className="metric-top"><span>{label}</span><span className="metric-symbol">{symbol}</span></div>
      <strong className="metric-value">{value}</strong>
      <small>{detail}</small>
    </section>
  );
}

function BarChart({ data }) {
  const max = Math.max(...data.map((item) => Number(item.value) || 0), 1);
  return (
    <div className="bar-chart">
      {data.map((item) => (
        <div className="bar-row" key={item.label}>
          <span className="bar-label" title={item.label}>{item.label}</span>
          <div className="bar-track">
            <div className="bar-fill" style={{ width: `${Math.max(((Number(item.value) || 0) / max) * 100, 2)}%` }} />
          </div>
          <span className="bar-value">{item.display ?? money(item.value)}</span>
        </div>
      ))}
    </div>
  );
}

const QUICK_ACTIONS = [
  { id: "highest", label: "Highest", symbol: "▲", hint: "Largest value in a column", needs: ["number"] },
  { id: "lowest", label: "Lowest", symbol: "▼", hint: "Smallest value in a column", needs: ["number"] },
  { id: "average", label: "Average", symbol: "≈", hint: "Average, total and middle value", needs: ["number"] },
  { id: "compare_groups", label: "Compare groups", symbol: "⇄", hint: "Totals by category or region", needs: ["number", "group"] },
  { id: "trend", label: "Trend", symbol: "↗", hint: "How a value changes over time", needs: ["number", "date"] },
  { id: "why_changed", label: "Why it changed", symbol: "Δ", hint: "What drove a rise or a fall", needs: ["number", "date"] },
  { id: "health_check", label: "Health check", symbol: "✚", hint: "Blanks, repeats and odd values", needs: [] },
];

const NEED_WORDS = { number: "a number column", group: "a text column to group by", date: "a date column" };
const MONEY_NAME = /sales|revenue|amount|profit|price|cost|income|spend|salary|fee|expense|turnover/i;

function QuickAnalysis({ profile, datasetId, server, previewOnly, onRun, onRetry }) {
  const [active, setActive] = useState(null);
  const [column, setColumn] = useState("");
  const [by, setBy] = useState("");
  const [periods, setPeriods] = useState([]); // for "Why it changed": the months/weeks available in the date column
  const [periodA, setPeriodA] = useState("");
  const [periodB, setPeriodB] = useState("");
  const [dimension, setDimension] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const cols = profile?.columns || [];
  const pools = {
    number: cols.filter((item) => item.kind === "number"),
    group: cols.filter((item) => item.kind === "text" || item.kind === "yesno"),
    date: cols.filter((item) => item.kind === "date"),
  };
  const missing = (action) => action.needs.find((need) => !pools[need].length);

  // "Why it changed": list the periods of the chosen date column so people can pick what to compare.
  useEffect(() => {
    if (active !== "why_changed" || !by || !datasetId) return undefined;
    let cancelled = false;
    getPeriods(datasetId, by)
      .then((data) => !cancelled && setPeriods([...data.periods].reverse()))
      .catch(() => !cancelled && setPeriods([]));
    return () => {
      cancelled = true;
    };
  }, [active, by, datasetId]);

  function choose(action) {
    setError("");
    if (action.id === "health_check") {
      setActive(null);
      run({ action: action.id });
      return;
    }
    setActive(action.id);
    setPeriods([]);
    setPeriodA("");
    setPeriodB("");
    setDimension("");
    setColumn((pools.number.find((item) => MONEY_NAME.test(item.name)) || pools.number[0] || {}).name || "");
    const groups = pools.group.filter((item) => item.distinct_count > 1);
    setBy(
      action.id === "trend" || action.id === "why_changed"
        ? pools.date[0]?.name || ""
        : (groups[0] || pools.group[0] || {}).name || ""
    );
  }

  async function run(request) {
    setBusy(true);
    setError("");
    const message = await onRun(request);
    setBusy(false);
    if (message) setError(message);
  }

  function submit(event) {
    event.preventDefault();
    const request = { action: active, column };
    if (active === "compare_groups" || active === "trend" || active === "why_changed") request.by = by;
    if (active === "why_changed") {
      if (periodA && periodA === periodB) {
        setError("Pick two different periods to compare.");
        return;
      }
      if (periodA) request.period_a = periodA;
      if (periodB) request.period_b = periodB;
      if (dimension) request.dimension = dimension;
    }
    run(request);
  }

  const action = QUICK_ACTIONS.find((item) => item.id === active);
  let status = null;
  if (previewOnly) status = "This file is a preview only. Start the Hannah backend and upload it again to use quick analysis.";
  else if (server === "offline") status = "Hannah's server isn't running, so quick analysis is unavailable.";
  else if (server === "checking" || !profile) status = "Reading your columns…";

  return (
    <section className="panel quick-panel">
      <div className="panel-heading">
        <div>
          <h2>Quick analysis</h2>
          <p>One click, a clear answer. Every number is calculated on your full dataset.</p>
        </div>
        <span className="small-symbol">⚡</span>
      </div>

      {status ? (
        <p className="quick-status">
          {status}{" "}
          {server === "offline" && (
            <button className="text-button" onClick={onRetry}>Try again</button>
          )}
        </p>
      ) : (
        <>
          <div className="quick-grid">
            {QUICK_ACTIONS.map((item) => {
              const lacking = missing(item);
              return (
                <button
                  key={item.id}
                  className={`quick-button ${active === item.id ? "quick-button-active" : ""}`}
                  onClick={() => choose(item)}
                  disabled={busy || Boolean(lacking)}
                  title={lacking ? `This file has no ${NEED_WORDS[lacking]}.` : item.hint}
                >
                  <span className="quick-symbol">{item.symbol}</span>
                  <strong>{item.label}</strong>
                  <small>{lacking ? `Needs ${NEED_WORDS[lacking]}` : item.hint}</small>
                </button>
              );
            })}
          </div>

          {action && (
            <form className="quick-form" onSubmit={submit}>
              <label>
                <span>{action.id === "compare_groups" ? "Measure" : action.id === "trend" || action.id === "why_changed" ? "Value to track" : "Column"}</span>
                <select value={column} onChange={(event) => setColumn(event.target.value)}>
                  {pools.number.map((item) => <option key={item.name}>{item.name}</option>)}
                </select>
              </label>
              {action.id === "compare_groups" && (
                <label>
                  <span>Group by</span>
                  <select value={by} onChange={(event) => setBy(event.target.value)}>
                    {pools.group.map((item) => <option key={item.name}>{item.name}</option>)}
                  </select>
                </label>
              )}
              {(action.id === "trend" || action.id === "why_changed") && (
                <label>
                  <span>Date column</span>
                  <select value={by} onChange={(event) => setBy(event.target.value)}>
                    {pools.date.map((item) => <option key={item.name}>{item.name}</option>)}
                  </select>
                </label>
              )}
              {action.id === "why_changed" && (
                <>
                  <label>
                    <span>Compare</span>
                    <select value={periodB} onChange={(event) => setPeriodB(event.target.value)}>
                      <option value="">Latest complete period</option>
                      {periods.map((item) => (
                        <option key={item.value} value={item.value}>{item.label}{item.complete ? "" : " (incomplete)"}</option>
                      ))}
                    </select>
                  </label>
                  <label>
                    <span>With</span>
                    <select value={periodA} onChange={(event) => setPeriodA(event.target.value)}>
                      <option value="">The period before</option>
                      {periods.map((item) => (
                        <option key={item.value} value={item.value}>{item.label}{item.complete ? "" : " (incomplete)"}</option>
                      ))}
                    </select>
                  </label>
                  {pools.group.length > 0 && (
                    <label>
                      <span>Break down by</span>
                      <select value={dimension} onChange={(event) => setDimension(event.target.value)}>
                        <option value="">Clearest split (automatic)</option>
                        {pools.group.map((item) => <option key={item.name}>{item.name}</option>)}
                      </select>
                    </label>
                  )}
                </>
              )}
              <button className="button button-primary" type="submit" disabled={busy || !column}>
                {busy ? "Working…" : `Run ${action.label.toLowerCase()}`}
              </button>
            </form>
          )}
          {busy && !action && <p className="quick-status">Checking your data…</p>}
          {error && <p className="quick-error" role="alert">{error}</p>}
        </>
      )}
    </section>
  );
}

const CHART_TITLES = {
  line: ["Over time", "Totals for each period."],
  waterfall: ["What drove the change", "Each bar shows how much a group added (green) or took away (orange)."],
  bar: ["Breakdown", "Values grouped by category."],
};

function ResultCard({ result, showMethod, onToggleMethod, onRows }) {
  const hasMethod = Boolean(result.method) || result.assumptions.length > 0;
  return (
    <>
      <section className="panel result-summary">
        <div className="result-heading">
          <div>
            <p className="eyebrow">ANALYSIS RESULT</p>
            <h2>{result.title}</h2>
            <p>{result.question}</p>
          </div>
          <span className="result-tag">{result.tag}</span>
        </div>
        {result.metric && <div className="result-value">{result.metric}</div>}
        <p className="result-explanation">{result.summary}</p>

        {result.extras.length > 0 && (
          <div className="result-extras">
            {result.extras.map((item) => (
              <div key={item.label}>
                <small>{item.label}</small>
                <strong>{item.display}</strong>
              </div>
            ))}
          </div>
        )}

        {result.notes.length > 0 && (
          <ul className="result-notes">
            {result.notes.map((note) => <li key={note}>{note}</li>)}
          </ul>
        )}

        {(result.drill || hasMethod) && (
          <div className="result-links">
            {result.drill && (
              <button className="text-button" onClick={() => onRows(result.drill.request, result.title)}>
                {result.drill.label} →
              </button>
            )}
            {hasMethod && (
              <button className="text-button" onClick={onToggleMethod}>
                {showMethod ? "Hide how this was calculated ↑" : "How this was calculated ↓"}
              </button>
            )}
          </div>
        )}
        {hasMethod && showMethod && (
          <div className="method-view">
            {result.method && <p>{result.method}</p>}
            {result.assumptions.length > 0 && (
              <ul>{result.assumptions.map((item) => <li key={item}>{item}</li>)}</ul>
            )}
          </div>
        )}
      </section>

      {result.chart && (
        <section className="panel chart-panel result-chart">
          <div className="panel-heading">
            <div>
              <h2>{CHART_TITLES[result.chart.type]?.[0] || "Breakdown"}</h2>
              <p>{CHART_TITLES[result.chart.type]?.[1] || "Values grouped by category."}</p>
            </div>
          </div>
          {result.chart.type === "line" && <LineChart data={result.chart.data} />}
          {result.chart.type === "waterfall" && <WaterfallChart data={result.chart.data} />}
          {result.chart.type !== "line" && result.chart.type !== "waterfall" && <BarChart data={result.chart.data} />}
        </section>
      )}

      {result.tables.map((table, index) => (
        <section className="panel table-panel result-chart" key={index}>
          <DataTable
            rows={table.rows}
            columns={table.columns}
            rowRequests={table.rowRequests}
            onOpenRows={onRows}
          />
        </section>
      ))}
    </>
  );
}

function LineChart({ data }) {
  if (!data.length) return null;
  const width = 960;
  const height = 220;
  const pad = { left: 8, right: 8, top: 14, bottom: 10 };
  const values = data.map((item) => Number(item.value) || 0);
  const max = Math.max(...values, 1);
  const min = Math.min(...values, 0);
  const span = max - min || 1;
  const last = data.length - 1;
  const x = (i) => pad.left + (last ? (i / last) * (width - pad.left - pad.right) : (width - pad.left - pad.right) / 2);
  const y = (v) => pad.top + (1 - (v - min) / span) * (height - pad.top - pad.bottom);
  const base = y(0);
  const line = values.map((v, i) => `${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(" ");
  const labelAt = [...new Set([0, Math.floor(last / 2), last])];
  const peak = data[values.indexOf(max)];
  const low = data[values.indexOf(Math.min(...values))];

  return (
    <div className="line-chart">
      <svg viewBox={`0 0 ${width} ${height}`} preserveAspectRatio="none" role="img" aria-label={`Line chart of ${data.length} periods`}>
        <line className="line-base" x1={pad.left} x2={width - pad.right} y1={base} y2={base} />
        <polygon className="line-area" points={`${x(0).toFixed(1)},${base} ${line} ${x(last).toFixed(1)},${base}`} />
        <polyline className="line-stroke" points={line} />
        {data.length <= 40 &&
          data.map((item, i) => (
            <line className="line-dot" key={i} x1={x(i)} x2={x(i)} y1={y(values[i])} y2={y(values[i])}>
              <title>{`${item.label}: ${item.display}`}</title>
            </line>
          ))}
      </svg>
      <div className="line-labels">
        {labelAt.map((i) => <span key={i}>{data[i].label}</span>)}
      </div>
      <div className="line-caption">
        <span>Highest: <strong>{peak.label}</strong> · {peak.display}</span>
        <span>Lowest: <strong>{low.label}</strong> · {low.display}</span>
      </div>
    </div>
  );
}

function DataTable({ rows, columns, rowRequests, onOpenRows }) {
  if (!rows.length) {
    return <EmptyState title="No matching records" text="Try a different search term." />;
  }
  const linked = Boolean(rowRequests && onOpenRows);
  const open = (index) => onOpenRows(rowRequests[index], String(rows[index][columns[0]] ?? "These rows"));

  return (
    <div className="table-scroll">
      <table>
        <thead>
          <tr>
            {columns.map((column) => <th key={column}>{column}</th>)}
            {linked && <th className="row-action-head"><span className="sr-only">Rows</span></th>}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, index) => {
            const clickable = linked && Boolean(rowRequests[index]);
            return (
              <tr key={index} className={clickable ? "row-clickable" : ""} onClick={clickable ? () => open(index) : undefined}>
                {columns.map((column) => (
                  <td key={column}>
                    {typeof row[column] === "number" ? number(row[column]) : String(row[column] ?? "—")}
                  </td>
                ))}
                {linked && (
                  <td className="row-action">
                    {clickable && (
                      <button
                        className="text-button"
                        onClick={(event) => {
                          event.stopPropagation();
                          open(index);
                        }}
                      >
                        View rows ›
                      </button>
                    )}
                  </td>
                )}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function WaterfallChart({ data }) {
  const bars = data.reduce((list, item) => {
    const value = Number(item.value) || 0;
    const previous = list.length ? list[list.length - 1].to : 0;
    // a total bar stands on the baseline; a step floats from where the last bar ended
    return [...list, item.kind === "total" ? { ...item, value, from: 0, to: value } : { ...item, value, from: previous, to: previous + value }];
  }, []);
  const ends = bars.flatMap((bar) => [bar.from, bar.to]);
  const low = Math.min(0, ...ends);
  const span = (Math.max(...ends, 1) - low) || 1;
  const at = (v) => ((v - low) / span) * 100;

  return (
    <div className="waterfall" role="img" aria-label="Waterfall chart showing how each group changed the total">
      {bars.map((bar, index) => {
        const tone = bar.kind === "total" ? "wf-total" : bar.value >= 0 ? "wf-up" : "wf-down";
        return (
          <div className="wf-row" key={index}>
            <span className="wf-label" title={bar.label}>{bar.label}</span>
            <div className="wf-track">
              <div
                className={`wf-bar ${tone}`}
                style={{ left: `${at(Math.min(bar.from, bar.to))}%`, width: `${Math.max(Math.abs(at(bar.to) - at(bar.from)), 0.8)}%` }}
              />
            </div>
            <span className={`wf-value ${tone}-text`}>{bar.display}</span>
          </div>
        );
      })}
    </div>
  );
}

function InsightsPanel({ state, onAction }) {
  const [busy, setBusy] = useState("");
  if (state.status === "idle") return null;
  if (state.status === "error") {
    return (
      <section className="panel insights-panel">
        <p className="quick-status">
          Hannah couldn't check this file for insights. If you just updated the app, restart the backend (the uvicorn window) and refresh this page.
        </p>
      </section>
    );
  }

  if (state.status === "loading") {
    return (
      <section className="panel insights-panel">
        <p className="quick-status thinking">Hannah is reading your data<span>.</span><span>.</span><span>.</span></p>
      </section>
    );
  }

  const { summary, insights, checked } = state.data;
  async function act(item, action) {
    setBusy(`${item.id}:${action.label}`);
    await onAction(item, action);
    setBusy("");
  }

  return (
    <section className="panel insights-panel">
      <div className="panel-heading">
        <div>
          <h2>{summary}</h2>
          <p>Checked on every row of your file with plain statistics, so nothing here is a guess.</p>
        </div>
        <span className="small-symbol">✦</span>
      </div>

      {insights.length === 0 ? (
        <p className="quick-status">Hannah looked for {checked.join(", ")}. Nothing stood out.</p>
      ) : (
        <div className="insight-list">
          {insights.map((item) => (
            <article className={`insight-card insight-${item.severity}`} key={item.id}>
              <h3>{item.title}</h3>
              <p>{item.detail}</p>
              <div className="insight-actions">
                {item.actions.map((action) => (
                  <button
                    key={action.label}
                    className="chip-button"
                    disabled={Boolean(busy)}
                    onClick={() => act(item, action)}
                  >
                    {busy === `${item.id}:${action.label}` ? "Working…" : action.label}
                  </button>
                ))}
              </div>
            </article>
          ))}
        </div>
      )}
    </section>
  );
}

function RowsDrawer({ view, onClose, onMore }) {
  const shown = view.rows.length;
  return (
    <div className="drawer-backdrop" onClick={onClose}>
      <aside
        className="drawer"
        role="dialog"
        aria-modal="true"
        aria-label={`Rows: ${view.title}`}
        onClick={(event) => event.stopPropagation()}
      >
        <div className="drawer-head">
          <div>
            <p className="eyebrow">THE ROWS BEHIND THIS NUMBER</p>
            <h2>{view.title}</h2>
          </div>
          <button className="button" onClick={onClose} autoFocus>Close</button>
        </div>

        {view.status === "loading" && <p className="quick-status">Fetching the rows…</p>}
        {view.status === "error" && <p className="quick-error" role="alert">{view.error}</p>}

        {(view.status === "ready" || view.status === "loadingMore") && (
          <>
            <p className="drawer-scope">
              <strong>{number(view.total)}</strong> {view.total === 1 ? "row" : "rows"} · {view.scope}
              {view.sortedBy ? ` · sorted by ${view.sortedBy}` : ""}
            </p>
            {view.notes.map((note) => <p className="drawer-note" key={note}>{note}</p>)}
            <DataTable rows={view.rows} columns={view.columns} />
            <div className="drawer-foot">
              <span>Showing {number(shown)} of {number(view.total)}</span>
              {view.hasMore && (
                <button className="button" onClick={onMore} disabled={view.status === "loadingMore"}>
                  {view.status === "loadingMore" ? "Loading…" : "Show more"}
                </button>
              )}
            </div>
            {view.error && <p className="quick-error" role="alert">{view.error}</p>}
          </>
        )}
      </aside>
    </div>
  );
}

function EmptyState({ title, text }) {
  return (
    <div className="empty-state">
      <strong>{title}</strong>
      <p>{text}</p>
    </div>
  );
}

export default App;
