// Monthly expense sheet: rows grouped by date, week, month or contributor (with group totals), weekly + category totals,
// tick rows to get an instant auto-sum (Sum / Count / Average / Min / Max / % of month),
// filters, sorting, pagination, CSV import/export.
import { api, broadcast, download, onBroadcast } from "../api.js";
import { initShell, run } from "../shell.js";
import {
  $, addMonths, busy, clear, confirmDialog, debounce, dialog, errorText, fmtDate, groupKeyOf, h, methodLabel, money, monthName,
  params, PAYMENT_METHODS, pct, select, sumMoney, toast, toNum,
} from "../ui.js";

let me;
let cats = [];
let members = [];
const st = { year: 0, month: 0, sort: "expense_date", page: 1, page_size: 200, search: "", category_id: "", payment_method: "", paid_by_id: "", min_amount: "", max_amount: "", mode: "month", group_by: "date" };
const GROUP_BY = [["", "No grouping"], ["date", "Date"], ["week", "Week"], ["month", "Month"], ["contributor", "Contributor (paid by)"]];
let rows = [];
let groups = new Map();
let monthTotal = 0;
const selected = new Set();
let highlight = null;

function q() {
  const p = { sort: st.sort, page: st.page, page_size: st.page_size, search: st.search || undefined,
    category_id: st.category_id || undefined, payment_method: st.payment_method || undefined, paid_by_id: st.paid_by_id || undefined,
    min_amount: st.min_amount || undefined, max_amount: st.max_amount || undefined, group_by: st.group_by || undefined };
  if (st.mode === "month") Object.assign(p, { year: st.year, month: st.month });
  return p;
}

function sumbar() {
  const pick = selected.size ? rows.filter((r) => selected.has(r.id)) : rows;
  const vals = pick.map((r) => toNum(r.amount));
  const sum = sumMoney(pick.map((r) => r.amount));
  const n = vals.length;
  const label = selected.size ? `${n} selected` : `All ${n} shown`;
  clear($("#sumbar"),
    h("span", null, h("b", null, label)),
    h("span", null, "Sum ", h("b", null, money(sum))),
    h("span", null, "Average ", h("b", null, n ? money(sum / n) : "—")),
    h("span", null, "Min ", h("b", null, n ? money(Math.min(...vals)) : "—")),
    h("span", null, "Max ", h("b", null, n ? money(Math.max(...vals)) : "—")),
    st.mode === "month" && monthTotal ? h("span", null, "Share of month ", h("b", null, pct((sum / monthTotal) * 100))) : null,
    selected.size ? h("button", { class: "btn small", type: "button", onclick: () => { selected.clear(); renderTable(); } }, "Clear selection") : null,
    selected.size ? h("button", { class: "btn small danger", type: "button", onclick: deleteSelected }, "Delete selected") : null);
}

async function deleteSelected() {
  const pick = rows.filter((r) => selected.has(r.id));
  const mine = pick.filter((r) => r.can_edit);
  if (!mine.length) return toast("You can only delete expenses you added.", "error");
  const ok = await confirmDialog(`Delete ${mine.length} expense(s) totalling ${money(sumMoney(mine.map((r) => r.amount)))}?` +
    (mine.length < pick.length ? ` (${pick.length - mine.length} added by others will be kept.)` : ""), { danger: true, ok: "Delete" });
  if (!ok) return;
  for (const r of mine) {
    try { await api.del(`/expenses/${r.id}`); } catch (e) { toast(errorText(e), "error"); }
  }
  selected.clear();
  broadcast("expenses-changed");
  await load();
}

function sortBtn(key, text) {
  const active = st.sort.replace("-", "") === key;
  const arrow = active ? (st.sort.startsWith("-") ? " ▼" : " ▲") : "";
  return h("button", { class: "sort", type: "button", onclick: () => {
    st.sort = active && !st.sort.startsWith("-") ? `-${key}` : key;
    st.page = 1;
    load();
  } }, text + arrow);
}

function rowActions(r) {
  return h("div", { class: "row", style: { flexWrap: "nowrap", justifyContent: "flex-end" } },
    r.can_edit ? h("a", { class: "btn small", href: `/add-expense.html?id=${r.id}`, "aria-label": `Edit ${r.description}` }, "Edit") : null,
    h("a", { class: "btn small", href: `/add-expense.html?copy=${r.id}`, title: "Add again", "aria-label": `Copy ${r.description}` }, "Copy"),
    r.can_edit ? h("button", { class: "btn small ghost", type: "button", "aria-label": `Delete ${r.description}`, onclick: async () => {
      if (!(await confirmDialog(`Delete "${r.description}" (${money(r.amount)})?`, { danger: true, ok: "Delete" }))) return;
      try { await api.del(`/expenses/${r.id}`); broadcast("expenses-changed"); toast("Deleted.", "success"); load(); } catch (e) { toast(errorText(e), "error"); }
    } }, "🗑") : null);
}

function groupLabel(key, g) {
  if (st.group_by === "contributor") return `👤 ${g ? g.label : "Unassigned"}`;
  if (st.group_by === "month") return `📅 ${monthName(+key.slice(0, 4), +key.slice(5, 7))}`;
  if (st.group_by === "week") {
    const [y, m, d] = key.split("-").map(Number);
    const end = new Date(Date.UTC(y, m - 1, d + 6)).toISOString().slice(0, 10);
    return `🗓 Week ${fmtDate(key)} – ${fmtDate(end)}`;
  }
  return fmtDate(key);
}

function groupRow(key, shown) {
  const g = groups.get(key);
  const count = g ? g.count : shown;
  const more = count > shown ? ` · ${shown} on this page` : "";
  return h("tr", { class: "day-total group-head" }, h("td", { "data-label": "" }),
    h("td", { colspan: "4", "data-label": "" }, groupLabel(key, g), h("span", { class: "muted" }, ` · ${count} ${count === 1 ? "entry" : "entries"}${more}`)),
    h("td", { class: "num", "data-label": "Group total" }, money(g ? g.amount : sumMoney(rows.filter((r) => groupKeyOf(r, st.group_by) === key).map((r) => r.amount)))),
    h("td", { colspan: "3", class: "hide-sm" }));
}

function renderTable() {
  const tbody = h("tbody");
  let key = null;
  for (const r of rows) {
    if (st.group_by && groupKeyOf(r, st.group_by) !== key) {
      key = groupKeyOf(r, st.group_by);
      tbody.appendChild(groupRow(key, rows.filter((x) => groupKeyOf(x, st.group_by) === key).length));
    }
    const cb = h("input", { type: "checkbox", checked: selected.has(r.id), "aria-label": `Select ${r.description}`, onchange: (e) => {
      if (e.target.checked) selected.add(r.id); else selected.delete(r.id);
      e.target.closest("tr").classList.toggle("selected", e.target.checked);
      sumbar();
    } });
    const tr = h("tr", { class: `${selected.has(r.id) ? "selected" : ""}`, id: `e${r.id}` },
      h("td", { "data-label": "Select" }, cb),
      h("td", { "data-label": "Date" }, fmtDate(r.expense_date)),
      h("td", { "data-label": "Item" }, h("strong", null, r.description), r.is_recurring ? " 🔁" : "", r.receipts.length ? " 📎" : "",
        r.notes ? h("div", { class: "muted" }, r.notes) : null),
      h("td", { "data-label": "Category" }, `${r.category_icon} ${r.category_name}${r.subcategory_name ? " › " + r.subcategory_name : ""}`),
      h("td", { "data-label": "Paid with" }, methodLabel(r.payment_method)),
      h("td", { class: "num", "data-label": "Amount" }, h("strong", null, money(r.amount))),
      h("td", { "data-label": "Paid by" }, r.paid_by_name || "—"),
      h("td", { "data-label": "Code", class: "muted" }, r.code),
      h("td", { "data-label": "" }, rowActions(r)));
    if (highlight === r.id) { tr.style.outline = "3px solid var(--focus)"; setTimeout(() => tr.scrollIntoView({ block: "center" }), 100); }
    tbody.appendChild(tr);
  }
  const all = h("input", { type: "checkbox", "aria-label": "Select all shown", checked: rows.length > 0 && rows.every((r) => selected.has(r.id)), onchange: (e) => {
    rows.forEach((r) => (e.target.checked ? selected.add(r.id) : selected.delete(r.id)));
    renderTable();
  } });
  const table = h("table", { class: "cards-sm" },
    h("thead", null, h("tr", null, h("th", null, all), h("th", null, sortBtn("expense_date", "Date")), h("th", null, sortBtn("description", "Item")),
      h("th", null, sortBtn("category", "Category")), h("th", null, sortBtn("payment_method", "Paid with")),
      h("th", { class: "num" }, sortBtn("amount", "Amount")), h("th", null, "Paid by"), h("th", null, "Code"), h("th", null, ""))),
    tbody,
    h("tfoot", null, h("tr", null, h("td", { colspan: "5", "data-label": "" }, "Total of all matching entries"),
      h("td", { class: "num", "data-label": "Total" }, money($("#tbl").dataset.total)), h("td", { colspan: "3", class: "hide-sm" }))));
  clear($("#tbl"), rows.length ? h("div", { class: "table-wrap" }, table) : h("div", { class: "empty" }, "No expenses match. ", h("a", { href: "/add-expense.html" }, "Add one")));
  sumbar();
}

async function loadSummary() {
  if (st.mode !== "month") { $("#summary").hidden = true; monthTotal = 0; return; }
  const m = await api.get("/analytics/monthly", { year: st.year, month: st.month });
  monthTotal = toNum(m.total) || 0;
  $("#summary").hidden = false;
  const chg = toNum(m.change_pct);
  clear($("#summary"),
    h("div", { class: "grid cols-3" },
      h("div", { class: "stat" }, h("div", { class: "label" }, `Total for ${m.label}`), h("div", { class: "value" }, money(m.total)),
        h("div", { class: "sub" }, `${m.count} entries · `, chg === null ? "Change detection from next month onwards" : h("span", { class: chg > 0 ? "delta-up" : "delta-down" }, `${chg > 0 ? "▲" : "▼"} ${Math.abs(chg)}% vs last month`))),
      h("div", { class: "stat" }, h("div", { class: "label" }, "Average entry / Median"), h("div", { class: "value" }, money(m.stats.average)),
        h("div", { class: "sub" }, `Median ${money(m.stats.median)} · Largest ${money(m.stats.max)}`)),
      h("div", { class: "stat" }, h("div", { class: "label" }, "Weekly totals"),
        h("ul", { style: { margin: ".3rem 0 0", paddingLeft: "1.1rem" } }, m.weekly.map((w) => h("li", null, `${w.label}: `, h("strong", null, money(w.amount)), ` (${pct(w.pct)})`))))),
    h("details", { style: { marginTop: ".8rem" } }, h("summary", { style: { cursor: "pointer", fontWeight: 600 } }, "Totals by category, person and payment"),
      h("div", { class: "grid cols-3", style: { marginTop: ".6rem" } },
        [["By category", m.by_category], ["By person", m.by_member], ["By payment", m.by_payment_method]].map(([t, list]) =>
          h("div", null, h("h3", null, t), h("table", null, h("tbody", null, list.map((i) => h("tr", null,
            h("td", null, `${i.icon || ""} ${i.label}`), h("td", { class: "num" }, money(i.amount)), h("td", { class: "num muted" }, pct(i.pct)))))))))));
}

async function load() {
  $("#monthLabel").textContent = st.mode === "month" ? monthName(st.year, st.month) : "All dates";
  const url = new URLSearchParams(st.mode === "month" ? { month: `${st.year}-${String(st.month).padStart(2, "0")}` } : { all: "1" });
  if (st.group_by !== "date") url.set("group", st.group_by || "none");
  history.replaceState(null, "", `?${url}`);
  $("#tbl").classList.add("loading");
  try {
    const [res] = await Promise.all([api.get("/expenses", q()), loadSummary()]);
    rows = res.items;
    groups = new Map((res.groups || []).map((g) => [String(g.key ?? ""), g]));
    $("#tbl").dataset.total = res.total_amount;
    for (const id of [...selected]) if (!rows.some((r) => r.id === id)) selected.delete(id);
    renderTable();
    clear($("#pager"), res.pages > 1 ? [
      h("button", { class: "btn", type: "button", disabled: st.page <= 1, onclick: () => { st.page--; load(); } }, "‹ Previous"),
      h("span", null, `Page ${res.page} of ${res.pages} (${res.total} entries)`),
      h("button", { class: "btn", type: "button", disabled: st.page >= res.pages, onclick: () => { st.page++; load(); } }, "Next ›")] : h("span", { class: "muted" }, `${res.total} entries`));
  } finally {
    $("#tbl").classList.remove("loading");
  }
}

function importDialog() {
  const file = h("input", { type: "file", accept: ".csv,text/csv" });
  const skip = h("input", { type: "checkbox", checked: true });
  const out = h("div");
  dialog({
    title: "Import expenses from CSV",
    body: h("div", null,
      h("p", null, "Columns: ", h("code", null, "date, description, amount, category, payment_method, paid_by"), ". Dates as YYYY-MM-DD or DD-MM-YYYY."),
      h("div", { class: "field" }, file), h("label", { class: "check" }, skip, "Skip rows that look like duplicates"), out),
    actions: [{ label: "Close" }, { label: "Import", kind: "primary", closes: false, handler: async () => {
      if (!file.files[0]) { clear(out, h("div", { class: "alert error" }, "Choose a CSV file first.")); return false; }
      const fd = new FormData();
      fd.append("file", file.files[0]);
      try {
        const r = await api.upload("/expenses/import", fd, { skip_duplicates: skip.checked });
        clear(out, h("div", { class: "alert success" }, `Added ${r.created}. Skipped ${r.skipped_duplicates} duplicates.`),
          r.errors.length ? h("details", { open: true }, h("summary", null, `${r.errors.length} rows had problems`),
            h("ul", null, r.errors.slice(0, 50).map((e) => h("li", null, `Row ${e.row}: ${e.error || e.message}`)))) : null);
        broadcast("expenses-changed");
        load();
      } catch (e) { clear(out, h("div", { class: "alert error" }, errorText(e))); }
      return false;
    } }],
  });
}

async function main() {
  me = await initShell();
  const p = params();
  const today = (await api.get("/config/public")).today;
  [st.year, st.month] = today.split("-").map(Number);
  if (p.month && /^\d{4}-\d{2}$/.test(p.month)) [st.year, st.month] = p.month.split("-").map(Number);
  if (p.all) st.mode = "all";
  if (p.group === "none") st.group_by = "";
  else if (GROUP_BY.some(([v]) => v && v === p.group)) st.group_by = p.group;
  highlight = p.highlight ? +p.highlight : null;
  [cats, members] = await Promise.all([api.get("/categories"), api.get("/users/members")]);

  const go = (k) => { [st.year, st.month] = addMonths(st.year, st.month, k); st.mode = "month"; st.page = 1; selected.clear(); load(); };
  const search = h("input", { type: "search", placeholder: "Search item, notes or code", "aria-label": "Search" });
  search.addEventListener("input", debounce(() => { st.search = search.value.trim(); st.page = 1; load(); }, 350));
  const filt = (name, opts, label) => {
    const s = select(name, opts, "", { "aria-label": label });
    s.addEventListener("change", () => { st[name] = s.value; st.page = 1; load(); });
    return s;
  };
  const minA = h("input", { type: "number", min: "0", step: "0.01", placeholder: "Min ₹", "aria-label": "Minimum amount", inputmode: "decimal" });
  const maxA = h("input", { type: "number", min: "0", step: "0.01", placeholder: "Max ₹", "aria-label": "Maximum amount", inputmode: "decimal" });
  const amt = debounce(() => { st.min_amount = minA.value; st.max_amount = maxA.value; st.page = 1; load(); }, 400);
  minA.addEventListener("input", amt); maxA.addEventListener("input", amt);
  const canHousehold = me.is_admin;
  const groupSel = select("group_by", GROUP_BY, st.group_by, { id: "groupBy" });
  groupSel.addEventListener("change", () => { st.group_by = groupSel.value; st.page = 1; load(); });

  clear($("main"),
    h("div", { class: "page-head" }, h("h1", null, "Expenses"), h("a", { class: "btn primary big", href: "/add-expense.html" }, "➕ Add expense")),
    h("div", { class: "card no-print" },
      h("div", { class: "row", style: { justifyContent: "center" } },
        h("button", { class: "btn", type: "button", onclick: () => go(-1), "aria-label": "Previous month" }, "‹ Previous"),
        h("h2", { id: "monthLabel", style: { margin: 0, minWidth: "11rem", textAlign: "center" }, "aria-live": "polite" }),
        h("button", { class: "btn", type: "button", onclick: () => go(1), "aria-label": "Next month" }, "Next ›"),
        h("button", { class: "btn small", type: "button", onclick: () => { [st.year, st.month] = today.split("-").map(Number); go(0); } }, "This month"),
        h("button", { class: "btn small", type: "button", onclick: () => { st.mode = "all"; st.page = 1; load(); } }, "All dates")),
      h("div", { class: "row group-by", style: { justifyContent: "center", marginTop: ".6rem" } },
        h("label", { for: "groupBy", style: { fontWeight: 600 } }, "Group by"), groupSel),
      h("details", { style: { marginTop: ".6rem" } }, h("summary", { style: { cursor: "pointer", fontWeight: 600 } }, "🔍 Search & filters"),
        h("div", { class: "grid cols-3", style: { marginTop: ".6rem" } }, search,
          filt("category_id", [["", "All categories"], ...cats.map((c) => [c.id, `${c.icon} ${c.name}`])], "Category"),
          filt("payment_method", [["", "Any payment"], ...PAYMENT_METHODS.map(([v, l]) => [v, l])], "Payment method"),
          filt("paid_by_id", [["", "Anyone"], ...members.map((m) => [m.id, m.full_name])], "Paid by"), minA, maxA))),
    h("div", { id: "summary", class: "card" }),
    h("div", { id: "tbl" }),
    h("div", { id: "sumbar", class: "sumbar", "aria-live": "polite" }),
    h("div", { id: "pager", class: "row", style: { justifyContent: "center", marginTop: "1rem" } }),
    h("div", { class: "card no-print", style: { marginTop: "1rem" } }, h("h2", null, "Import & export"),
      h("div", { class: "row" },
        h("button", { class: "btn", type: "button", onclick: (e) => busy(e.currentTarget, () => download("/reports/expenses.csv",
          st.mode === "month" ? { year: st.year, month: st.month, scope: "mine" } : { scope: "mine" }, "expenses.csv").catch((x) => toast(errorText(x), "error"))) }, "⬇ My expenses (CSV)"),
        canHousehold ? h("button", { class: "btn", type: "button", onclick: (e) => busy(e.currentTarget, () => download("/reports/expenses.csv",
          st.mode === "month" ? { year: st.year, month: st.month, scope: "household" } : { scope: "household" }, "expenses.csv").catch((x) => toast(errorText(x), "error"))) }, "⬇ Whole household (CSV)") : null,
        h("button", { class: "btn", type: "button", onclick: importDialog }, "⬆ Import CSV"),
        h("a", { class: "btn", href: "/reports.html" }, "More reports (Excel, PDF)"))));
  await load();
  onBroadcast((m) => { if (m.type === "expenses-changed") load(); });
}

run(main);
