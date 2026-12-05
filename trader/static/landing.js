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

const tick = () => ($("#clock").textContent = new Date().toISOString().replace("T", " ").slice(0, 19) + " UTC");
tick(); setInterval(tick, 1000);
modeHint(); refresh(); setInterval(refresh, 5000);
