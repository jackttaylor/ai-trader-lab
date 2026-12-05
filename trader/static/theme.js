/* Optional visual themes: add ?theme=glass|graphite|field to any page (remembered); ?theme=osint resets. */
(function () {
  const q = new URLSearchParams(location.search).get("theme");
  if (q) q === "osint" ? localStorage.removeItem("theme") : localStorage.setItem("theme", q);
  const t = localStorage.getItem("theme");
  if (t && /^[a-z]+$/.test(t)) {
    document.write(`<link rel="stylesheet" href="/static/themes/${t}.css">`);
    document.documentElement.dataset.theme = t;
  }
})();
