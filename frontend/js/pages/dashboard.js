// Home: big, plain-language summary first, then charts that update in place when filters change.
import { api, onBroadcast } from "../api.js";
import { bars, doughnut, line } from "../charts.js";
import { initShell, run } from "../shell.js";
import { noticeCard } from "./notices.js";
import { $, bar, clear, fmtDate, h, money, pct, select, signedPct, toNum } from "../ui.js";

let state = { year: null, month: null, category_id: "" };
let cats = [];

function stat(label, value, sub, extra) {
  return h("div", { class: "stat" }, h("div", { class: "label" }, label), h("div", { class: "value" }, value),
    sub ? h("div", { class: "sub" }, sub) : null, extra || null);
}
function delta(v, words) {
  const n = toNum(v);
  if (n === null) return h("span", { class: "muted" }, "No earlier data to compare");
  return h("span", { class: n > 0 ? "delta-up" : n < 0 ? "delta-down" : "" }, `${signedPct(n)} ${words}`);
}

async function load() {
  const p = { category_id: state.category_id || undefined };
  if (state.year) Object.assign(p, { year: state.year, month: state.month });
  const d = await api.get("/analytics/dashboard", p);
  const c = d.cards;
  const util = toNum(c.budget_utilization_pct);
  const level = util === null ? "" : util >= 100 ? "over" : util >= 85 ? "danger" : util >= 70 ? "warning" : "";

  clear($("#cards"),
    stat(`Spent in ${c.month_label}`, money(c.month_total), delta(c.mom_same_period_change_pct, `vs same days of ${c.prev_month_label}`)),
    stat("Spent today", money(c.today_total), `${c.transaction_count} entries this month`),
    stat("Budget left", c.budget ? money(c.budget_remaining) : "No budget",
      c.budget ? `${pct(util)} of ${money(c.budget, { whole: true })} used` : h("a", { href: "/budgets.html" }, "Set a monthly budget"),
      c.budget ? bar(util, level) : null),
    stat("Biggest category", c.top_category ? c.top_category.name : "—",
      c.top_category ? `${money(c.top_category.amount)} · ${pct(c.top_category.pct)}` : "Nothing spent yet"),
    stat("Average per day", money(c.avg_daily), `This year so far: ${money(c.year_total, { whole: true })}`),
    stat(`Last month (${c.prev_month_label})`, money(c.prev_month_total), delta(c.mom_change_pct, "this month so far")));

  const s = d.selection;
  clear($("#selection"), h("strong", null, d.period.label), ` · ${s.count} entries · Total ${money(s.total)}`,
    s.count ? ` · Average ${money(s.stats.average)} · Largest ${money(s.stats.max)}` : "");

  const hasCat = d.by_category.length > 0;
  $("#noData").hidden = hasCat;
  doughnut($("#catChart"), d.by_category);
  clear($("#catList"), d.by_category.slice(0, 8).map((i) => h("li", null, `${i.icon || ""} ${i.label}: `, h("strong", null, money(i.amount)), ` (${pct(i.pct)})`)));
  bars($("#monthChart"), d.monthly.map((m) => m.label), [{ label: "Spent", data: d.monthly.map((m) => toNum(m.amount)) }]);
  if (d.daily.length) {
    line($("#dailyChart"), d.daily.map((x) => fmtDate(x.date).slice(0, 6)), [{
      label: "Daily spending", data: d.daily.map((x) => toNum(x.amount)), fill: true,
      pointRadius: d.daily.map((x) => (x.spike ? 6 : 2)), pointBackgroundColor: d.daily.map((x) => (x.spike ? "#c4282d" : "#1f6feb")),
    }]);
  }
  bars($("#compareChart"), d.category_comparison.labels,
    d.category_comparison.series.map((s2) => ({ label: s2.label, color: s2.color, data: s2.values.map(toNum) })));
  bars($("#memberChart"), d.by_member.map((m) => m.label), [{ label: "Paid", data: d.by_member.map((m) => toNum(m.amount)) }], { indexAxis: "y" });
  doughnut($("#methodChart"), d.by_payment_method);

  const b = d.budget_vs_actual;
  const rows = b.categories.filter((x) => x.budget !== null);
  $("#bvaCard").hidden = rows.length === 0;
  bars($("#bvaChart"), rows.map((x) => x.name), [
    { label: "Budget", color: "#9aa6bb", data: rows.map((x) => toNum(x.budget)) },
    { label: "Spent", color: "#1f6feb", data: rows.map((x) => toNum(x.spent)) }]);
}

async function loadNotices() {
  // Unread live notices appear at the top of Home until the person taps "Got it".
  const list = (await api.get("/notices").catch(() => [])).filter((n) => !n.read || n.pinned);
  clear($("#notices"), list.slice(0, 5).map((n) => noticeCard(n, {
    onRead: async (x) => { await api.post(`/notices/${x.id}/read`); loadNotices(); },
  })), list.length > 5 ? h("a", { href: "/notices.html" }, `See all ${list.length} notices`) : null);
}

async function main() {
  const me = await initShell();
  const [months, categories] = await Promise.all([api.get("/analytics/months"), api.get("/categories")]);
  cats = categories;
  const monthSel = select("period", [["", "This month"], ...months.map((m) => [`${m.year}-${m.month}`, m.label])], "");
  const catSel = select("category", [["", "All categories"], ...cats.map((c) => [c.id, `${c.icon} ${c.name}`])], "");
  monthSel.addEventListener("change", () => {
    const [y, m] = monthSel.value.split("-");
    state.year = y ? +y : null; state.month = m ? +m : null;
    load();
  });
  catSel.addEventListener("change", () => { state.category_id = catSel.value; load(); });

  const chart = (id, title, cls = "") => h("div", { class: "card", id: id + "Card" }, h("h2", null, title),
    h("div", { class: `chart-box ${cls}` }, h("canvas", { id, role: "img", "aria-label": title })));

  clear($("main"),
    h("div", { class: "page-head" }, h("h1", null, `Namaste, ${me.full_name.split(" ")[0]} 🙏`),
      h("a", { class: "btn primary big", href: "/add-expense.html" }, "➕ Add expense")),
    h("div", { id: "notices" }),
    h("div", { id: "cards", class: "grid cols-3" }),
    h("div", { class: "card no-print", style: { marginTop: "1rem" } },
      h("div", { class: "row" }, h("label", { class: "sr-only", for: "p" }, "Period"), Object.assign(monthSel, { id: "p", style: "max-width:14rem" }),
        h("label", { class: "sr-only", for: "c" }, "Category"), Object.assign(catSel, { id: "c", style: "max-width:16rem" })),
      h("p", { id: "selection", class: "muted", style: { margin: ".6rem 0 0" } })),
    h("div", { id: "noData", class: "alert info", hidden: true }, "No expenses for this selection yet. ",
      h("a", { href: "/add-expense.html" }, "Add your first expense")),
    h("div", { class: "grid cols-2" },
      h("div", { class: "card" }, h("h2", null, "Where the money went"), h("div", { class: "chart-box" }, h("canvas", { id: "catChart", role: "img", "aria-label": "Spending by category" })),
        h("ul", { id: "catList", class: "muted" })),
      chart("monthChart", "Last 12 months")),
    h("div", { class: "grid cols-2" }, chart("dailyChart", "Day by day"), chart("compareChart", "Top categories, last 6 months")),
    h("div", { class: "grid cols-2" }, chart("memberChart", "Who paid"), chart("methodChart", "How it was paid")),
    chart("bvaChart", "Budget vs spent (this month)"));
  await Promise.all([load(), loadNotices()]);
  onBroadcast((m) => { if (m.type === "expenses-changed") load(); });
}

run(main);
