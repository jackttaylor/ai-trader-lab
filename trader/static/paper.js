/* Paper desk: follow strategies on live prices with fake money. */
const LC = LightweightCharts;
const $ = (s) => document.querySelector(s);
const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const fmt = (v, d = 2) => (v === null || v === undefined ? "–" : Number(v).toFixed(d));
const money = (v) => (v == null ? "–" : Number(v).toLocaleString(undefined, { maximumFractionDigits: 0 }));
const signCls = (v) => (v > 0 ? "pos" : v < 0 ? "neg" : "");
const pct = (v) => (v == null ? "–" : (v > 0 ? "+" : "") + fmt(v, 2) + "%");

let selected = new URLSearchParams(location.search).get("id");
let pick = null;

const chart = LC.createChart($("#eq"), {
  autoSize: true,
  layout: { background: { color: css("--bg") }, textColor: css("--text-secondary"), fontSize: 10, fontFamily: css("--mono"), attributionLogo: false },
  grid: { vertLines: { color: css("--chart-grid") }, horzLines: { color: css("--chart-grid") } },
  rightPriceScale: { borderColor: css("--border") },
  timeScale: { borderColor: css("--border"), timeVisible: true, minBarSpacing: 0.01 },
});
const moneyFmt = { type: "price", precision: 0, minMove: 1 };
const eqLine = chart.addSeries(LC.LineSeries, { color: css("--series-1"), lineWidth: 2, priceLineVisible: false, priceFormat: moneyFmt });
const bhLine = chart.addSeries(LC.LineSeries, { color: css("--benchmark"), lineWidth: 2, lineStyle: LC.LineStyle.Dashed, priceLineVisible: false, priceFormat: moneyFmt });
const fillMarks = LC.createSeriesMarkers(eqLine, []);

function statusPill(a) {
  const s = a.status === "running" && !a.alive ? "stalled" : a.status;
  return `<span class="pill ${s === "running" ? "running" : ""}">${esc(s)}</span>${a.error ? ` <span class="neg" title="${esc(a.error)}">⚠</span>` : ""}`;
}

async function loadAccounts() {
  const { accounts } = await (await fetch("/api/paper")).json();
  $("#acc-empty").style.display = accounts.length ? "none" : "";
  $("#acc-count").textContent = accounts.length ? `${accounts.length} ACCOUNT${accounts.length > 1 ? "S" : ""}` : "";
  const running = accounts.filter((a) => a.status === "running");
  $("#k-running").textContent = running.length;
  const eq = accounts.reduce((s, a) => s + a.equity, 0), start = accounts.reduce((s, a) => s + a.cash_start, 0);
  $("#k-equity").textContent = accounts.length ? money(eq) : "–";
  $("#k-pnl").innerHTML = accounts.length ? `<span class="${signCls(eq - start)}">${eq - start >= 0 ? "+" : ""}${money(eq - start)}</span>` : "–";
  if (!selected && accounts.length) selected = accounts[0].id;
  $("#accounts tbody").innerHTML = accounts.map((a) => `<tr data-id="${esc(a.id)}" class="${a.id === selected ? "sel" : ""}">
    <td>#${a.n} ${esc(a.name)}${a.grade ? ` <span class="grade g${a.grade}">${a.grade}</span>` : ""}</td>
    <td>${esc(a.symbol)} <span class="mode ${a.mode}">${a.mode === "live" ? "LIVE" : "REPLAY"}</span></td>
    <td>${statusPill(a)}</td>
    <td class="num ${signCls(a.return_pct)}"><b>${fmt(a.return_pct)}</b></td>
    <td class="num muted">${fmt(a.buy_hold_pct)}</td>
    <td class="num">${a.target_exposure == null ? "–" : Math.round(a.target_exposure * 100) + "%"}</td></tr>`).join("");
  document.querySelectorAll("#accounts tbody tr").forEach((tr) => tr.addEventListener("click", () => {
    selected = tr.dataset.id; history.replaceState(null, "", `?id=${encodeURIComponent(selected)}`); refresh(true);
  }));
}

let lastLen = -1;
async function loadDetail(fit) {
  if (!selected) return;
  const r = await fetch(`/api/paper/${encodeURIComponent(selected)}`);
  if (!r.ok) return;
  const d = await r.json();
  $("#d-title").textContent = `#${d.n} ${d.name} on ${d.symbol}`;
  $("#d-tag").innerHTML = `${d.mode === "live" ? "LIVE PRICES" : "REPLAY OF HOLDOUT"} · ${esc(d.interval)} BARS · CHECK EVERY ${d.poll_seconds}s`;
  $("#t-equity").textContent = money(d.equity);
  $("#t-ret").innerHTML = `<span class="${signCls(d.return_pct)}">${pct(d.return_pct)}</span>`;
  const vs = d.return_pct - d.buy_hold_pct;
  $("#t-vs").innerHTML = `<span class="${signCls(vs)}">${pct(vs)}</span>`;
  $("#t-expo").textContent = d.target_exposure == null ? "–" : `${Math.round(d.target_exposure * 100)}%`;
  $("#t-price").textContent = d.last_price == null ? "–" : fmt(d.last_price, d.last_price < 10 ? 4 : 2);
  $("#t-fills").textContent = d.fills;
  const when = d.last_tick ? new Date(d.last_tick).toLocaleTimeString() : "–";
  $("#d-meta").textContent = `LAST CHECK ${when} · LAST BAR ${d.last_bar || "–"} · PARAMS ${JSON.stringify(d.params)}`;
  $("#d-err").textContent = d.error ? `Last check failed: ${d.error}` : d.note || "";
  $("#d-dash").href = `/dashboard?session=${encodeURIComponent(d.session)}`;
  $("#d-dash").textContent = `Session ${d.session} ▸`;
  $("#stop").disabled = d.status !== "running";
  $("#resume").disabled = d.status === "running" || d.status === "finished";
  const pts = d.equity_curve || [];
  eqLine.setData(pts.map((p) => ({ time: p.time, value: p.value })));
  bhLine.setData(pts.map((p) => ({ time: p.time, value: p.bh })));
  const tOf = (f) => (d.mode === "replay" ? Math.floor(new Date(f.time.replace(" ", "T") + "Z") / 1000) : Math.floor(new Date(f.at) / 1000));
  const times = new Set(pts.map((p) => p.time));
  const marks = (d.fills_list || []).map((f) => ({ time: tOf(f), position: f.side === "BUY" ? "belowBar" : "aboveBar",
    color: f.side === "BUY" ? css("--up") : css("--down"), shape: f.side === "BUY" ? "arrowUp" : "arrowDown", text: f.side[0] }))
    .filter((m) => times.has(m.time)).sort((a, b) => a.time - b.time);
  fillMarks.setMarkers(marks);
  if (fit || pts.length !== lastLen) chart.timeScale().fitContent();
  lastLen = pts.length;
  $("#fills tbody").innerHTML = (d.fills_list || []).slice().reverse().map((f) => `<tr><td class="muted">${esc(f.time)}</td>
    <td class="${f.side === "BUY" ? "pos" : "neg"}">${f.side}</td><td class="num">${fmt(f.qty, 4)}</td><td class="num">${fmt(f.price, 2)}</td>
    <td class="num muted">${fmt(f.fee, 2)}</td><td class="num">${Math.round(f.exposure * 100)}%</td></tr>`).join("")
    || `<tr><td colspan="6" class="muted">No fills yet: the strategy hasn't asked for a position.</td></tr>`;
}

async function refresh(fit) {
  try { await loadAccounts(); await loadDetail(fit); } catch (e) { /* server restarting */ }
}

async function control(action) {
  await fetch(`/api/paper/${encodeURIComponent(selected)}/${action}`, { method: "POST" });
  refresh();
}
$("#stop").addEventListener("click", () => control("stop"));
$("#resume").addEventListener("click", () => control("resume"));

async function loadPick() {
  const { top } = await (await fetch("/api/overview?top=30&curves=0")).json();
  $("#pick tbody").innerHTML = top.map((r, i) => `<tr data-i="${i}"><td>#${r.n} ${esc(r.name)}</td><td class="muted">${esc(r.data)}</td>
    <td class="num"><b>${fmt(r.sharpe)}</b></td><td>${r.validation?.grade ? `<span class="grade g${r.validation.grade}">${r.validation.grade}</span>` : `<span class="muted">–</span>`}</td></tr>`).join("")
    || `<tr><td colspan="4" class="muted">No ranked strategies yet. Run a session first.</td></tr>`;
  document.querySelectorAll("#pick tbody tr[data-i]").forEach((tr) => tr.addEventListener("click", () => {
    document.querySelectorAll("#pick tbody tr").forEach((x) => x.classList.remove("sel"));
    tr.classList.add("sel"); pick = top[Number(tr.dataset.i)];
    $("#start-btn").disabled = false;
    $("#start").symbol.placeholder = pick.data.startsWith("builtin:") || pick.data.startsWith("csv:") ? `${pick.data} (replay) or a Yahoo ticker` : pick.data;
  }));
}

$("#start").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!pick) return;
  const f = e.target;
  $("#start-err").textContent = "";
  const r = await fetch("/api/paper", { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session: pick.session, n: pick.n, symbol: f.symbol.value.trim() || null,
      cash: Number(f.cash.value) || null, poll_seconds: Number(f.poll.value) || null }) });
  const j = await r.json();
  if (!r.ok) { $("#start-err").textContent = j.detail || "Could not start"; return; }
  selected = j.id; history.replaceState(null, "", `?id=${encodeURIComponent(selected)}`);
  refresh(true);
});

fetch("/api/settings").then((r) => r.json()).then((d) => { $("#start").cash.value = d.settings.paper_cash ?? 10000; });
window.siteClock($("#clock"));
loadPick();
refresh(true);
setInterval(refresh, 3000);
