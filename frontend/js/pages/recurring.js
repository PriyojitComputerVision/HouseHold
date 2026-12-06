// Recurring expenses (rent, maid salary, subscriptions): list, upcoming dues, add/pause/stop.
import { api, broadcast, config } from "../api.js";
import { evaluate } from "../calc.js";
import { initShell, run } from "../shell.js";
import { $, busy, clear, confirmDialog, dialog, errorText, field, fmtDate, h, methodLabel, money, PAYMENT_METHODS, pill, select, sumMoney, toast } from "../ui.js";

const FREQ = [["MONTHLY", "Every month"], ["WEEKLY", "Every week"], ["DAILY", "Every day"], ["QUARTERLY", "Every 3 months"], ["YEARLY", "Every year"]];
let canManage = false;
let isAdmin = false;
const signed = (v) => (v === null || v === undefined ? "—" : `${v > 0 ? "+" : ""}${v}%`);
const changeCls = (v) => (v > 0 ? "delta-up" : v < 0 ? "delta-down" : "");
let cats = [];
let members = [];

function ruleForm(rule, today) {
  const f = {
    description: h("input", { type: "text", maxlength: "200", value: rule ? rule.description : "" }),
    amount: h("input", { type: "text", inputmode: "decimal", class: "amount-input", value: rule ? rule.amount : "" }),
    category_id: select("category_id", cats.map((c) => [c.id, `${c.icon} ${c.name}`]), rule ? rule.category_id : ""),
    frequency: select("frequency", FREQ, rule ? rule.frequency : "MONTHLY"),
    payment_method: select("payment_method", PAYMENT_METHODS.map(([v, l]) => [v, l]), rule ? rule.payment_method : "CASH"),
    paid_by_id: select("paid_by_id", [["", "—"], ...members.map((m) => [m.id, m.full_name])], rule ? rule.paid_by_id : ""),
    start_date: h("input", { type: "date", value: rule ? rule.start_date : today }),
    end_date: h("input", { type: "date", value: rule && rule.end_date ? rule.end_date : "" }),
    auto_create: h("input", { type: "checkbox", checked: rule ? rule.auto_create : true }),
    redo: h("input", { type: "checkbox" }),
  };
  // Shown when an existing rule's first date or "how often" is corrected.
  const redoBox = h("div", { class: "alert info", hidden: true },
    h("label", { class: "check" }, f.redo, "Also redo the expenses already added: remove them and add them again on the new dates"),
    h("div", { class: "hint" }, "Leave it unticked to keep them; the schedule then continues from the new date."));
  const syncRedo = () => { redoBox.hidden = !rule || (f.start_date.value === rule.start_date && f.frequency.value === rule.frequency); };
  f.start_date.addEventListener("change", syncRedo);
  f.frequency.addEventListener("change", syncRedo);
  const body = h("div", null,
    field("What is it?", f.description), field("Amount (₹)", f.amount, "You can type sums like 2500+500."),
    h("div", { class: "grid cols-2" }, field("Category", f.category_id), field("How often", f.frequency)),
    h("div", { class: "grid cols-2" }, field("Paid with", f.payment_method), field("Paid by", f.paid_by_id)),
    h("div", { class: "grid cols-2" }, field("First date", f.start_date), field("Last date (optional)", f.end_date)),
    redoBox,
    h("label", { class: "check" }, f.auto_create, "Add it to expenses automatically when due"),
    h("p", { class: "hint" }, "With a first date in the past, every missed payment since then is added to expenses (for example each EMI since the loan started)."));
  const value = () => {
    const amt = evaluate(f.amount.value);
    const out = { description: f.description.value.trim(), amount: amt === null ? "" : amt.toFixed(2), category_id: +f.category_id.value,
      frequency: f.frequency.value, payment_method: f.payment_method.value, paid_by_id: f.paid_by_id.value ? +f.paid_by_id.value : null,
      end_date: f.end_date.value || null, auto_create: f.auto_create.checked };
    out.start_date = f.start_date.value;
    if (rule && !redoBox.hidden && f.redo.checked) out.redo_added_expenses = true;
    return out;
  };
  return { body, value };
}

async function load() {
  loadYearly();
  const [rules, upcoming] = await Promise.all([api.get("/recurring-expenses"), api.get("/recurring-expenses/upcoming", { days: 45 })]);
  const today = (await config()).today;
  clear($("#upcoming"), upcoming.length ? h("table", { class: "cards-sm" },
    h("thead", null, h("tr", null, h("th", null, "Due"), h("th", null, "Item"), h("th", { class: "num" }, "Amount"))),
    h("tbody", null, upcoming.map((u) => h("tr", null, h("td", { "data-label": "Due" }, fmtDate(u.due_date)),
      h("td", { "data-label": "Item" }, u.description), h("td", { class: "num", "data-label": "Amount" }, money(u.amount))))),
    h("tfoot", null, h("tr", null, h("td", { colspan: "2", "data-label": "" }, "Total due in the next 45 days"),
      h("td", { class: "num", "data-label": "Total" }, money(sumMoney(upcoming.map((u) => u.amount)))))))
    : h("p", { class: "empty" }, "Nothing due in the next 45 days."));

  clear($("#rules"), rules.length ? rules.map((r) => h("div", { class: "card" },
    h("div", { class: "row" }, h("h3", { style: { margin: 0 } }, `${r.category_icon} ${r.description}`), h("span", { class: "spacer" }),
      pill(r.is_active ? "ACTIVE" : "DISABLED", r.is_active ? "ok" : "warning")),
    h("p", { style: { fontSize: "1.3rem", fontWeight: 750, margin: ".3rem 0" } }, money(r.amount), h("span", { class: "muted", style: { fontSize: "1rem", fontWeight: 400 } }, ` · ${FREQ.find((x) => x[0] === r.frequency)?.[1] || r.frequency}`)),
    h("p", { class: "muted" }, `${r.category_name} · ${methodLabel(r.payment_method)} · Next: ${r.is_active ? fmtDate(r.next_due_date) : "paused"}${r.end_date ? ` · Ends ${fmtDate(r.end_date)}` : ""}`),
    amountHistory(r),
    canManage ? h("div", { class: "row" },
      h("button", { class: "btn small", type: "button", onclick: () => edit(r, today) }, "Edit"),
      h("button", { class: "btn small", type: "button", onclick: () => changeAmount(r, today) }, "₹ New amount from a date"),
      h("button", { class: "btn small", type: "button", onclick: async () => {
        await api.patch(`/recurring-expenses/${r.id}`, { is_active: !r.is_active });
        load();
      } }, r.is_active ? "Pause" : "Resume"),
      h("button", { class: "btn small ghost", type: "button", onclick: async () => {
        if (!(await confirmDialog(`Stop "${r.description}"? Expenses already added stay.`, { danger: true, ok: "Stop" }))) return;
        await api.del(`/recurring-expenses/${r.id}`);
        load();
      } }, "Stop")) : null))
    : h("div", { class: "empty card" }, "No recurring expenses yet."));
}

// Every amount with its effective date (until the next change), the change on the one before,
// and the overall picture since the first date.
function amountHistory(r) {
  const o = r.overall;
  const many = r.amount_history.length > 1;
  return h("div", { class: "stack", style: { gap: ".4rem" } },
    many ? h("div", { class: "table-wrap" }, h("table", { class: "cards-sm" },
      h("thead", null, h("tr", null, ["Amount", "From", "Until", "Change"].map((t, i) => h("th", { class: i === 0 || i === 3 ? "num" : "" }, t)), h("th", null, ""))),
      h("tbody", null, r.amount_history.map((x, i) => h("tr", null,
        h("td", { class: "num", "data-label": "Amount" }, money(x.amount)),
        h("td", { "data-label": "From" }, fmtDate(x.from), x.upcoming ? h("span", { class: "muted" }, " (upcoming)") : null),
        h("td", { "data-label": "Until" }, x.until ? fmtDate(x.until) : "now"),
        h("td", { class: `num ${changeCls(x.change_pct)}`, "data-label": "Change" },
          i ? `${signed(x.change_pct)} (${+x.change_amount > 0 ? "+" : ""}${money(x.change_amount)})` : h("span", { class: "muted" }, "No earlier data")),
        h("td", { "data-label": "" }, canManage && i ? h("button", { class: "btn small ghost", type: "button", "aria-label": "Remove this change", onclick: async () => {
          if (!(await confirmDialog(`Remove the change to ${money(x.amount)} from ${fmtDate(x.from)}?`, { danger: true, ok: "Remove" }))) return;
          try { await api.del(`/recurring-expenses/${r.id}/amount-changes/${x.from}`); load(); } catch (err) { toast(errorText(err), "error"); }
        } }, "🗑") : null)))))) : null,
    h("p", { class: "muted", style: { margin: 0 } }, `Since ${fmtDate(o.since)}: `,
      many ? [`${money(o.first_amount)} → ${money(o.current_amount)} `, h("strong", { class: changeCls(o.change_pct) }, signed(o.change_pct)),
        o.yearly_avg_pct !== null && o.years >= 1 ? ` (about ${signed(o.yearly_avg_pct)} a year)` : "", " · "] : "",
      `${o.payments} payment${o.payments === 1 ? "" : "s"}, total ${money(o.total_paid, { whole: true })}`));
}

// A new amount from a date (rent increase, salary raise, new EMI). Earlier payments keep the old amount.
function changeAmount(rule, today) {
  const amount = h("input", { type: "text", inputmode: "decimal", class: "amount-input", "aria-label": "New amount" });
  const from = h("input", { type: "date", value: today, min: rule.start_date, "aria-label": "Effective from" });
  const upd = h("input", { type: "checkbox" });
  dialog({
    title: `New amount for ${rule.description}`,
    body: h("div", null, h("p", { class: "muted" }, `Now ${money(rule.amount)}. Payments before the date keep their old amount.`),
      field("New amount (₹)", amount, "You can type sums like 10000+331."), field("Effective from", from, "Can be in the past or the future."),
      h("label", { class: "check" }, upd, "Also update expenses already added on or after this date")),
    actions: [{ label: "Cancel" }, { label: "Save", kind: "primary", handler: async () => {
      const v = evaluate(amount.value);
      if (v === null || v <= 0) { toast("Enter the new amount.", "error"); return false; }
      if (!from.value) { toast("Choose the date it starts.", "error"); return false; }
      try {
        await api.post(`/recurring-expenses/${rule.id}/amount-changes`, { effective_from: from.value, amount: v.toFixed(2), update_added: upd.checked });
        if (upd.checked) broadcast("expenses-changed");
        toast("New amount saved.", "success");
        load();
      } catch (err) { toast(errorText(err), "error"); return false; }
    } }],
  });
}

async function loadYearly() {
  const y = await api.get("/recurring-expenses/yearly").catch(() => null);
  if (!y || !y.years.length) { clear($("#yearly"), h("p", { class: "empty" }, "No recurring costs yet.")); return; }
  const real = y.inflation_pct !== null && y.inflation_pct !== undefined;
  const head = ["Year", "Recurring cost", "Change on year before", ...(real ? [`After ${y.inflation_pct}% inflation`] : [])];
  clear($("#yearly"),
    h("table", { class: "cards-sm" },
      h("thead", null, h("tr", null, head.map((t, i) => h("th", { class: i ? "num" : "" }, t)))),
      h("tbody", null, y.years.map((r) => h("tr", null,
        h("td", { "data-label": "Year" }, String(r.year), r.planned ? h("span", { class: "muted" }, " (incl. still due)") : null,
          r.partial_start ? h("span", { class: "muted" }, " (started part-way)") : null),
        h("td", { class: "num", "data-label": "Cost" }, money(r.total)),
        h("td", { class: `num ${changeCls(r.change_pct)}`, "data-label": "Change" },
          r.change_pct === null || r.change_pct === undefined ? h("span", { class: "muted" }, "No earlier data") : signed(r.change_pct),
          r.after_partial_year ? h("div", { class: "muted" }, "year before was partial") : null),
        real ? h("td", { class: `num ${changeCls(r.real_change_pct)}`, "data-label": "After inflation" }, signed(r.real_change_pct)) : null)))),
    y.overall ? h("p", null, `Overall ${y.overall.from_year} → ${y.overall.to_year}: `, h("strong", { class: changeCls(y.overall.change_pct) }, signed(y.overall.change_pct)),
      ` · about ${signed(y.overall.yearly_avg_pct)} a year`, real && y.overall.real_yearly_avg_pct !== undefined ? ` (${signed(y.overall.real_yearly_avg_pct)} a year after inflation)` : "", ".") : null,
    h("p", { class: "muted" }, y.note, real ? ` "After inflation" shows the real increase once ${y.inflation_pct}% a year price rise is removed (admins only; change the rate on the Investments page).` : ""),
    h("details", null, h("summary", { style: { cursor: "pointer", fontWeight: 600 } }, "Each recurring expense by year"),
      h("div", { class: "table-wrap" }, h("table", { class: "cards-sm" },
        h("thead", null, h("tr", null, h("th", null, "Expense"), ...y.years.map((r) => h("th", { class: "num" }, String(r.year))))),
        h("tbody", null, y.rules.map((x) => {
          const by = Object.fromEntries(x.by_year.map((b) => [b.year, b.amount]));
          return h("tr", null, h("td", { "data-label": "Expense" }, x.description),
            ...y.years.map((r) => h("td", { class: "num", "data-label": String(r.year) }, by[r.year] ? money(by[r.year], { whole: true }) : "—")));
        }))))));
}

function edit(rule, today) {
  const form = ruleForm(rule, today);
  dialog({
    title: rule ? "Change recurring expense" : "New recurring expense", body: form.body,
    actions: [{ label: "Cancel" }, { label: "Save", kind: "primary", handler: async () => {
      const v = form.value();
      if (!v.description || !v.amount || !v.category_id) { toast("Fill in what it is, the amount and the category.", "error"); return false; }
      if (v.redo_added_expenses && !(await confirmDialog(`The expenses already added for "${rule.description}" will be removed and added again from ${fmtDate(v.start_date)}. Continue?`, { ok: "Yes, redo them" }))) return false;
      try {
        if (rule) await api.patch(`/recurring-expenses/${rule.id}`, v); else await api.post("/recurring-expenses", v);
        if (v.redo_added_expenses) broadcast("expenses-changed");
        toast("Saved.", "success");
        load();
      } catch (e) { toast(errorText(e), "error"); return false; }
    } }],
  });
}

async function main() {
  const me = await initShell();
  canManage = me.permissions.includes("expenses.manage");
  isAdmin = me.permissions.includes("users.manage");
  const today = (await config()).today;
  [cats, members] = await Promise.all([api.get("/categories"), api.get("/users/members")]);
  clear($("main"),
    h("div", { class: "page-head" }, h("h1", null, "Recurring expenses"),
      canManage ? h("button", { class: "btn primary big", type: "button", onclick: () => edit(null, today) }, "➕ New") : null,
      canManage ? h("button", { class: "btn", type: "button", onclick: (e) => busy(e.currentTarget, async () => {
        try {
          const r = await api.post("/recurring-expenses/generate");
          toast(r.created ? `Added ${r.created} due expense(s).` : "Everything is already up to date.", "success");
          if (r.created) broadcast("expenses-changed");
          load();
        } catch (err) { toast(errorText(err), "error"); }
      }) }, "Add due ones now") : null),
    canManage ? null : h("div", { class: "alert info" }, "Only an administrator can add or change recurring expenses."),
    h("div", { class: "card" }, h("h2", null, "Coming up"), h("div", { id: "upcoming" })),
    h("h2", null, "All recurring expenses"),
    h("div", { id: "rules", class: "grid cols-2" }),
    h("div", { class: "card" }, h("h2", null, "📈 Year by year"), h("div", { id: "yearly", class: "table-wrap" })));
  await Promise.all([load(), loadYearly()]);
}

run(main);
