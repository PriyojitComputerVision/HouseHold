/* Loaded as a classic (blocking) script in <head> so the saved zoom level and theme
   apply before the first paint: no jumping text for the user. Only preferences live in
   localStorage — never tokens or personal data. */
(function () {
  "use strict";
  var MIN = 0.8, MAX = 1.5, STEP = 0.1, KEY = "hc_zoom", THEME = "hc_theme";
  var root = document.documentElement;

  function clamp(v) { return Math.min(MAX, Math.max(MIN, Math.round(v * 10) / 10)); }
  function read() {
    var v = parseFloat(localStorage.getItem(KEY) || "1");
    return isFinite(v) ? clamp(v) : 1;
  }
  function apply(v) {
    v = clamp(v);
    root.style.setProperty("--zoom", String(v));
    root.classList.toggle("zoom-large", v >= 1.3);
    try { localStorage.setItem(KEY, String(v)); } catch (e) { /* private mode */ }
    document.querySelectorAll("[data-zoom-out]").forEach(function (o) { o.textContent = Math.round(v * 100) + "%"; });
    window.dispatchEvent(new CustomEvent("hc:zoom", { detail: v }));
    return v;
  }
  function theme(t) {
    if (t) { try { localStorage.setItem(THEME, t); } catch (e) { /* ignore */ } }
    t = t || localStorage.getItem(THEME) || (window.matchMedia && matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
    root.setAttribute("data-theme", t);
    window.dispatchEvent(new CustomEvent("hc:theme", { detail: t }));
    return t;
  }

  root.style.setProperty("--zoom", String(read()));
  root.classList.toggle("zoom-large", read() >= 1.3);
  theme();

  window.HCZoom = {
    get: read,
    set: apply,
    inc: function () { return apply(read() + STEP); },
    dec: function () { return apply(read() - STEP); },
    reset: function () { return apply(1); },
    theme: theme,
  };

  // Ctrl/Cmd + (+ / - / 0) use our zoom so the layout stays consistent.
  document.addEventListener("keydown", function (e) {
    if (!(e.ctrlKey || e.metaKey) || e.altKey) return;
    if (e.key === "+" || e.key === "=") { e.preventDefault(); window.HCZoom.inc(); }
    else if (e.key === "-" || e.key === "_") { e.preventDefault(); window.HCZoom.dec(); }
    else if (e.key === "0") { e.preventDefault(); window.HCZoom.reset(); }
  });
})();
