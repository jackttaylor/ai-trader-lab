/* AI Trader Lab dashboard: live view of the research loop. */
const GRID = () => getComputedStyle(document.documentElement).getPropertyValue("--chart-grid").trim() || "#0f1215";
const LC = LightweightCharts;
const $ = (s) => document.querySelector(s);
const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const fmt = (v, d = 2) => (v === null || v === undefined ? "–" : Number(v).toFixed(d));
const signCls = (v) => (v > 0 ? "pos" : v < 0 ? "neg" : "");

const SESSION = new URLSearchParams(location.search).get("session") || "";
const qs = (sep = "?") => (SESSION ? `${sep}session=${encodeURIComponent(SESSION)}` : "");
let state = null;
let selected = null;      // iteration number shown in the centre
let pinned = false;       // user clicked a row: stop auto-following the newest result

/* ---------- charts ---------- */
const chartOpts = () => ({
  autoSize: true,
  layout: { background: { color: css("--bg") }, textColor: css("--text-secondary"), fontSize: 10, fontFamily: css("--mono"), attributionLogo: false },
  grid: { vertLines: { color: GRID() }, horzLines: { color: GRID() } },
  rightPriceScale: { borderColor: css("--border") },
  timeScale: { borderColor: css("--border"), minBarSpacing: 0.01 },
  crosshair: { mode: LC.CrosshairMode.Normal },
});
const priceChart = LC.createChart($("#price-chart"), chartOpts());
const candles = priceChart.addSeries(LC.CandlestickSeries, {
  upColor: css("--up"), downColor: css("--down"), wickUpColor: css("--up"), wickDownColor: css("--down"), borderVisible: false,
});
const tradeMarkers = LC.createSeriesMarkers(candles, []);
const equityChart = LC.createChart($("#equity-chart"), chartOpts());
const moneyFmt = { type: "price", precision: 0, minMove: 1 };
const equity = equityChart.addSeries(LC.LineSeries, { color: css("--series-1"), lineWidth: 2, priceLineVisible: false, priceFormat: moneyFmt });
const buyHold = equityChart.addSeries(LC.LineSeries, { color: css("--benchmark"), lineWidth: 2, lineStyle: LC.LineStyle.Dashed, priceLineVisible: false, priceFormat: moneyFmt });
const splitMarker = LC.createSeriesMarkers(equity, []);

// keep the two charts' time axes in sync
let syncing = false;
const sync = (src, dst) => src.timeScale().subscribeVisibleLogicalRangeChange((r) => {
  if (syncing || !r) return; syncing = true; dst.timeScale().setVisibleLogicalRange(r); syncing = false;
});
sync(priceChart, equityChart); sync(equityChart, priceChart);

// hover readouts
priceChart.subscribeCrosshairMove((p) => {
  const d = p.seriesData?.get(candles);
  const leg = $("#price-legend");
  leg.innerHTML = d ? `O ${fmt(d.open)} &nbsp;H ${fmt(d.high)} &nbsp;L ${fmt(d.low)} &nbsp;C ${fmt(d.close)}` : esc(leg.dataset.note || "");
});
equityChart.subscribeCrosshairMove((p) => {
  const e = p.seriesData?.get(equity), b = p.seriesData?.get(buyHold);
  $("#equity-hover").textContent = e ? `Strategy ${fmt(e.value, 0)} · Buy & hold ${fmt(b?.value, 0)}` : "";
});

/* Trades that overlap in time (pyramiding / scaling in) are merged into one position
   "episode": one entry arrow where the position opens (labelled ×n when several trades
   were stacked) and one exit dot where it is flat again, coloured by the episode's total
   P&L. Text is dropped when markers get dense so the chart stays readable. */
function buildEpisodes(trades) {
  const sorted = [...trades].sort((a, b) => a.entry_time - b.entry_time);
  const eps = [];
  for (const t of sorted) {
    const long = t.size > 0, last = eps.at(-1);
    if (last && last.long === long && t.entry_time <= last.exit) {
      last.n++; last.exit = Math.max(last.exit, t.exit_time); last.pnl += t.pnl || 0;
      last.cost += Math.abs(t.size * t.entry_price);
    } else {
      eps.push({ long, entry: t.entry_time, exit: t.exit_time, n: 1, pnl: t.pnl || 0, cost: Math.abs(t.size * t.entry_price) });
    }
  }
  return eps;
}

function buildMarkers(trades) {
  const eps = buildEpisodes(trades);
  const mode = window.SITE?.marker_labels || "auto";
  const dense = mode === "never" || (mode === "auto" && eps.length > 60);
  const m = [];
  for (const e of eps) {
    m.push({ time: e.entry, position: e.long ? "belowBar" : "aboveBar", color: css("--series-1"),
      shape: e.long ? "arrowUp" : "arrowDown", size: dense ? 0.6 : 1,
      text: dense ? "" : (e.long ? "L" : "S") + (e.n > 1 ? `×${e.n}` : "") });
    m.push({ time: e.exit, position: e.long ? "aboveBar" : "belowBar", color: e.pnl >= 0 ? css("--up") : css("--down"),
      shape: "circle", size: dense ? 0.5 : 0.8,
      text: dense ? "" : `${e.pnl >= 0 ? "+" : ""}${fmt((e.pnl / e.cost) * 100, 1)}%` });
  }
  return { markers: m.sort((a, b) => a.time - b.time), episodes: eps.length };
}

function drawCharts(result) {
  if (!result || !result.ok) {
    $("#price-legend").dataset.note = ""; candles.setData([]); equity.setData([]); buyHold.setData([]); tradeMarkers.setMarkers([]); splitMarker.setMarkers([]);
    return;
  }
  const c = result.chart;
  candles.setData(c.candles);
  equity.setData(c.equity);
  buyHold.setData(c.buy_hold);
  const { markers, episodes } = buildMarkers(c.trades);
  tradeMarkers.setMarkers(markers);
  $("#price-legend").dataset.note = c.trades.length
    ? `${c.trades.length} trades in ${episodes} positions${c.trades_truncated ? " (most recent shown)" : ""}` : "No trades";
  const firstEq = c.equity.find((p) => p.time >= result.split_time);
  splitMarker.setMarkers(firstEq ? [{ time: firstEq.time, position: "aboveBar", color: css("--warn"), shape: "arrowDown", text: "Out-of-sample →" }] : []);
  $("#price-legend").textContent = $("#price-legend").dataset.note;
  priceChart.timeScale().fitContent(); equityChart.timeScale().fitContent();
}

/* ---------- state / header ---------- */
async function loadState() {
  state = await (await fetch("/api/state" + qs())).json();
  const pill = $("#status-pill");
  pill.textContent = state.status || "waiting";
  pill.className = "pill " + (state.status || "");
  $("#phase").textContent = state.status === "running" ? `${state.phase}${state.phase_detail ? " · " + state.phase_detail : ""}` : "";
  $("#kpi-iter").textContent = state.iteration ? `${state.iteration} / ${state.max_iterations}` : "–";
  $("#kpi-best").textContent = state.leaderboard?.length ? fmt(state.leaderboard[0].score) : "–";
  $("#kpi-model").textContent = state.model || "–";
  const u = state.usage;
  $("#kpi-cost").textContent = u ? `$${u.cost_usd.toFixed(3)}` + (state.max_cost ? ` / ${state.max_cost}` : "") : "–";
  $("#tok-tag").textContent = u ? `${u.calls} CALLS · ${(u.input_tokens / 1000).toFixed(1)}K IN · ${(u.output_tokens / 1000).toFixed(1)}K OUT` : "";
  $("#dataset").textContent = state.dataset || "";
  $("#cur-tag").textContent = state.current ? `ITER ${state.current.n} · ${String(state.phase).toUpperCase()}` : "STANDBY";
  $("#hist-count").textContent = `${(state.iterations || []).length} RUNS`;
  $("#sys-line").textContent = state.status === "running" ? "AGENT ONLINE · ALL SYSTEMS OPERATIONAL" : `AGENT ${String(state.status || "offline").toUpperCase()}`;
  renderCurrent(); renderHistory(); renderLessons(); renderRunLog();
  const last = state.iterations?.at(-1);
  const follow = window.SITE?.follow_latest !== false;
  if (last && (selected === null || (follow && !pinned && last.n !== selected))) selectIteration(last.n);
}

function renderCurrent() {
  const c = state.current, last = state.iterations?.at(-1);
  const phase = { proposing: "Claude is reviewing the last run and writing the next strategy", backtesting: "Backtesting: optimising on in-sample data, then testing out-of-sample", idle: "Idle" }[state.phase] || state.phase;
  let html = `<p>${esc(state.status === "running" ? phase : `Session ${state.status || "waiting"}`)}.</p>`;
  if (c) html += `<div class="name">#${c.n} ${esc(c.name)}</div><p class="hyp">${esc(c.hypothesis)}</p>
       <div class="grid">${(c.param_grid || []).map((p) => `${esc(p.name)} ∈ [${p.values.join(", ")}]`).join(" · ")}</div>`;
  else if (last) html += `<p class="muted">Last: #${last.n} ${esc(last.name)}, OOS Sharpe ${fmt(last.out_of_sample?.sharpe)}, ${esc(last.verdict)}.</p>`;
  $("#current").innerHTML = html;
}

function renderHistory() {
  const best = state.leaderboard?.[0]?.n;
  $("#history tbody").innerHTML = [...(state.iterations || [])].reverse().map((it) => {
    const o = it.out_of_sample || {};
    return `<tr data-n="${it.n}" class="${it.n === selected ? "selected" : ""} ${it.n === best ? "best" : ""}">
      <td>${it.n}</td><td>${esc(it.name)}</td>
      <td><span class="verdict ${esc(it.verdict)}">${esc(it.verdict || "")}</span></td>
      <td class="num">${fmt(it.score)}</td>
      <td class="num ${signCls(o.return_pct)}">${fmt(o.return_pct, 1)}</td>
      <td class="num">${fmt(o.max_dd_pct, 1)}</td><td class="num">${fmt(it.cost_usd, 3)}</td></tr>`;
  }).join("") || `<tr><td colspan="7" class="muted">No results yet.</td></tr>`;
  document.querySelectorAll("#history tbody tr[data-n]").forEach((tr) =>
    tr.addEventListener("click", () => { pinned = tr.dataset.n != state.iterations.at(-1).n; selectIteration(+tr.dataset.n); }));
}

function renderLessons() {
  $("#lessons").innerHTML = (state.lessons || []).map((l) => `<li>${esc(l)}</li>`).join("") || `<li class="muted">None yet.</li>`;
}

/* ---------- selected iteration ---------- */
async function selectIteration(n) {
  selected = n;
  document.querySelectorAll("#history tbody tr").forEach((tr) => tr.classList.toggle("selected", +tr.dataset.n === n));
  const r = await fetch(`/api/iterations/${n}` + qs());
  if (!r.ok) return;
  const it = await r.json();
  const p = it.proposal || {}, res = it.result || {}, rev = it.review || {};
  $("#sel-title").textContent = `#${String(n).padStart(3, "0")} // ${(p.strategy_name || "").toUpperCase()}`;
  $("#sel-verdict").innerHTML = rev.verdict ? `<span class="verdict ${esc(rev.verdict)}">${esc(rev.verdict)}</span>` : "";
  $("#code").textContent = p.code || "";
  const qsLink = $("#qs-link");
  qsLink.classList.toggle("hidden", !it.has_report); qsLink.href = `/reports/${n}` + qs();
  drawCharts(res);
  renderMetrics(res);
  renderReview(p, rev, res);
  renderTrades(res);
}

function renderMetrics(res) {
  if (!res.ok) { $("#tab-metrics").innerHTML = `<p class="neg">${esc(res.error || "No result")}</p>`; return; }
  const rows = [["Return %", "return_pct", 1], ["Buy & hold %", "buy_hold_pct", 1], ["CAGR %", "cagr_pct", 1], ["Sharpe", "sharpe", 2],
    ["Sortino", "sortino", 2], ["Calmar", "calmar", 2], ["Max drawdown %", "max_dd_pct", 1], ["Trades", "trades", 0],
    ["Win rate %", "win_rate_pct", 1], ["Profit factor", "profit_factor", 2], ["Exposure %", "exposure_pct", 1], ["SQN", "sqn", 2]];
  const seg = [res.in_sample, res.out_of_sample, res.full];
  $("#tab-metrics").innerHTML = `<p class="muted">Best in-sample params: <code>${esc(JSON.stringify(res.best_params))}</code></p>
    <table><thead><tr><th>Metric</th><th class="num">In-sample</th><th class="num">Out-of-sample</th><th class="num">Full period</th></tr></thead>
    <tbody>${rows.map(([label, k, d]) => `<tr><td>${label}</td>${seg.map((s) => `<td class="num">${fmt(s?.[k], d)}</td>`).join("")}</tr>`).join("")}</tbody></table>`;
}

function renderReview(p, rev, res) {
  const it = state.iterations?.find((x) => x.n === selected) || {};
  const o = res.out_of_sample || {}, i = res.in_sample || {};
  $("#tab-review").innerHTML = `<div class="review">
    <h3>Hypothesis</h3><p>${esc(p.hypothesis)}</p>
    <h3>Evidence</h3><p>OOS Sharpe ${fmt(o.sharpe)} (IS ${fmt(i.sharpe)}) · OOS return ${fmt(o.return_pct, 1)}% vs buy &amp; hold ${fmt(o.buy_hold_pct, 1)}% · max DD ${fmt(o.max_dd_pct, 1)}% · ${o.trades ?? "–"} trades · win ${fmt(o.win_rate_pct, 0)}%</p>
    <h3>Claude's note</h3><p>${esc(it.note || (it.n === state.iterations?.at(-1)?.n ? "Written when the next run is proposed." : "–"))}</p>
    <h3>Cost</h3><p>$${fmt(it.cost_usd, 4)} · ${fmt(it.seconds, 1)}s</p>
    ${res.report_error ? `<p class="muted">QuantStats report failed: ${esc(res.report_error)}</p>` : ""}</div>`;
}

function renderTrades(res) {
  const t = res.chart?.trades || [];
  const d = (s) => new Date(s * 1000).toISOString().slice(0, 10);
  $("#tab-trades").innerHTML = t.length ? `<table><thead><tr><th>Entry</th><th>Exit</th><th class="num">Size</th><th class="num">Entry px</th><th class="num">Exit px</th><th class="num">Return %</th></tr></thead><tbody>
    ${[...t].reverse().map((x) => `<tr><td>${d(x.entry_time)}</td><td>${d(x.exit_time)}</td><td class="num">${x.size}</td><td class="num">${fmt(x.entry_price)}</td><td class="num">${fmt(x.exit_price)}</td><td class="num ${signCls(x.return_pct)}">${fmt(x.return_pct, 2)}</td></tr>`).join("")}</tbody></table>`
    : `<p class="muted">No trades.</p>`;
}

/* ---------- run log: one compact paragraph per run, numbers first ---------- */
function renderRunLog() {
  const its = [...(state.iterations || [])].reverse();
  $("#feed").innerHTML = its.map((it) => {
    const o = it.out_of_sample || {}, i = it.in_sample || {};
    const nums = it.error
      ? `<span class="neg">Failed: ${esc(it.error)}</span>`
      : `OOS Sharpe <b>${fmt(o.sharpe)}</b> (IS ${fmt(i.sharpe)}) · ret ${fmt(o.return_pct, 1)}% vs B&amp;H ${fmt(o.buy_hold_pct, 1)}% · DD ${fmt(o.max_dd_pct, 1)}% · ${o.trades ?? "–"} tr`;
    return `<div class="ev run ${esc(it.verdict)}" data-n="${it.n}">
      <div class="meta">#${String(it.n).padStart(3, "0")} · ${esc(it.name)} · <span class="verdict ${esc(it.verdict)}">${esc(it.verdict)}</span> · $${fmt(it.cost_usd, 3)}</div>
      <div>${nums}</div>${it.note ? `<div class="muted">${esc(it.note)}</div>` : ""}</div>`;
  }).join("") || `<p class="muted">No runs yet.</p>`;
  document.querySelectorAll("#feed .run").forEach((el) => el.addEventListener("click", () => { pinned = true; selectIteration(+el.dataset.n); }));
}

function onEvent(ev) {
  if (["error", "hint", "hint_queued", "control"].includes(ev.type)) flash(ev);
  if (["phase", "result", "note", "usage", "control", "session_end", "hypothesis", "lesson"].includes(ev.type)) scheduleState();
}

function flash(ev) {
  const d = ev.data, msg = typeof d === "string" ? d : d?.message;
  const el = $("#flash");
  el.textContent = `${ev.type.replace("_", " ").toUpperCase()}: ${msg || ""}`.slice(0, 240);
  el.className = "flash " + ev.type;
}

let stateTimer = null;
function scheduleState() { clearTimeout(stateTimer); stateTimer = setTimeout(loadState, 250); }

function connect() {
  let since = 0;
  const open = () => {
    const es = new EventSource(`/api/events?since=${since}` + qs("&"));
    es.onmessage = (m) => { const ev = JSON.parse(m.data); since = ev.seq; onEvent(ev); };
    es.onerror = () => { es.close(); $("#status-pill").textContent = "reconnecting"; setTimeout(open, 2000); };
  };
  open();
}

/* ---------- controls ---------- */
const post = (url, body) => fetch(url + qs(), { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
$("#btn-pause").onclick = () => post("/api/control", { action: "pause" }).then(scheduleState);
$("#btn-resume").onclick = () => post("/api/control", { action: "resume" }).then(scheduleState);
$("#btn-stop").onclick = () => post("/api/control", { action: "stop" }).then(scheduleState);
$("#hint-form").onsubmit = (e) => {
  e.preventDefault();
  const text = $("#hint").value.trim();
  if (text) post("/api/hint", { text }).then(() => ($("#hint").value = ""));
};
document.querySelectorAll(".tabs button").forEach((b) => b.addEventListener("click", () => {
  document.querySelectorAll(".tabs button, .tab").forEach((x) => x.classList.remove("active"));
  b.classList.add("active"); $(`#tab-${b.dataset.tab}`).classList.add("active");
}));

window.siteClock($("#clock"));
loadState().then(connect);
setInterval(loadState, 10000);

/* ---------- site settings that affect charts ---------- */
function applyChartSettings() {
  const S = window.SITE || {};
  const mode = S.log_scale ? LC.PriceScaleMode.Logarithmic : LC.PriceScaleMode.Normal;
  priceChart.priceScale("right").applyOptions({ mode });
  equityChart.priceScale("right").applyOptions({ mode });
  buyHold.applyOptions({ visible: S.show_buy_hold !== false });
  const bhLegend = document.querySelector("#equity-legend .swatch.bh")?.parentElement;
  if (bhLegend) bhLegend.style.display = S.show_buy_hold === false ? "none" : "";
  for (const [c, opts] of [[priceChart, chartOpts()], [equityChart, chartOpts()]]) c.applyOptions({ layout: opts.layout, grid: opts.grid });
  if (selected !== null) selectIteration(selected);
}
window.addEventListener("site-settings", applyChartSettings);
applyChartSettings();
