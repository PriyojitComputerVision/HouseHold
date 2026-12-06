// Forecast & tips: published LightGBM model (or a clearly labelled baseline), risk vs budget,
// unusual expenses, and explainable recommendations with their data source.
import { api } from "../api.js";
import { bars } from "../charts.js";
import { initShell, run } from "../shell.js";
import { $, busy, clear, errorText, fmtDate, fmtDateTime, h, money, pill, toast, toNum } from "../ui.js";

// Budget status from the server (LOW / MEDIUM / HIGH / EXCEEDED; nothing when there is no budget).
const RISK = { LOW: ["On track", "ok"], MEDIUM: ["Watch it", "warning"], HIGH: ["Likely over budget", "danger"], EXCEEDED: ["Over budget", "danger"] };
const riskPill = (level) => (RISK[level] ? pill(RISK[level][0], RISK[level][1]) : h("span", { class: "muted" }, "No budget"));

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
    clear($("#summary"), h("div", { class: "grid cols-3" },
      h("div", { class: "stat" }, h("div", { class: "label" }, `${s.current_month}: spent so far`), h("div", { class: "value" }, money(s.actual_so_far)),
        h("div", { class: "sub" }, `Day ${s.days_elapsed} of ${s.days_in_month}`)),
      h("div", { class: "stat" }, h("div", { class: "label" }, "Expected by month end"), h("div", { class: "value" }, money(s.expected_month_end)),
        h("div", { class: "sub" }, s.budget ? [`Budget ${money(s.budget)} · `, riskPill(s.budget_risk_level)] : "No overall budget set")),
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
        h("td", { class: "num", "data-label": "Expected" }, money(c.expected_month_end),
          c.expected_basis === "spent_and_scheduled" ? h("div", { class: "muted" }, "spent + due (no history yet)") : null),
        h("td", { class: "num", "data-label": "Budget" }, money(c.budget)),
        h("td", { "data-label": "Status" }, riskPill(c.risk_level)),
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

// Which months count: "count from" (earlier months are ignored) and individual months to ignore.
// Forecasts, training, tips and the Home trend charts skip them; the expenses are kept. Admins change it.
const monthName = (ym) => new Date(`${ym.slice(0, 7)}-01T00:00:00`).toLocaleDateString("en-IN", { month: "long", year: "numeric" });

async function historyStart(me) {
  const st = await api.get("/analytics/history-start").catch(() => ({ history_start: null, ignored_months: [] }));
  const hs = st.history_start;
  const skip = st.ignored_months || [];
  const isAdmin = me.permissions.includes("users.manage");
  const summary = [hs ? ["Counting from ", h("strong", null, monthName(hs)), ". "] : "Using all months of history. ",
    skip.length ? ["Ignored months: ", h("strong", null, skip.map(monthName).join(", ")), ". "] : ""];
  if (!isAdmin) {
    clear($("#historyStart"), hs || skip.length ? h("p", { class: "muted" }, ...summary, "Those months are left out of forecasts and trend charts (the expenses are still kept).") : null);
    return;
  }
  const thisMonth = new Date().toISOString().slice(0, 7);
  const save = (body, msg) => async (e) => busy(e.currentTarget, async () => {
    try {
      await api.put("/analytics/history-start", body());
      toast(msg, "success");
      historyStart(me); load(); recs(true);
    } catch (err) { toast(errorText(err), "error"); }
  });
  const from = h("input", { type: "month", id: "hsMonth", value: hs ? hs.slice(0, 7) : "", max: thisMonth, "aria-label": "Count from month", style: { maxWidth: "12rem" } });
  const pick = h("input", { type: "month", id: "ignMonth", max: thisMonth, "aria-label": "Month to ignore", style: { maxWidth: "12rem" } });
  clear($("#historyStart"), h("div", { class: "card" },
    h("h2", null, "🗓 Which months count"),
    h("p", { class: "muted" }, ...summary, "Ignored months are left out of forecasts, model training, tips and the Home trend charts, so empty, partly filled or unusual months do not spoil them. The expenses themselves are kept."),
    h("h3", null, "Count from"),
    h("div", { class: "row" }, from,
      h("button", { class: "btn primary", type: "button", onclick: save(() => ({ history_start: from.value ? `${from.value}-01` : null }), "Saved. Earlier months are now ignored.") }, "Save"),
      hs ? h("button", { class: "btn ghost", type: "button", onclick: save(() => ({ history_start: null }), "All months count again.") }, "Use all months") : null),
    h("h3", null, "Ignore single months"),
    skip.length ? h("div", { class: "row", style: { flexWrap: "wrap" } }, skip.map((m) => h("span", { class: "pill warning" }, monthName(m), " ",
      h("button", { class: "btn small ghost", type: "button", "aria-label": `Stop ignoring ${monthName(m)}`,
        onclick: save(() => ({ ignored_months: skip.filter((x) => x !== m) }), `${monthName(m)} counts again.`) }, "✕")))) : h("p", { class: "muted" }, "No single months ignored."),
    h("div", { class: "row" }, pick,
      h("button", { class: "btn", type: "button", onclick: save(() => {
        if (!pick.value) throw new Error("Choose a month first.");
        return { ignored_months: [...skip, pick.value] };
      }, "Month ignored.") }, "Ignore this month"))));
}

async function main() {
  const me = await initShell();
  clear($("main"),
    h("div", { class: "page-head" }, h("h1", null, "Forecast & tips")),
    h("div", { id: "historyStart" }),
    h("div", { id: "source" }),
    h("div", { id: "summary" }),
    h("div", { class: "card", id: "chartCard" }, h("h2", null, "This month and next"), h("div", { class: "chart-box tall" }, h("canvas", { id: "chart", role: "img", "aria-label": "Forecast by category" }))),
    h("div", { class: "card" }, h("h2", null, "By category"), h("div", { id: "cats", class: "table-wrap" })),
    h("div", { class: "card" }, h("div", { class: "card-head" }, h("h2", null, "💡 Tips for you"),
      h("button", { class: "btn small", type: "button", onclick: (e) => recs(true, e.currentTarget) }, "Refresh tips")),
    h("div", { id: "recs" })),
    h("div", { class: "card" }, h("h2", null, "Unusual expenses"), h("p", { class: "muted" }, "Much bigger than usual for their category (compared with the typical amount)."), h("div", { id: "anoms", class: "table-wrap" })));
  await Promise.all([load(), recs(false), historyStart(me)]);
}

run(main);
