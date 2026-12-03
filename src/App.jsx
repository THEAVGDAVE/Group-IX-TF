
import { useMemo, useRef, useState } from "react";
import "./index.css";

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

function analyseQuestion(question, rows) {
  const columns = getColumns(rows);
  const numericColumns = getNumericColumns(rows);
  const lower = question.toLowerCase();

  if (!rows.length || !numericColumns.length) {
    return {
      title: "More information needed",
      summary: "This dataset does not contain a numeric column that can be analysed yet.",
      metric: "—",
      code: "# No numeric column found",
      groups: [],
    };
  }

  const preferredMetric = numericColumns.find((column) => {
    const name = column.toLowerCase();
    return (
      (lower.includes("profit") && name.includes("profit")) ||
      ((lower.includes("sales") || lower.includes("revenue")) &&
        (name.includes("sales") || name.includes("revenue"))) ||
      (lower.includes("order") && name.includes("order"))
    );
  });

  const metric = preferredMetric || numericColumns[0];
  const category =
    columns.find((column) => !numericColumns.includes(column)) || columns[0];

  const grouped = groupRows(rows, category, metric);
  const total = getTotal(rows, metric);
  const top = grouped[0];

  if (lower.includes("total") || lower.includes("sum")) {
    return {
      title: `Total ${metric.toLowerCase()}`,
      summary: `Across ${rows.length} records, the total ${metric.toLowerCase()} is ${money(total)}.`,
      metric: money(total),
      code: `total = df["${metric}"].sum()`,
      groups: grouped,
      category,
      metricColumn: metric,
    };
  }

  return {
    title: `Top ${category.toLowerCase()} by ${metric.toLowerCase()}`,
    summary: top
      ? `${top.label} has the highest ${metric.toLowerCase()} in this dataset, with ${money(top.value)}. The total across all records is ${money(total)}.`
      : "There is not enough information to compare these records.",
    metric: top ? money(top.value) : "—",
    code: `result = (
    df.groupby("${category}")["${metric}"]
      .sum()
      .sort_values(ascending=False)
)
`,
    groups: grouped,
    category,
    metricColumn: metric,
  };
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
  const [showCode, setShowCode] = useState(false);
  const [notice, setNotice] = useState("");
  const [search, setSearch] = useState("");
  const [dragging, setDragging] = useState(false);
  const fileInput = useRef(null);

  const columns = useMemo(() => getColumns(rows), [rows]);
  const numericColumns = useMemo(() => getNumericColumns(rows), [rows]);

  const primaryMetric =
    numericColumns.find((column) =>
      /sales|revenue|amount/i.test(column)
    ) || numericColumns[0];

  const profitColumn = numericColumns.find((column) =>
    /profit/i.test(column)
  );

  const totalSales = primaryMetric ? getTotal(rows, primaryMetric) : 0;
  const totalProfit = profitColumn ? getTotal(rows, profitColumn) : 0;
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

    try {
      const text = await file.text();
      const parsed = parseCSV(text);

      if (!parsed.length || !Object.keys(parsed[0]).length) {
        throw new Error("No usable data was found in this file.");
      }

      setRows(parsed);
      setFileName(file.name);
      setIsSample(false);
      setHistory([]);
      setMessages([]);
      setActiveResult(null);
      setSearch("");
      setNotice(`${file.name} was loaded successfully.`);
      setPage("Datasets");
    } catch (error) {
      setNotice(error.message || "We could not read this file. Check the file and try again.");
    }
  }

  function sendQuestion(value = question) {
    const cleanQuestion = value.trim();
    if (!cleanQuestion) return;

    if (!rows.length) {
      setNotice("Upload a dataset before asking a question.");
      return;
    }

    const result = analyseQuestion(cleanQuestion, rows);
    const record = {
      id: Date.now(),
      question: cleanQuestion,
      title: result.title,
      summary: result.summary,
      metric: result.metric,
      date: new Date().toLocaleString(),
      code: result.code,
      groups: result.groups,
      category: result.category,
      metricColumn: result.metricColumn,
    };

    setMessages((current) => [
      ...current,
      { role: "user", text: cleanQuestion },
      { role: "assistant", text: result.summary, result: record },
    ]);
    setHistory((current) => [record, ...current]);
    setActiveResult(record);
    setQuestion("");
    setShowCode(false);
    setPage("Ask Hannah");
  }

  function useHistoryItem(item) {
    setActiveResult(item);
    setShowCode(false);
    setPage("Analytics");
  }

  function resetDataset() {
    setRows(initialRows);
    setFileName("Sample sales dataset");
    setIsSample(true);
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
          <MetricCard
            label={profitColumn || "Profit"}
            value={profitColumn ? money(totalProfit) : "Not available"}
            detail={profitColumn ? "Total recorded profit" : "No profit column detected"}
            symbol="↗"
          />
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
                <button className="activity-row" key={item.id} onClick={() => useHistoryItem(item)}>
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
          <div className="upload-icon">↑</div>
          <strong>Drop a spreadsheet here, or browse files</strong>
          <p>CSV and XLSX files · Maximum file size: 20 MB</p>
          <span className="upload-link">Choose a file</span>
        </section>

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
            <span className="file-status"><span className="status-dot" /> Ready</span>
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
                <div className={`message message-${message.role}`} key={index}>
                  {message.role === "assistant" && <div className="hannah-mark message-mark">H</div>}
                  <div className="message-body">
                    <small>{message.role === "assistant" ? "HANNAH" : "YOU"}</small>
                    <p>{message.text}</p>
                    {message.result && (
                      <div className="inline-result">
                        <span className="eyebrow">RESULT</span>
                        <strong>{message.result.metric}</strong>
                        <button className="text-button" onClick={() => useHistoryItem(message.result)}>
                          View full analysis →
                        </button>
                      </div>
                    )}
                  </div>
                </div>
              ))}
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
              <button className="button button-primary" onClick={() => sendQuestion()} disabled={!question.trim()}>
                Send question <span>↑</span>
              </button>
            </div>
          </div>
        </section>
        <p className="prototype-note">
          Prototype mode: answers currently use simple local calculations. Connect the backend to enable Hannah's full AI analysis.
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

        {activeResult ? (
          <>
            <section className="panel result-summary">
              <div className="result-heading">
                <div>
                  <p className="eyebrow">ANALYSIS RESULT</p>
                  <h2>{activeResult.title}</h2>
                  <p>{activeResult.question}</p>
                </div>
                <span className="result-tag">Calculated result</span>
              </div>
              <div className="result-value">{activeResult.metric}</div>
              <p className="result-explanation">{activeResult.summary}</p>
              <button className="text-button code-toggle" onClick={() => setShowCode(!showCode)}>
                {showCode ? "Hide generated code ↑" : "View generated code ↓"}
              </button>
              {showCode && <pre className="code-view">{activeResult.code}</pre>}
            </section>

            <section className="panel chart-panel result-chart">
              <div className="panel-heading">
                <div>
                  <h2>Breakdown</h2>
                  <p>Values grouped by category.</p>
                </div>
              </div>
              {activeResult.groups?.length ? (
                <BarChart data={activeResult.groups.slice(0, 10)} />
              ) : (
                <EmptyState title="No breakdown available" text="This result does not contain grouped values." />
              )}
            </section>
          </>
        ) : (
          <section className="panel empty-analysis">
            <div className="empty-icon">▥</div>
            <h2>No analysis selected</h2>
            <p>Ask Hannah a question to generate an analysis, or choose a previous result from your history.</p>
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
              <button className="history-row" key={item.id} onClick={() => useHistoryItem(item)}>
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
            <span className="workspace-status"><span className="status-dot" /> Workspace</span>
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
    </div>
  );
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
  const max = Math.max(...data.map((item) => item.value), 1);
  return (
    <div className="bar-chart">
      {data.map((item) => (
        <div className="bar-row" key={item.label}>
          <span className="bar-label" title={item.label}>{item.label}</span>
          <div className="bar-track">
            <div className="bar-fill" style={{ width: `${Math.max((item.value / max) * 100, 2)}%` }} />
          </div>
          <span className="bar-value">{money(item.value)}</span>
        </div>
      ))}
    </div>
  );
}

function DataTable({ rows, columns }) {
  if (!rows.length) {
    return <EmptyState title="No matching records" text="Try a different search term." />;
  }

  return (
    <div className="table-scroll">
      <table>
        <thead>
          <tr>{columns.map((column) => <th key={column}>{column}</th>)}</tr>
        </thead>
        <tbody>
          {rows.map((row, index) => (
            <tr key={index}>
              {columns.map((column) => (
                <td key={column}>
                  {typeof row[column] === "number" ? number(row[column]) : String(row[column] ?? "—")}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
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
