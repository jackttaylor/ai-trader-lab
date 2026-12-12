/* Your code: paste a backtesting.py Strategy, backtest it, optionally validate and paper trade it. */
const LC = LightweightCharts;
const $ = (s) => document.querySelector(s);
const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const fmt = (v, d = 2) => (v === null || v === undefined ? "–" : Number(v).toFixed(d));
const pct = (v) => (v == null ? "–" : (v > 0 ? "+" : "") + fmt(v, 1) + "%");
const cls = (v) => (v > 0 ? "pos" : v < 0 ? "neg" : "");
const DRAFT = "code-draft", GRID = "code-grid";

const EXAMPLE = `from backtesting import Strategy
from backtesting.lib import crossover


class SmaCross(Strategy):
    fast = 10
    slow = 40

    def init(self):
        close = self.data.Close
        self.ma_fast = self.I(SMA, close, self.fast)
        self.ma_slow = self.I(SMA, close, self.slow)

    def next(self):
        if crossover(self.ma_fast, self.ma_slow):
            self.position.close()
            self.buy()
        elif crossover(self.ma_slow, self.ma_fast):
            self.position.close()
`;

let checked = null;      // last /api/code/check result
let session = null, token = null, watching = false;

// ---- editor ------------------------------------------------------------
const ed = $("#code");
ed.value = localStorage.getItem(DRAFT) || "";
ed.addEventListener("keydown", (e) => {
  if (e.key !== "Tab") return;
  e.preventDefault();
  const { selectionStart: a, selectionEnd: b, value } = ed;
  ed.value = value.slice(0, a) + "    " + value.slice(b);
  ed.selectionStart = ed.selectionEnd = a + 4;
});
let saveT;
ed.addEventListener("input", () => {
  clearTimeout(saveT);
  saveT = setTimeout(() => { localStorage.setItem(DRAFT, ed.value); $("#saved").textContent = "DRAFT SAVED"; }, 400);
  if (checked) { checked = null; $("#p-tag").textContent = "CODE CHANGED · CHECK AGAIN"; }
});
$("#example").onclick = () => { ed.value = EXAMPLE; ed.dispatchEvent(new Event("input")); check(); };

// ---- check -------------------------------------------------------------
async function check() {
  $("#check-err").textContent = ""; $("#check-ok").textContent = ""; $("#dropped").innerHTML = "";
  const r = await (await fetch("/api/code/check", { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ code: ed.value }) })).json();
  if (!r.ok) { checked = null; $("#check-err").textContent = "✕ " + r.error; renderParams([]); return null; }
  checked = r;
  $("#check-ok").textContent = `✓ Strategy class ${r.class_name} · ${r.params.length} numeric param(s)` +
    (r.notes.length ? " · " + r.notes.join(" · ") : "");
  $("#dropped").innerHTML = r.dropped.length ? r.dropped.map((l) => `<li title="${esc(l)}">skipped: ${esc(l)}</li>`).join("") : "";
  renderParams(r.params);
  return r;
}
$("#check").onclick = check;

function renderParams(params) {
  const saved = JSON.parse(localStorage.getItem(GRID) || "{}");
  $("#p-tag").textContent = params.length ? `${params.length} FOUND` : checked ? "NONE (CLASS-LEVEL NUMBERS ONLY)" : "CHECK CODE FIRST";
  $("#params tbody").innerHTML = params.map((p) => `<tr><td>${esc(p.name)}</td><td class="num">${esc(p.default)}</td>
    <td><input data-p="${esc(p.name)}" value="${esc(saved[p.name] || "")}" placeholder="${esc(p.default)}"></td></tr>`).join("");
  $("#params").querySelectorAll("input").forEach((i) => i.addEventListener("input", () => {
    localStorage.setItem(GRID, JSON.stringify(grid()));
  }));
}
const grid = () => Object.fromEntries([...$("#params").querySelectorAll("input")].map((i) => [i.dataset.p, i.value.trim()]));

// ---- sessions / defaults ------------------------------------------------
async function loadSessions() {
  const { sessions, running } = await (await fetch("/api/sessions")).json();
  const sel = $("#session"), cur = sel.value;
  sel.innerHTML = `<option value="">New session</option>` + sessions.map((s) =>
    `<option value="${esc(s.id)}">${esc(s.id)} · ${esc(s.data)} · ${s.iterations} run(s)</option>`).join("");
  sel.value = cur;
  if (running && !watching) { $("#run-err").textContent = `Session ${running} is running. Wait for it or stop it from the dashboard.`; }
}
$("#session").onchange = () => document.querySelectorAll(".ds").forEach((l) => l.classList.toggle("hidden", !!$("#session").value));
const togglePaper = () => document.querySelectorAll(".pp").forEach((l) => l.classList.toggle("hidden", !$("#paper").checked));
$("#paper").onchange = togglePaper;

(async () => {
  try {
    const { settings } = await (await fetch("/api/settings")).json();
    const L = settings.launch || {}, f = $("#form");
    for (const k of ["data", "start", "end", "interval", "oos", "holdout", "cash", "commission", "spread_bps", "slippage_bps"])
      if (L[k] != null && f.elements[k]) f.elements[k].value = L[k];
    $("#paper_cash").placeholder = settings.paper_cash ?? 10000;
  } catch (e) { /* defaults in the HTML */ }
  togglePaper();
  await loadSessions();
  if (ed.value.trim()) check();
})();

// ---- run ---------------------------------------------------------------
$("#run").onclick = async () => {
  $("#run-err").textContent = "";
  if (!(checked || (await check()))) { $("#run-err").textContent = "Fix the code first (see [C-01])."; return; }
  const f = new FormData($("#form"));
  const num = (k) => (f.get(k) === "" ? undefined : Number(f.get(k)));
  const body = {
    code: ed.value, name: f.get("name") || "", grid: grid(), session: f.get("session") || null,
    data: f.get("data"), start: f.get("start") || null, end: f.get("end") || null, interval: f.get("interval"),
    oos: num("oos"), holdout: num("holdout"), cash: num("cash"), commission: num("commission"),
    spread_bps: num("spread_bps"), slippage_bps: num("slippage_bps"),
    validate_run: $("#validate").checked, paper: $("#paper").checked,
    paper_symbol: $("#paper_symbol").value.trim() || null,
    paper_cash: $("#paper_cash").value ? Number($("#paper_cash").value) : null,
  };
  $("#run").disabled = true;
  const res = await fetch("/api/code/run", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const r = await res.json();
  if (!res.ok) { $("#run").disabled = false; $("#run-err").textContent = "✕ " + (r.detail?.[0]?.msg || r.detail || res.statusText); return; }
  session = r.session; token = r.token; watching = true;
  resetResult();
  $("#to-dash").href = `/dashboard?session=${encodeURIComponent(session)}`;
  setTimeout(poll, 800);
};

function resetResult() {
  for (const id of ["t-sharpe", "t-ret", "t-bh", "t-dd", "t-trades", "t-is", "t-grade"]) $("#" + id).textContent = "–";
  $("#r-err").textContent = ""; $("#r-params").textContent = "";
  ["#l-dash", "#l-report", "#l-paper"].forEach((s) => $(s).classList.add("hidden"));
  eqLine.setData([]); bhLine.setData([]);
}

async function poll() {
  const s = await (await fetch(`/api/state?session=${encodeURIComponent(session)}`)).json();
  const done = s.manual_last?.token === token || s.status === "crashed";
  $("#run-pill").textContent = done ? (s.status === "crashed" ? "crashed" : "done") : s.phase || s.status;
  $("#run-pill").classList.toggle("running", !done);
  $("#phase").textContent = done ? `Session ${session} · run #${s.iteration}` : `${(s.phase || s.status || "").toUpperCase()} · ${s.phase_detail || ""}`;
  $("#r-tag").textContent = session;
  if (!done) { setTimeout(poll, 1000); return; }
  watching = false; $("#run").disabled = false;
  await showResult(s);
  loadSessions();
}

async function showResult(s) {
  const n = s.manual_last?.n ?? s.iteration, it = (s.iterations || []).find((x) => x.n === n) || {};
  const o = it.out_of_sample || {}, i = it.in_sample || {}, v = it.validation || {};
  $("#r-title").textContent = `#${n} ${it.name || "Result"}`;
  $("#t-sharpe").innerHTML = `<span class="${cls(o.sharpe)}">${fmt(o.sharpe)}</span>`;
  $("#t-ret").innerHTML = `<span class="${cls(o.return_pct)}">${pct(o.return_pct)}</span>`;
  $("#t-bh").textContent = pct(o.buy_hold_pct);
  $("#t-dd").textContent = o.max_dd_pct == null ? "–" : fmt(o.max_dd_pct, 1) + "%";
  $("#t-trades").textContent = o.trades ?? "–";
  $("#t-is").textContent = fmt(i.sharpe);
  $("#t-grade").innerHTML = v.grade ? `<span class="grade g${esc(v.grade)}">${esc(v.grade)}</span> ${v.passed}/${v.total}` : "–";
  $("#k-sharpe").textContent = fmt(o.sharpe);
  $("#k-grade").textContent = v.grade || "–";
  const p = it.best_params || {};
  $("#r-params").textContent = Object.keys(p).length ? "BEST: " + Object.entries(p).map(([k, x]) => `${k}=${x}`).join(" ") : "";
  const errs = [it.error, v.error, s.manual_last?.paper_error && "Paper: " + s.manual_last.paper_error, s.status === "crashed" && "Run crashed, see the dashboard log"].filter(Boolean);
  $("#r-err").textContent = errs.join("\n");
  const dash = $("#l-dash"); dash.href = `/dashboard?session=${encodeURIComponent(session)}`; dash.classList.remove("hidden");
  if (it.has_report) { const a = $("#l-report"); a.href = `/reports/${n}?session=${encodeURIComponent(session)}`; a.classList.remove("hidden"); }
  if (s.manual_last?.paper) { const a = $("#l-paper"); a.href = `/paper?id=${encodeURIComponent(s.manual_last.paper)}`; a.classList.remove("hidden"); }
  try {
    const d = await (await fetch(`/api/iterations/${n}?session=${encodeURIComponent(session)}`)).json();
    const ch = d.result?.chart;
    if (ch) {
      eqLine.setData(ch.equity.filter((x) => x.value != null));
      bhLine.setData(ch.buy_hold.filter((x) => x.value != null));
      chart.timeScale().fitContent();
    }
  } catch (e) { /* chart is optional */ }
}

// ---- chart -------------------------------------------------------------
const chart = LC.createChart($("#eq"), {
  autoSize: true,
  layout: { background: { color: css("--bg") }, textColor: css("--text-secondary"), fontSize: 10, fontFamily: css("--mono"), attributionLogo: false },
  grid: { vertLines: { color: css("--chart-grid") }, horzLines: { color: css("--chart-grid") } },
  rightPriceScale: { borderColor: css("--border") },
  timeScale: { borderColor: css("--border") },
});
const moneyFmt = { type: "price", precision: 0, minMove: 1 };
const eqLine = chart.addSeries(LC.LineSeries, { color: css("--series-1"), lineWidth: 2, priceLineVisible: false, priceFormat: moneyFmt });
const bhLine = chart.addSeries(LC.LineSeries, { color: css("--benchmark"), lineWidth: 2, lineStyle: LC.LineStyle.Dashed, priceLineVisible: false, priceFormat: moneyFmt });

setInterval(() => { $("#clock").textContent = new Date().toLocaleTimeString(); }, 1000);
