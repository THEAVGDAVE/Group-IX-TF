const ctx = $('Validate & Sanitize Input').first().json;
const cfg = $('Config').first().json;
const out = $input.first().json;
const steps = Array.isArray(out.intermediateSteps) ? out.intermediateSteps : [];

// Tool observations arrive as a JSON string, an object, or wrapped content blocks, depending on the n8n version.
const unwrap = (o, depth = 0) => {
  if (depth > 4 || o === null || o === undefined) return null;
  if (typeof o === 'string') {
    try { return unwrap(JSON.parse(o), depth + 1); } catch (e) { return null; }
  }
  if (Array.isArray(o)) {
    const texts = o.map((x) => (x && typeof x.text === 'string' ? x.text : null)).filter(Boolean);
    if (texts.length) return unwrap(texts.join(''), depth + 1);
    return o.length === 1 ? unwrap(o[0], depth + 1) : null;
  }
  if (typeof o === 'object') {
    if (typeof o.ok === 'boolean') return o;
    for (const k of ['response', 'data', 'output', 'result', 'body', 'text', 'content', 'json']) {
      if (o[k] !== undefined) { const r = unwrap(o[k], depth + 1); if (r) return r; }
    }
  }
  return null;
};
const preview = (o) => { try { return (typeof o === 'string' ? o : JSON.stringify(o)).slice(0, 300); } catch (e) { return ''; } };

// Evidence comes straight from tool results, so numbers shown to the user are never LLM-transcribed.
const toolCalls = [];
const evidence = [];
for (const s of steps) {
  const a = (s && s.action) || {};
  const obs = unwrap(s && s.observation);
  const ok = !!(obs && obs.ok === true);
  toolCalls.push({
    tool: a.tool || 'unknown',
    input: a.toolInput === undefined ? null : a.toolInput,
    ok,
    error: ok ? null : ((obs && obs.error) || 'Tool response was missing or unreadable.'),
    ...(obs ? {} : { raw_preview: preview(s && s.observation) }),
  });
  if (ok && Array.isArray(obs.rows)) {
    evidence.push({
      tool: a.tool || 'unknown',
      columns: Array.isArray(obs.columns) ? obs.columns : (obs.rows[0] ? Object.keys(obs.rows[0]) : []),
      rows: obs.rows.slice(0, 50),
      total_rows: obs.total_matches ?? obs.row_count ?? obs.rows.length,
      truncated: !!obs.truncated || obs.rows.length > 50,
    });
  }
}

const raw = typeof out.output === 'string' ? out.output : JSON.stringify(out.output ?? '');
let parsed = null;
try {
  const t = raw.replace(/^```(?:json)?\s*/i, '').replace(/```\s*$/, '').trim();
  const i = t.indexOf('{');
  const j = t.lastIndexOf('}');
  parsed = JSON.parse(i >= 0 && j > i ? t.slice(i, j + 1) : t);
} catch (e) {
  parsed = null;
}

const VALID = ['answered', 'partial', 'needs_clarification', 'cannot_answer'];
const warnings = [];
const okCalls = toolCalls.filter((t) => t.ok).length;
let status = parsed && VALID.includes(parsed.status) ? parsed.status : null;
let answer = parsed && typeof parsed.answer === 'string' ? parsed.answer.trim() : raw.trim();
const assumptions = parsed && Array.isArray(parsed.assumptions) ? parsed.assumptions.filter((x) => typeof x === 'string').slice(0, 10) : [];
const missing = parsed && Array.isArray(parsed.missing) ? parsed.missing.slice(0, 10) : [];

if (!status) {
  status = okCalls > 0 ? 'answered' : 'cannot_answer';
  warnings.push('agent_output_not_valid_json');
}

// Guard: with no successful tool result, any figure not found in the schema or question is unbacked.
if (okCalls === 0 && status === 'answered') {
  const known = (JSON.stringify(ctx.schema_context) + ' ' + ctx.question).replace(/,/g, '');
  const nums = (answer.match(/\d[\d,]*(?:\.\d+)?/g) || []).map((n) => n.replace(/,/g, ''));
  if (nums.some((n) => !known.includes(n))) {
    status = 'cannot_answer';
    answer = 'I could not confirm a result for this with the dataset tools, so I will not give a number. Try rephrasing the question or naming the columns you want me to use.';
    missing.push({ type: 'tool_error', detail: 'The draft answer contained figures that no tool result supported.' });
    warnings.push('unbacked_numbers_blocked');
  }
}

if (toolCalls.length > cfg.max_tool_calls) warnings.push('tool_call_budget_exceeded');

return [{
  json: {
    http_status: 200,
    response: {
      ok: true,
      dataset_id: ctx.dataset_id,
      request_id: String($execution.id),
      status,
      answer,
      assumptions,
      missing,
      evidence,
      tool_calls: toolCalls,
      meta: { tool_call_count: toolCalls.length, max_tool_calls: cfg.max_tool_calls, warnings },
    },
  },
}];