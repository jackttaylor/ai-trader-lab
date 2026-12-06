/* Settings page: load, live-preview appearance, save to the server. */
const $ = (s) => document.querySelector(s);
const sf = $("#sf");
let current = null, defaults = null;
const BOOL = ["log_scale", "show_buy_hold", "follow_latest", "auto_open_browser"];
const RADIOS = ["theme", "density", "font_scale", "clock", "marker_labels", ...BOOL];

function fill(s) {
  for (const k of RADIOS) {
    const v = String(s[k]);
    sf.querySelectorAll(`[name=${k}]`).forEach((r) => (r.checked = r.value === v || (k === "font_scale" && Number(r.value) === Number(v))));
  }
  sf.port.value = s.port;
  sf.paper_cash.value = s.paper_cash ?? 10000;
  sf.paper_poll_seconds.value = s.paper_poll_seconds ?? 0;
  for (const [k, v] of Object.entries(s.launch || {})) { const el = sf[`l_${k}`]; if (el) el.value = v ?? ""; }
}

function read() {
  const out = {};
  for (const k of RADIOS) {
    const r = sf.querySelector(`[name=${k}]:checked`);
    if (!r) continue;
    out[k] = BOOL.includes(k) ? r.value === "true" : k === "font_scale" ? Number(r.value) : r.value;
  }
  out.port = Number(sf.port.value) || 8765;
  out.paper_cash = Number(sf.paper_cash.value) || 10000;
  out.paper_poll_seconds = Number(sf.paper_poll_seconds.value) || 0;
  out.launch = {};
  for (const k of Object.keys(defaults.launch)) {
    const el = sf[`l_${k}`];
    out.launch[k] = el.type === "number" ? (el.value === "" ? null : Number(el.value)) : el.value;
  }
  return out;
}

const preview = () => window.applySiteSettings({ ...current, ...read() }, false);

sf.addEventListener("change", (e) => { if (RADIOS.includes(e.target.name)) preview(); $("#saved").textContent = "Unsaved changes"; });
sf.addEventListener("submit", async (e) => {
  e.preventDefault();
  const r = await fetch("/api/settings", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(read()) });
  current = (await r.json()).settings;
  window.applySiteSettings(current);
  $("#saved").textContent = "✓ Saved";
});
$("#reset").addEventListener("click", () => { fill(defaults); preview(); $("#saved").textContent = "Defaults loaded, press Save to keep"; });

fetch("/api/settings").then((r) => r.json()).then((d) => { current = d.settings; defaults = d.defaults; fill(current); });
window.siteClock($("#clock"));
