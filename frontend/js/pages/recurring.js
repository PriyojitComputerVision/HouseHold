// Recurring expenses (rent, maid salary, subscriptions): list, upcoming dues, add/pause/stop.
import { api, broadcast, config } from "../api.js";
import { evaluate } from "../calc.js";
import { initShell, run } from "../shell.js";
import { $, busy, clear, confirmDialog, dialog, errorText, field, fmtDate, h, methodLabel, money, PAYMENT_METHODS, pill, select, sumMoney, toast } from "../ui.js";

const FREQ = [["MONTHLY", "Every month"], ["WEEKLY", "Every week"], ["DAILY", "Every day"], ["QUARTERLY", "Every 3 months"], ["YEARLY", "Every year"]];
let canManage = false;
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
    start_date: h("input", { type: "date", value: rule ? rule.start_date : today, disabled: !!rule }),
    end_date: h("input", { type: "date", value: rule && rule.end_date ? rule.end_date : "" }),
    auto_create: h("input", { type: "checkbox", checked: rule ? rule.auto_create : true }),
  };
  const body = h("div", null,
    field("What is it?", f.description), field("Amount (₹)", f.amount, "You can type sums like 2500+500."),
    h("div", { class: "grid cols-2" }, field("Category", f.category_id), field("How often", f.frequency)),
    h("div", { class: "grid cols-2" }, field("Paid with", f.payment_method), field("Paid by", f.paid_by_id)),
    h("div", { class: "grid cols-2" }, field("First date", f.start_date), field("Last date (optional)", f.end_date)),
    h("label", { class: "check" }, f.auto_create, "Add it to expenses automatically when due"));
  const value = () => {
    const amt = evaluate(f.amount.value);
    const out = { description: f.description.value.trim(), amount: amt === null ? "" : amt.toFixed(2), category_id: +f.category_id.value,
      frequency: f.frequency.value, payment_method: f.payment_method.value, paid_by_id: f.paid_by_id.value ? +f.paid_by_id.value : null,
      end_date: f.end_date.value || null, auto_create: f.auto_create.checked };
    if (!rule) out.start_date = f.start_date.value;
    return out;
  };
  return { body, value };
}

async function load() {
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
    canManage ? h("div", { class: "row" },
      h("button", { class: "btn small", type: "button", onclick: () => edit(r, today) }, "Edit"),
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

function edit(rule, today) {
  const form = ruleForm(rule, today);
  dialog({
    title: rule ? "Change recurring expense" : "New recurring expense", body: form.body,
    actions: [{ label: "Cancel" }, { label: "Save", kind: "primary", handler: async () => {
      const v = form.value();
      if (!v.description || !v.amount || !v.category_id) { toast("Fill in what it is, the amount and the category.", "error"); return false; }
      try {
        if (rule) await api.patch(`/recurring-expenses/${rule.id}`, v); else await api.post("/recurring-expenses", v);
        toast("Saved.", "success");
        load();
      } catch (e) { toast(errorText(e), "error"); return false; }
    } }],
  });
}

async function main() {
  const me = await initShell();
  canManage = me.permissions.includes("expenses.manage");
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
    h("div", { id: "rules", class: "grid cols-2" }));
  await load();
}

run(main);
