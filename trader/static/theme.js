/* Applies site settings (theme, density, font size) before the page paints, then syncs with the server.
   ?theme=glass|field|osint|graphite in any URL also works and is saved. */
(function () {
  const KEY = "site-settings";
  let s = {};
  try { s = JSON.parse(localStorage.getItem(KEY) || "{}"); } catch (e) { s = {}; }
  const q = new URLSearchParams(location.search).get("theme");
  if (q && /^[a-z]+$/.test(q)) s.theme = q;
  s.theme = s.theme || "graphite";

  const root = document.documentElement;
  // themed stylesheet link that we can swap later without reloading
  document.write('<link id="theme-css" rel="stylesheet">');

  function apply(set) {
    const link = document.getElementById("theme-css");
    if (link) {
      if (set.theme && set.theme !== "osint") link.href = `/static/themes/${set.theme}.css`;
      else link.removeAttribute("href");
    }
    root.dataset.theme = set.theme || "graphite";
    root.dataset.density = set.density || "comfortable";
    root.style.zoom = set.font_scale && set.font_scale !== 1 ? set.font_scale : "";
  }

  window.SITE = s;
  apply(s);
  window.applySiteSettings = function (set, persist) {
    window.SITE = set;
    apply(set);
    if (persist !== false) localStorage.setItem(KEY, JSON.stringify(set));
    window.dispatchEvent(new CustomEvent("site-settings", { detail: set }));
  };

  fetch("/api/settings").then((r) => r.json()).then(({ settings }) => {
    if (q) { settings.theme = q; fetch("/api/settings", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ theme: q }) }); }
    window.SITE_LOADED = true;
    window.applySiteSettings(settings);
  }).catch(() => {});

  // shared clock helper (local or UTC per settings)
  window.siteClock = function (el) {
    const tick = () => {
      const d = new Date();
      el.textContent = (window.SITE.clock === "utc")
        ? d.toISOString().replace("T", " ").slice(0, 19) + " UTC"
        : d.toLocaleString(undefined, { hour12: false }) + " LOCAL";
    };
    tick(); setInterval(tick, 1000);
  };
})();
