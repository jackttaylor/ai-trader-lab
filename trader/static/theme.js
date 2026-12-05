/* Visual theme. Default: graphite. Add ?theme=glass|field|osint|graphite to any page to switch (remembered). */
(function () {
  const q = new URLSearchParams(location.search).get("theme");
  if (q && /^[a-z]+$/.test(q)) localStorage.setItem("theme", q);
  const t = localStorage.getItem("theme") || "graphite";
  document.documentElement.dataset.theme = t;
  if (t !== "osint") document.write(`<link rel="stylesheet" href="/static/themes/${t}.css">`);
})();
