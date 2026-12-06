// Chart.js helpers. Charts are created once and then updated in place (chart.update()),
// so numbers and bars animate smoothly when filters, budgets or what-if sliders change.
/* global Chart */
import { money, toNum } from "./ui.js";

const PALETTE = ["#1f6feb", "#e8590c", "#2f9e44", "#ae3ec9", "#f59f00", "#0c8599", "#d6336c", "#5c7cfa",
  "#66a80f", "#c2255c", "#1098ad", "#f76707", "#7048e8", "#37b24d", "#fab005", "#495057"];
const charts = new Map();

export function color(i, preferred) {
  return preferred && /^#[0-9a-f]{6}$/i.test(preferred) ? preferred : PALETTE[i % PALETTE.length];
}
function cssVar(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}
function themeDefaults() {
  if (!window.Chart) return;
  Chart.defaults.color = cssVar("--muted") || "#5b6579";
  Chart.defaults.borderColor = cssVar("--chart-grid") || "rgba(0,0,0,.08)";
  Chart.defaults.font.family = getComputedStyle(document.body).fontFamily;
  Chart.defaults.font.size = Math.round(13 * (parseFloat(cssVar("--zoom")) || 1));
  Chart.defaults.maintainAspectRatio = false;
  Chart.defaults.animation.duration = 450;
}

function moneyTooltip(ctx) {
  const v = ctx.parsed && typeof ctx.parsed === "object" ? (ctx.parsed.y ?? ctx.parsed.x ?? ctx.parsed) : ctx.parsed;
  const label = ctx.dataset.label || ctx.label || "";
  const total = ctx.chart.config.type === "doughnut" ? ctx.dataset.data.reduce((a, b) => a + (toNum(b) || 0), 0) : 0;
  const share = total ? ` (${((v / total) * 100).toFixed(1)}%)` : "";
  return `${label ? label + ": " : ""}${money(v)}${share}`;
}

/** Create or update a chart on a canvas. `config` = {type, data, options}. */
export function upsert(canvas, config) {
  if (!canvas || !window.Chart) return null;
  themeDefaults();
  const key = canvas.id || canvas;
  const existing = charts.get(key);
  if (existing && existing.config.type === config.type && existing.canvas === canvas) {
    existing.data.labels = config.data.labels;
    // Update datasets in place so Chart.js animates from old to new values.
    config.data.datasets.forEach((ds, i) => {
      if (existing.data.datasets[i]) Object.assign(existing.data.datasets[i], ds);
      else existing.data.datasets.push(ds);
    });
    existing.data.datasets.length = config.data.datasets.length;
    existing.update();
    return existing;
  }
  if (existing) existing.destroy();
  const opts = config.options || {};
  opts.plugins = opts.plugins || {};
  opts.plugins.tooltip = { callbacks: { label: moneyTooltip }, ...(opts.plugins.tooltip || {}) };
  if (config.type !== "doughnut" && config.type !== "pie") {
    opts.scales = opts.scales || {};
    const valueAxis = opts.indexAxis === "y" ? "x" : "y";
    opts.scales[valueAxis] = { beginAtZero: true, ticks: { callback: (v) => money(v, { whole: true }) }, ...(opts.scales[valueAxis] || {}) };
  }
  const chart = new Chart(canvas, { ...config, options: opts });
  charts.set(key, chart);
  return chart;
}

export function destroyAll() {
  charts.forEach((c) => c.destroy());
  charts.clear();
}

// Re-colour axes/text after a theme or zoom change.
function restyle() {
  themeDefaults();
  charts.forEach((c) => {
    c.options.color = Chart.defaults.color;
    for (const s of Object.values(c.options.scales || {})) {
      if (s.ticks) s.ticks.color = Chart.defaults.color;
      if (s.grid) s.grid.color = Chart.defaults.borderColor;
    }
    c.update("none");
  });
}
window.addEventListener("hc:theme", restyle);
window.addEventListener("hc:zoom", restyle);

export function doughnut(canvas, items, { labelKey = "label", valueKey = "amount" } = {}) {
  return upsert(canvas, {
    type: "doughnut",
    data: {
      labels: items.map((i) => `${i.icon ? i.icon + " " : ""}${i[labelKey]}`),
      datasets: [{ data: items.map((i) => toNum(i[valueKey]) || 0), backgroundColor: items.map((i, k) => color(k, i.color)), borderWidth: 1 }],
    },
    options: { plugins: { legend: { position: "bottom", labels: { boxWidth: 12 } } }, cutout: "58%" },
  });
}

export function bars(canvas, labels, datasets, extra = {}) {
  return upsert(canvas, {
    type: "bar",
    data: { labels, datasets: datasets.map((d, i) => ({ backgroundColor: color(i, d.color), borderRadius: 4, ...d })) },
    options: { plugins: { legend: { display: datasets.length > 1, position: "bottom" } }, ...extra },
  });
}

export function line(canvas, labels, datasets, extra = {}) {
  return upsert(canvas, {
    type: "line",
    data: {
      labels,
      datasets: datasets.map((d, i) => ({ borderColor: color(i, d.color), backgroundColor: color(i, d.color) + "33", tension: 0.3, pointRadius: 3, fill: false, ...d })),
    },
    options: { interaction: { mode: "index", intersect: false }, plugins: { legend: { display: datasets.length > 1, position: "bottom" } }, ...extra },
  });
}
