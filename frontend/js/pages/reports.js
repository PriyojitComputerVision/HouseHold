// Reports: pick a report, preview it on screen, then print or download CSV / Excel / PDF.
import { api, download } from "../api.js";
import { initShell, run } from "../shell.js";
import { $, busy, clear, errorText, fmtDateTime, h, money, select, toast } from "../ui.js";

const TYPES = [["monthly", "Monthly expenses"], ["annual", "Year summary"], ["category", "By category"], ["member", "By person"],
  ["budget", "Budget vs spent"], ["forecast", "Forecast"], ["expenses", "All expense details"]];

async function main() {
  const me = await initShell();
  const today = (await api.get("/config/public")).today;
  const [y, m] = today.split("-").map(Number);
  const canHousehold = me.permissions.includes("reports.manage");
  const type = select("type", TYPES, "monthly", { id: "rtype" });
  const year = h("input", { type: "number", id: "ryear", min: "2000", max: "2100", value: y });
  const month = select("month", [["", "Whole year"], ...Array.from({ length: 12 }, (_, i) => [i + 1, new Date(2000, i, 1).toLocaleString("en-IN", { month: "long" })])], m, { id: "rmonth" });
  const scope = select("scope", canHousehold ? [["household", "Whole household"], ["mine", "Only mine"]] : [["mine", "Only mine"]], canHousehold ? "household" : "mine", { id: "rscope" });
  const out = h("div");
  const q = () => ({ type: type.value, year: year.value || undefined, month: month.value || undefined, scope: scope.value });

  async function preview(btn) {
    await busy(btn, async () => {
      try {
        const r = await api.get("/reports", { ...q(), format: "json" });
        const money_cols = new Set(r.money_columns);
        clear(out, h("div", { class: "card" },
          h("h2", null, r.title), r.subtitle ? h("p", { class: "muted" }, r.subtitle) : null,
          h("p", { class: "muted" }, `Prepared ${fmtDateTime(r.generated_at)}`),
          r.rows.length ? h("div", { class: "table-wrap" }, h("table", { class: "cards-sm" },
            h("thead", null, h("tr", null, r.columns.map((c, i) => h("th", { class: money_cols.has(i) || money_cols.has(c) ? "num" : "" }, c)))),
            h("tbody", null, r.rows.map((row) => h("tr", null, row.map((v, i) => {
              const isMoney = money_cols.has(i) || money_cols.has(r.columns[i]);
              return h("td", { class: isMoney ? "num" : "", "data-label": r.columns[i] }, isMoney ? money(v) : v ?? "—");
            })))),
            r.totals ? h("tfoot", null, h("tr", null, r.columns.map((c, i) => {
              const v = Array.isArray(r.totals) ? r.totals[i] : r.totals[c];
              const isMoney = money_cols.has(i) || money_cols.has(c);
              return h("td", { class: isMoney ? "num" : "", "data-label": c }, v === undefined || v === null ? (i === 0 ? "Total" : "") : isMoney ? money(v) : v);
            }))) : null)) : h("p", { class: "empty" }, "Nothing to show for this choice."),
          (r.sections || []).map((s) => h("div", { style: { marginTop: "1rem" } }, h("h3", null, s.title || ""),
            s.text ? h("p", null, s.text) : null,
            s.rows ? h("table", null, h("tbody", null, s.rows.map((row) => h("tr", null, row.map((v) => h("td", null, v ?? "—")))))) : null))));
      } catch (e) { toast(errorText(e), "error"); }
    });
  }
  const dl = (fmt, label) => h("button", { class: "btn", type: "button", onclick: (e) => busy(e.currentTarget, () =>
    download("/reports", { ...q(), format: fmt }, `report.${fmt}`).catch((x) => toast(errorText(x), "error"))) }, label);

  clear($("main"),
    h("div", { class: "page-head" }, h("h1", null, "Reports")),
    h("div", { class: "card no-print" },
      h("div", { class: "grid cols-4" },
        h("div", { class: "field" }, h("label", { for: "rtype" }, "Report"), type),
        h("div", { class: "field" }, h("label", { for: "ryear" }, "Year"), year),
        h("div", { class: "field" }, h("label", { for: "rmonth" }, "Month"), month),
        h("div", { class: "field" }, h("label", { for: "rscope" }, "Whose expenses"), scope)),
      h("div", { class: "row" },
        h("button", { class: "btn primary big", type: "button", onclick: (e) => preview(e.currentTarget) }, "👀 Show report"),
        h("button", { class: "btn", type: "button", onclick: () => print() }, "🖨 Print"),
        dl("pdf", "⬇ PDF"), dl("xlsx", "⬇ Excel"), dl("csv", "⬇ CSV"))),
    out);
  preview(null);
}

run(main);
