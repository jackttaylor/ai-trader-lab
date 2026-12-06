/* Launcher: pick settings and earlier sessions, then start a mission. */
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const fmt = (v, d = 2) => (v === null || v === undefined ? "–" : Number(v).toFixed(d));
const form = $("#form");
let info = { sessions: [], models: {} };
const picked = new Set();

// rough output tokens per iteration by effort (thinking + code); input ~ 3-6K tokens
const OUT_TOKENS = { low: 3000, medium: 6000, high: 12000, xhigh: 20000, max: 30000 };
const MODEL_NOTES = {
  "claude-sonnet-5-5": "Good default: strong at code, half the price of Opus.",
  "claude-opus-5-5": "Sharper research judgement, 2x Sonnet's price.",
  "claude-haiku-5-5": "Very cheap; expect simpler ideas and more code fixes.",
  "claude-fable-5-2": "Most capable, 4x Sonnet's price.",
};

const mode = () => form.mode.value;

function estimate() {
  const m = info.models[form.model.value] || { input: 2, output: 10 };
  const inTok = 2500 + 120 * Number(form.history_window.value || 15);
  const perRun = form.mock.checked ? 0 : (inTok * m.input + OUT_TOKENS[form.effort.value] * m.output) / 1e6;
  const n = Number(form.iterations.value || 0);
  const lim = form.max_cost.value ? ` Spend limit stops it at $${form.max_cost.value}.` : "";
  $("#estimate").textContent = form.mock.checked
    ? "Offline demo: no API cost."
    : `Rough guess: ~$${perRun.toFixed(3)} per run, ~$${(perRun * n).toFixed(2)} for ${n} runs.${lim} Actual spend shows live on the dashboard.`;
  $("#model-note").textContent = MODEL_NOTES[form.model.value] || "";
}

function modeHint() {
  const m = mode();
  const hint = { new: "", seed: "Tick one or more sessions in the archive →", resume: "Tick exactly one session in the archive → (its data settings are reused)" }[m];
  $("#mode-hint").textContent = hint;
  // continuing reuses the session's own data settings
  form.querySelectorAll("[name=data],[name=start],[name=end],[name=interval],[name=oos]").forEach((el) => (el.disabled = m === "resume"));
}

function renderSessions() {
  const s = info.sessions;
  $("#k-sessions").textContent = s.length;
  $("#k-spend").textContent = "$" + s.reduce((a, x) => a + (x.cost_usd || 0), 0).toFixed(2);
  const best = s.map((x) => x.best?.score).filter((v) => v != null);
  $("#k-best").textContent = best.length ? fmt(Math.max(...best)) : "–";
  $("#sessions tbody").innerHTML = s.map((x) => `
    <tr data-id="${esc(x.id)}" class="${picked.has(x.id) ? "picked" : ""}">
      <td class="sel"><input type="checkbox" ${picked.has(x.id) ? "checked" : ""}></td>
      <td>${esc(x.id)}</td>
      <td class="data">${esc(x.data)}${x.interval && x.interval !== "1d" ? " · " + esc(x.interval) : ""}${x.start ? `<br><small class="muted">${esc(x.start)} → ${esc(x.end || "now")}</small>` : ""}</td>
      <td class="muted">${esc((x.model || "").replace("claude-", ""))}</td>
      <td class="num">${x.iterations}</td>
      <td class="num">${x.best ? `${fmt(x.best.score)} <small class="muted">${esc(x.best.name)}</small>` : "–"}</td>
      <td class="num">${fmt(x.cost_usd, 3)}</td>
      <td class="muted">${esc((x.status || "").toUpperCase())}</td>
      <td><a href="/dashboard?session=${encodeURIComponent(x.id)}">VIEW ▸</a></td>
    </tr>`).join("") || `<tr><td colspan="9" class="muted">No sessions yet. Start your first mission on the left.</td></tr>`;
  document.querySelectorAll("#sessions tbody tr[data-id]").forEach((tr) => {
    tr.querySelector("input").addEventListener("change", (e) => {
      const id = tr.dataset.id;
      if (mode() === "resume") picked.clear();
      e.target.checked ? picked.add(id) : picked.delete(id);
      if (picked.size && mode() === "new") form.mode.value = "seed", modeHint();
      renderSessions();
    });
  });
  $("#sel-count").textContent = `${picked.size} SELECTED`;
}

async function refresh() {
  info = await (await fetch("/api/sessions")).json();
  const pill = $("#run-pill"), link = $("#run-link");
  if (info.running) {
    pill.textContent = "running"; pill.className = "pill running";
    link.href = `/dashboard?session=${encodeURIComponent(info.running)}`; link.classList.remove("hidden");
  } else {
    pill.textContent = "idle"; pill.className = "pill"; link.classList.add("hidden");
  }
  renderSessions(); estimate();
}

form.addEventListener("input", estimate);
form.querySelectorAll("[name=mode]").forEach((r) => r.addEventListener("change", () => {
  if (mode() === "resume" && picked.size > 1) { const first = [...picked][0]; picked.clear(); picked.add(first); }
  if (mode() === "new") picked.clear();
  modeHint(); renderSessions();
}));

form.addEventListener("submit", async (e) => {
  e.preventDefault();
  const err = $("#form-error"); err.classList.add("hidden");
  const f = new FormData(form);
  const num = (k) => (f.get(k) === "" || f.get(k) === null ? null : Number(f.get(k)));
  const body = {
    mode: mode(), sessions: [...picked],
    data: form.data.value.trim(), start: form.start.value || null, end: form.end.value || null,
    interval: form.interval.value, oos: Number(form.oos.value),
    model: f.get("model"), effort: f.get("effort"), max_tokens: num("max_tokens"),
    history_window: num("history_window"), repair_attempts: num("repair_attempts"),
    mock: form.mock.checked, iterations: num("iterations"), max_cost: num("max_cost"),
    cash: num("cash"), commission: num("commission"),
    holdout: num("holdout"), validate_top: num("validate_top"), spread_bps: num("spread_bps"),
    slippage_bps: num("slippage_bps"), wf_windows: num("wf_windows"),
    assets: form.assets.value.split(",").map((a) => a.trim()).filter(Boolean),
  };
  const btn = form.querySelector("button.go");
  btn.disabled = true; btn.textContent = "▶ LOADING DATA…";
  try {
    const r = await fetch("/api/start", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const j = await r.json();
    if (!r.ok) throw new Error(typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail));
    location.href = `/dashboard?session=${encodeURIComponent(j.session)}`;
  } catch (ex) {
    err.textContent = "Could not start: " + ex.message; err.classList.remove("hidden");
    btn.disabled = false; btn.textContent = "▶ START MISSION";
  }
});

window.siteClock($("#clock"));
modeHint(); refresh(); setInterval(refresh, 5000);

/* ---------- overview visuals ---------- */
const SERIES = ["#338ced", "#e76624", "#00a888"]; // validated categorical slots 1-3 (dark)
const GRID = () => getComputedStyle(document.documentElement).getPropertyValue("--chart-grid").trim() || "#0f1215";
const LC = window.LightweightCharts;
const cssv = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
let eqChart = null, eqSeries = [];

function ensureEqChart() {
  if (eqChart) return;
  eqChart = LC.createChart($("#eq-chart"), {
    autoSize: true,
    layout: { background: { color: cssv("--bg") }, textColor: cssv("--text-secondary"), fontSize: 10, fontFamily: cssv("--mono"), attributionLogo: false },
    grid: { vertLines: { color: GRID() }, horzLines: { color: GRID() } },
    rightPriceScale: { borderColor: cssv("--border") },
    // strategies can come from different markets and years, so the x-axis is "bars since out-of-sample start"
    timeScale: { borderColor: cssv("--border"), minBarSpacing: 0.01, tickMarkFormatter: (t) => `+${Math.round(t / 86400)}` },
    localization: { timeFormatter: (t) => `bar +${Math.round(t / 86400)}` },
  });
  eqChart.subscribeCrosshairMove((p) => {
    const vals = eqSeries.map((s, i) => { const d = p.seriesData?.get(s.series); return d ? `${s.label} ${d.value.toFixed(1)}` : null; }).filter(Boolean);
    $("#eq-legend").dataset.hover = vals.join(" · ");
    renderEqLegend();
  });
}

function renderEqLegend() {
  const hover = $("#eq-legend").dataset.hover;
  $("#eq-legend").innerHTML = eqSeries.map((s) => `<span><i class="swatch ${s.cls}"></i>${esc(s.label)}</span>`).join("")
    + (hover ? `<span class="muted">${esc(hover)}</span>` : "");
}

const byBar = (pts) => pts.map((p, k) => ({ time: (k + 1) * 86400, value: p.value }));

function renderCurves(curves) {
  ensureEqChart();
  eqSeries.forEach((s) => eqChart.removeSeries(s.series));
  eqSeries = [];
  if (!curves.length) { $("#eq-legend").innerHTML = `<span class="muted">No ranked strategies yet.</span>`; return; }
  curves.forEach((c, i) => {
    const series = eqChart.addSeries(LC.LineSeries, { color: SERIES[i], lineWidth: 2, priceLineVisible: false, lastValueVisible: true });
    series.setData(byBar(c.equity));
    eqSeries.push({ series, label: `#${i + 1} ${c.name}`, cls: `s${i + 1}` });
  });
  // buy & hold of the leader for reference (neutral, dashed)
  const bh = eqChart.addSeries(LC.LineSeries, { color: cssv("--benchmark"), lineWidth: 2, lineStyle: LC.LineStyle.Dashed, priceLineVisible: false, lastValueVisible: false });
  bh.setData(byBar(curves[0].buy_hold));
  eqSeries.push({ series: bh, label: `B&H ${curves[0].data}`, cls: "bh" });
  requestAnimationFrame(() => eqChart.timeScale().fitContent());
  renderEqLegend();
}

function renderTop(top) {
  $("#top tbody").innerHTML = top.map((r, i) => `
    <tr data-s="${esc(r.session)}" data-n="${r.n}">
      <td class="rank">${i < 3 ? `<i class="swatch s${i + 1}"></i>` : ""}${i + 1}</td>
      <td>${esc(r.name)}${r.verdict === "promising" ? ' <span class="pos">▲</span>' : ""}</td>
      <td class="muted">${esc(r.data)}</td>
      <td class="num"><b>${fmt(r.sharpe)}</b></td>
      <td class="num ${r.return_pct > r.buy_hold_pct ? "pos" : ""}">${fmt(r.return_pct, 1)}</td>
      <td class="num muted">${fmt(r.buy_hold_pct, 1)}</td>
      <td class="num">${fmt(r.max_dd_pct, 1)}</td>
      <td class="num">${r.trades ?? "–"}</td>
      <td class="num">${fmt(r.validation?.holdout_sharpe)}</td>
      <td>${r.validation?.grade ? `<span class="grade g${esc(r.validation.grade)}">${esc(r.validation.grade)}</span>` : ""}</td>
    </tr>`).join("") || `<tr><td colspan="10" class="muted">No ranked strategies yet. A run needs 8+ out-of-sample trades to rank.</td></tr>`;
  document.querySelectorAll("#top tbody tr[data-s]").forEach((tr) =>
    tr.addEventListener("click", () => (location.href = `/dashboard?session=${encodeURIComponent(tr.dataset.s)}`)));
}

function renderLearning(points) {
  const svg = $("#lc"), W = svg.clientWidth || 800, H = svg.clientHeight || 190;
  const pad = { l: 40, r: 10, t: 10, b: 22 };
  const vals = points.map((p) => p.sharpe).filter((v) => v != null);
  $("#lc-tag").textContent = `${points.length} ITERATIONS`;
  if (!vals.length) { svg.innerHTML = `<text x="${W / 2}" y="${H / 2}" text-anchor="middle">No results yet</text>`; return; }
  const lo = Math.min(0, ...vals), hi = Math.max(0.5, ...vals);
  const x = (i) => pad.l + ((i - 1) / Math.max(1, points.length - 1)) * (W - pad.l - pad.r);
  const y = (v) => pad.t + (1 - (v - lo) / (hi - lo || 1)) * (H - pad.t - pad.b);
  let out = "";
  const ticks = 4;
  for (let k = 0; k <= ticks; k++) {
    const v = lo + ((hi - lo) * k) / ticks;
    out += `<line class="grid" x1="${pad.l}" x2="${W - pad.r}" y1="${y(v)}" y2="${y(v)}"/><text x="${pad.l - 6}" y="${y(v) + 3}" text-anchor="end">${v.toFixed(1)}</text>`;
  }
  out += `<line class="zero" x1="${pad.l}" x2="${W - pad.r}" y1="${y(0)}" y2="${y(0)}"/>`;
  // session boundaries
  points.forEach((p, i) => { if (i > 0 && p.session !== points[i - 1].session) out += `<line class="sess" x1="${x(p.i) - 0.5}" x2="${x(p.i) - 0.5}" y1="${pad.t}" y2="${H - pad.b}"/>`; });
  // best-so-far step line (ranked runs only)
  let best = null, path = "";
  points.forEach((p) => {
    if (p.ranked && p.sharpe != null && (best === null || p.sharpe > best)) {
      path += best === null ? `M${x(p.i)},${y(p.sharpe)}` : `H${x(p.i)}V${y(p.sharpe)}`;
      best = p.sharpe;
    }
  });
  if (path) out += `<path class="best" d="${path}H${x(points.length)}"/>`;
  points.forEach((p) => {
    if (p.sharpe == null) return;
    const hot = p.ranked && p.sharpe === best;
    out += `<circle class="pt ${p.ranked ? "" : "unranked"} ${hot ? "hot" : ""}" cx="${x(p.i)}" cy="${y(p.sharpe)}" r="4"/>`;
    out += `<circle class="hit" cx="${x(p.i)}" cy="${y(p.sharpe)}" r="9" data-i="${p.i - 1}"/>`;
  });
  out += `<text x="${pad.l}" y="${H - 6}">1</text><text x="${W - pad.r}" y="${H - 6}" text-anchor="end">${points.length}</text>`;
  svg.innerHTML = out;
  svg.querySelectorAll(".hit").forEach((c) => {
    const p = points[+c.dataset.i];
    c.addEventListener("mouseenter", () => ($("#lc-hover").textContent = `#${p.i} ${p.name} [${p.data}] Sharpe ${fmt(p.sharpe)}${p.ranked ? "" : " (unranked)"}`));
    c.addEventListener("mouseleave", () => ($("#lc-hover").textContent = ""));
    c.addEventListener("click", () => (location.href = `/dashboard?session=${encodeURIComponent(p.session)}`));
  });
}

let lastOverview = "";
async function refreshOverview() {
  const o = await (await fetch("/api/overview")).json();
  const key = JSON.stringify(o);
  if (key === lastOverview) return;
  lastOverview = key;
  renderTop(o.top); renderCurves(o.curves); renderLearning(o.progress);
}
refreshOverview(); setInterval(refreshOverview, 10000);
window.addEventListener("resize", () => { lastOverview = ""; refreshOverview(); });

/* ---------- launcher defaults from Settings ---------- */
const LAUNCH_FIELDS = ["data", "start", "end", "interval", "oos", "model", "effort", "max_tokens", "history_window",
  "repair_attempts", "iterations", "max_cost", "cash", "commission", "holdout", "validate_top", "spread_bps",
  "slippage_bps", "wf_windows", "assets"];
let defaultsApplied = false, userEdited = false;
form.addEventListener("input", () => (userEdited = true));
function applyLaunchDefaults(set) {
  if (defaultsApplied || userEdited) return;
  defaultsApplied = true;
  const L = set.launch || {};
  for (const k of LAUNCH_FIELDS) if (L[k] !== undefined && form[k]) form[k].value = L[k] ?? "";
  estimate();
  if (eqChart) { const g = GRID(); eqChart.applyOptions({ layout: { background: { color: cssv("--bg") }, textColor: cssv("--text-secondary") }, grid: { vertLines: { color: g }, horzLines: { color: g } } }); }
  lastOverview = ""; refreshOverview();
}
window.addEventListener("site-settings", (e) => applyLaunchDefaults(e.detail));
if (window.SITE_LOADED) applyLaunchDefaults(window.SITE);
$("#save-defaults").addEventListener("click", async () => {
  const launch = {};
  for (const k of LAUNCH_FIELDS) launch[k] = form[k].type === "number" ? (form[k].value === "" ? null : Number(form[k].value)) : form[k].value;
  const r = await fetch("/api/settings", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ launch }) });
  const { settings } = await r.json();
  localStorage.setItem("site-settings", JSON.stringify(settings));
  $("#save-defaults").textContent = "✓ SAVED AS DEFAULTS";
  setTimeout(() => ($("#save-defaults").textContent = "SAVE THESE AS MY DEFAULTS"), 2000);
});

/* grades share the dashboard styles */
