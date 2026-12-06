// Forecast & tips: published LightGBM model (or a clearly labelled baseline), risk vs budget,
// unusual expenses, and explainable recommendations with their data source.
import { api } from "../api.js";
import { bars } from "../charts.js";
import { initShell, run } from "../shell.js";
import { $, busy, clear, errorText, fmtDate, fmtDateTime, h, money, pill, toast, toNum } from "../ui.js";

const RISK = { low: "On track", medium: "Watch it", high: "Likely over budget", unknown: "No budget set" };

function recCard(r) {
  const sev = { warning: "warning", alert: "danger", danger: "danger", info: "info", success: "success" }[r.severity] || "info";
  return h("div", { class: `alert ${sev}` },
    h("strong", null, r.title), h("p", { style: { margin: ".3rem 0" } }, r.explanation),
    r.suggested_action ? h("p", { style: { margin: ".3rem 0" } }, "👉 ", r.suggested_action) : null,
    h("div", { class: "muted", style: { fontSize: ".85rem" } },
      [r.comparison_period, r.confidence ? `Confidence: ${r.confidence}` : null, `Source: ${r.source}`, fmtDateTime(r.generated_at)].filter(Boolean).join(" · ")));
}

async function load() {
  const p = await api.get("/ml/predictions");
  const s = p.summary;
  clear($("#source"), h("div", { class: `alert ${p.source === "model" ? "success" : "info"}` },
    h("strong", null, p.source === "model" ? "🧠 " : "📏 ", p.source_label), h("div", { class: "muted" }, p.disclaimer)));
  if (!p.has_history) {
    clear($("#summary"), h("div", { class: "empty card" }, "Not enough history yet. Keep adding expenses — forecasts appear after a couple of months."));
    clear($("#cats")); $("#chartCard").hidden = true;
  } else {
    $("#chartCard").hidden = false;
    const risk = s.budget_risk_level || "unknown";
    clear($("#summary"), h("div", { class: "grid cols-3" },
      h("div", { class: "stat" }, h("div", { class: "label" }, `${s.current_month}: spent so far`), h("div", { class: "value" }, money(s.actual_so_far)),
        h("div", { class: "sub" }, `Day ${s.days_elapsed} of ${s.days_in_month}`)),
      h("div", { class: "stat" }, h("div", { class: "label" }, "Expected by month end"), h("div", { class: "value" }, money(s.expected_month_end)),
        h("div", { class: "sub" }, s.budget ? [`Budget ${money(s.budget)} · `, pill(RISK[risk] || risk, risk)] : "No overall budget set")),
      h("div", { class: "stat" }, h("div", { class: "label" }, `Forecast for ${s.next_month}`), h("div", { class: "value" }, money(s.next_month_forecast)),
        h("div", { class: "sub" }, s.next_month_range ? `95% range: ${money(s.next_month_range[0], { whole: true })} – ${money(s.next_month_range[1], { whole: true })}` : "",
          s.range_note ? h("div", null, s.range_note) : null))));
    const top = p.categories.slice(0, 10);
    bars($("#chart"), top.map((c) => c.category), [
      { label: "Spent so far", color: "#9aa6bb", data: top.map((c) => toNum(c.actual_so_far)) },
      { label: "Expected this month", color: "#f59f00", data: top.map((c) => toNum(c.expected_month_end)) },
      { label: `Forecast ${s.next_month}`, color: "#1f6feb", data: top.map((c) => toNum(c.next_month_forecast)) }]);
    clear($("#cats"), h("table", { class: "cards-sm" },
      h("thead", null, h("tr", null, ["Category", "Spent so far", "Expected this month", "Budget", "Status", `Forecast ${s.next_month}`].map((t, i) => h("th", { class: i && i !== 4 ? "num" : "" }, t)))),
      h("tbody", null, p.categories.map((c) => h("tr", null,
        h("td", { "data-label": "Category" }, `${c.icon || ""} ${c.category}`),
        h("td", { class: "num", "data-label": "Spent so far" }, money(c.actual_so_far)),
        h("td", { class: "num", "data-label": "Expected" }, money(c.expected_month_end)),
        h("td", { class: "num", "data-label": "Budget" }, money(c.budget)),
        h("td", { "data-label": "Status" }, pill(RISK[c.risk_level] || c.risk_level, c.risk_level)),
        h("td", { class: "num", "data-label": "Forecast" }, money(c.next_month_forecast),
          c.next_month_range ? h("div", { class: "muted" }, `${money(c.next_month_range[0], { whole: true })}–${money(c.next_month_range[1], { whole: true })}`) : null))))));
  }
  clear($("#anoms"), p.anomalies && p.anomalies.length ? h("table", { class: "cards-sm" },
    h("thead", null, h("tr", null, ["Date", "Item", "Category", "Amount", "Usual"].map((t) => h("th", null, t)))),
    h("tbody", null, p.anomalies.map((a) => h("tr", null, h("td", { "data-label": "Date" }, fmtDate(a.date)),
      h("td", { "data-label": "Item" }, h("a", { href: `/expenses.html?month=${a.date.slice(0, 7)}&highlight=${a.expense_id}` }, a.description)),
      h("td", { "data-label": "Category" }, a.category), h("td", { class: "num", "data-label": "Amount" }, money(a.amount)),
      h("td", { "data-label": "Usual" }, `${a.times_median}× the usual ${money(a.category_median)}`)))))
    : h("p", { class: "muted" }, "Nothing unusual in the last few weeks. 👍"));
}

async function recs(refresh, btn) {
  const fn = () => (refresh ? api.post("/ml/recommendations/refresh") : api.get("/ml/recommendations"));
  try {
    const list = btn ? await busy(btn, fn) : await fn();
    clear($("#recs"), list.length ? list.map(recCard) : h("p", { class: "muted" }, "No tips right now."));
  } catch (e) { toast(errorText(e), "error"); }
}

async function main() {
  await initShell();
  clear($("main"),
    h("div", { class: "page-head" }, h("h1", null, "Forecast & tips")),
    h("div", { id: "source" }),
    h("div", { id: "summary" }),
    h("div", { class: "card", id: "chartCard" }, h("h2", null, "This month and next"), h("div", { class: "chart-box tall" }, h("canvas", { id: "chart", role: "img", "aria-label": "Forecast by category" }))),
    h("div", { class: "card" }, h("h2", null, "By category"), h("div", { id: "cats", class: "table-wrap" })),
    h("div", { class: "card" }, h("div", { class: "card-head" }, h("h2", null, "💡 Tips for you"),
      h("button", { class: "btn small", type: "button", onclick: (e) => recs(true, e.currentTarget) }, "Refresh tips")),
    h("div", { id: "recs" })),
    h("div", { class: "card" }, h("h2", null, "Unusual expenses"), h("p", { class: "muted" }, "Much bigger than usual for their category (compared with the typical amount)."), h("div", { id: "anoms", class: "table-wrap" })));
  await Promise.all([load(), recs(false)]);
}

run(main);
