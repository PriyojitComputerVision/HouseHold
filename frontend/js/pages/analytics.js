// Analytics: any period, statistics, trends, and a live "what if" panel — move a
// category's slider ±% and every total, percentage and chart recalculates instantly.
import { api, onBroadcast } from "../api.js";
import { bars, doughnut, line } from "../charts.js";
import { initShell, run } from "../shell.js";
import { $, clear, fmtDate, h, money, number, pct, select, sumMoney, toNum } from "../ui.js";

let dash = null;
const whatIf = new Map(); // category key -> percent
let today = "";
let period = { kind: "month", year: 0, month: 0, from: "", to: "" };

function params() {
  if (period.kind === "month") return { year: period.year, month: period.month };
  if (period.kind === "year") return { year: period.year };
  return { date_from: period.from, date_to: period.to };
}

function statsPanel(s, total) {
  const rows = [["Total", money(total)], ["Number of entries", number(s.count)], ["Average entry", money(s.average)],
    ["Median entry", money(s.median)], ["Smallest", money(s.min)], ["Largest", money(s.max)], ["Spread (std. dev.)", money(s.std_dev)]];
  return h("dl", { class: "kv" }, rows.map(([k, v]) => [h("dt", null, k), h("dd", null, v)]));
}

function renderWhatIf() {
  const items = dash.by_category;
  let base = 0;
  let adjusted = 0;
  const rowsEls = items.map((c) => {
    const amt = toNum(c.amount) || 0;
    const p = whatIf.get(c.key) || 0;
    const nv = Math.round(amt * (1 + p / 100) * 100) / 100;
    base += amt; adjusted += nv;
    const out = h("output", { style: { fontWeight: 700, textAlign: "center" } }, `${p > 0 ? "+" : ""}${p}%`);
    const val = h("strong", { style: { textAlign: "right" } }, money(nv));
    const slider = h("input", { type: "range", min: "-100", max: "100", step: "5", value: String(p), "aria-label": `Change ${c.label} by percent` });
    slider.addEventListener("input", () => { whatIf.set(c.key, +slider.value); renderWhatIf(); });
    return h("div", { class: "whatif-row" }, h("span", null, `${c.icon || ""} ${c.label}`), slider, out, val);
  });
  const diff = adjusted - base;
  clear($("#wiRows"), rowsEls.length ? rowsEls : h("p", { class: "empty" }, "No spending in this period."));
  clear($("#wiTotal"),
    h("div", { class: "stat" }, h("div", { class: "label" }, "Actual total"), h("div", { class: "value" }, money(base))),
    h("div", { class: "stat" }, h("div", { class: "label" }, "With your changes"), h("div", { class: "value" }, money(adjusted))),
    h("div", { class: "stat" }, h("div", { class: "label" }, diff <= 0 ? "You would save" : "You would spend more"),
      h("div", { class: `value ${diff <= 0 ? "delta-down" : "delta-up"}` }, money(Math.abs(diff))),
      h("div", { class: "sub" }, base ? `${diff <= 0 ? "▼" : "▲"} ${pct(Math.abs(diff / base) * 100)}` : "")));
  bars($("#wiChart"), items.map((c) => c.label), [
    { label: "Actual", color: "#9aa6bb", data: items.map((c) => toNum(c.amount)) },
    { label: "What if", color: "#1f6feb", data: items.map((c) => Math.round((toNum(c.amount) || 0) * (1 + (whatIf.get(c.key) || 0) / 100) * 100) / 100) }]);
}

async function load() {
  dash = await api.get("/analytics/dashboard", params());
  const s = dash.selection;
  clear($("#periodLabel"), `${dash.period.label} · ${fmtDate(dash.period.start)} – ${fmtDate(dash.period.end)}`);
  clear($("#stats"), statsPanel(s.stats, s.total));
  doughnut($("#cat"), dash.by_category);
  clear($("#catTable"), h("table", { class: "cards-sm" },
    h("thead", null, h("tr", null, h("th", null, "Category"), h("th", { class: "num" }, "Amount"), h("th", { class: "num" }, "Share"))),
    h("tbody", null, dash.by_category.map((c) => h("tr", null, h("td", { "data-label": "Category" }, `${c.icon || ""} ${c.label}`),
      h("td", { class: "num", "data-label": "Amount" }, money(c.amount)), h("td", { class: "num", "data-label": "Share" }, pct(c.pct))))),
    h("tfoot", null, h("tr", null, h("td", { "data-label": "" }, "Total"), h("td", { class: "num", "data-label": "Total" }, money(sumMoney(dash.by_category.map((c) => c.amount)))), h("td", { class: "num", "data-label": "" }, "100%")))));
  bars($("#member"), dash.by_member.map((m) => m.label), [{ label: "Paid", data: dash.by_member.map((m) => toNum(m.amount)) }], { indexAxis: "y" });
  doughnut($("#method"), dash.by_payment_method);
  $("#dailyCard").hidden = !dash.daily.length;
  if (dash.daily.length) {
    // Running (cumulative) total alongside daily amounts.
    let run = 0;
    const cum = dash.daily.map((d) => (run += toNum(d.amount) || 0));
    line($("#daily"), dash.daily.map((d) => fmtDate(d.date).slice(0, 6)), [
      { label: "Each day", data: dash.daily.map((d) => toNum(d.amount)), type: "bar", color: "#9aa6bb" },
      { label: "Running total", data: cum, color: "#1f6feb" }]);
  }
  line($("#monthly"), dash.monthly.map((m) => m.label), [{ label: "Monthly total", data: dash.monthly.map((m) => toNum(m.amount)), fill: true }]);
  clear($("#mom"), h("table", { class: "cards-sm" }, h("thead", null, h("tr", null, h("th", null, "Month"), h("th", { class: "num" }, "Spent"), h("th", { class: "num" }, "Change"))),
    h("tbody", null, dash.monthly.slice().reverse().map((m) => {
      const c = toNum(m.change_pct);
      return h("tr", null, h("td", { "data-label": "Month" }, m.label), h("td", { class: "num", "data-label": "Spent" }, money(m.amount)),
        h("td", { class: `num ${c > 0 ? "delta-up" : c < 0 ? "delta-down" : ""}`, "data-label": "Change" }, c === null ? h("span", { class: "muted" }, "No earlier data") : `${c > 0 ? "▲ +" : "▼ "}${c}%`));
    }))));
  renderWhatIf();
}

async function trends() {
  const t = await api.get("/analytics/categories", { months: 12 });
  line($("#trend"), t.labels, t.series.slice(0, 8).map((s) => ({ label: s.label, color: s.color, data: s.values.map(toNum) })));
}

async function main() {
  await initShell();
  today = (await api.get("/config/public")).today;
  const [y, m] = today.split("-").map(Number);
  period = { kind: "month", year: y, month: m, from: today.slice(0, 8) + "01", to: today };
  const months = await api.get("/analytics/months");
  const years = [...new Set(months.map((x) => x.year))];
  const kind = select("kind", [["month", "A month"], ["year", "A whole year"], ["range", "Between two dates"]], "month", { "aria-label": "Period type" });
  const monthSel = select("m", months.map((x) => [`${x.year}-${x.month}`, x.label]), `${y}-${m}`, { "aria-label": "Month" });
  const yearSel = select("y", years.map((x) => [x, String(x)]), y, { "aria-label": "Year" });
  const from = h("input", { type: "date", value: period.from, "aria-label": "From date" });
  const to = h("input", { type: "date", value: period.to, "aria-label": "To date" });
  const sync = () => {
    period.kind = kind.value;
    monthSel.hidden = kind.value !== "month"; yearSel.hidden = kind.value !== "year";
    from.hidden = to.hidden = kind.value !== "range";
    const [yy, mm] = monthSel.value.split("-").map(Number);
    if (kind.value === "month") Object.assign(period, { year: yy, month: mm });
    if (kind.value === "year") period.year = +yearSel.value;
    period.from = from.value; period.to = to.value;
    whatIf.clear();
    load();
  };
  [kind, monthSel, yearSel, from, to].forEach((el) => el.addEventListener("change", sync));
  const chart = (id, title, cls = "") => h("div", { class: "card", id: `${id}Card` }, h("h2", null, title), h("div", { class: `chart-box ${cls}` }, h("canvas", { id, role: "img", "aria-label": title })));

  clear($("main"),
    h("div", { class: "page-head" }, h("h1", null, "Analytics"), h("button", { class: "btn no-print", type: "button", onclick: () => print() }, "🖨 Print")),
    h("div", { class: "card no-print" }, h("div", { class: "row" }, kind, monthSel, yearSel, from, to), h("p", { id: "periodLabel", class: "muted", style: { margin: ".5rem 0 0" } })),
    h("div", { class: "grid cols-2" },
      h("div", { class: "card" }, h("h2", null, "Numbers at a glance"), h("div", { id: "stats" })),
      h("div", { class: "card" }, h("h2", null, "By category"), h("div", { class: "chart-box" }, h("canvas", { id: "cat", role: "img", "aria-label": "By category" })))),
    h("div", { class: "card" }, h("h2", null, "Category table"), h("div", { id: "catTable", class: "table-wrap" })),
    h("div", { class: "card", id: "whatif" },
      h("div", { class: "card-head" }, h("h2", null, "🧮 What if…?"),
        h("button", { class: "btn small", type: "button", onclick: () => { whatIf.clear(); renderWhatIf(); } }, "Reset")),
      h("p", { class: "muted" }, "Slide a category left to see how much you would save by spending less (or right for more). Nothing is saved — it is only a calculator."),
      h("div", { id: "wiTotal", class: "grid cols-3" }), h("div", { id: "wiRows", style: { marginTop: ".8rem" } }),
      h("div", { class: "chart-box", style: { marginTop: "1rem" } }, h("canvas", { id: "wiChart", role: "img", "aria-label": "What if chart" }))),
    chart("daily", "Day by day with running total"),
    h("div", { class: "grid cols-2" }, chart("monthly", "Monthly totals (12 months)"), h("div", { class: "card" }, h("h2", null, "Month-on-month change"), h("div", { id: "mom", class: "table-wrap" }))),
    chart("trend", "Category trends (12 months)", "tall"),
    h("div", { class: "grid cols-2" }, chart("member", "Who paid"), chart("method", "How it was paid")));
  sync();
  trends();
  onBroadcast((msg) => { if (msg.type === "expenses-changed") { load(); trends(); } });
}

run(main);
