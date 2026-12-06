// Add or edit an expense. Big buttons, category chips, and an amount box that works
// like a calculator ("120+45.5*2", "500-10%"). ?id=123 edits; ?copy=123 pre-fills a copy.
import { api, broadcast, config } from "../api.js";
import { evaluate, isExpression } from "../calc.js";
import { initShell, run } from "../shell.js";
import { $, busy, clear, confirmDialog, errorText, h, money, params, PAYMENT_METHODS, toast } from "../ui.js";

let cats = [];
let members = [];
let editing = null;
let chosenCat = null;
let chosenMethod = "CASH";

function chipGroup(items, current, onPick, label) {
  const group = h("div", { class: "chips", role: "group", "aria-label": label });
  for (const [value, text] of items) {
    group.appendChild(h("button", { type: "button", class: "chip", "aria-pressed": String(String(value) === String(current)),
      onclick: (e) => {
        group.querySelectorAll(".chip").forEach((c) => c.setAttribute("aria-pressed", "false"));
        e.currentTarget.setAttribute("aria-pressed", "true");
        onPick(value);
      } }, text));
  }
  return group;
}

async function main() {
  const me = await initShell();
  const p = params();
  const cfg = await config();
  [cats, members] = await Promise.all([api.get("/categories"), api.get("/users/members")]);
  const source = p.id || p.copy ? await api.get(`/expenses/${p.id || p.copy}`) : null;
  editing = p.id ? source : null;
  if (editing && !editing.can_edit) {
    clear($("main"), h("div", { class: "alert error" }, "You can only change expenses you added yourself."), h("a", { href: "/expenses.html", class: "btn" }, "Back"));
    return;
  }
  chosenCat = source ? source.category_id : null;
  chosenMethod = source ? source.payment_method : "CASH";

  const msg = h("div", { "aria-live": "assertive" });
  const amount = h("input", { id: "amount", type: "text", inputmode: "decimal", class: "amount-input", autocomplete: "off",
    placeholder: "0.00", value: source ? source.amount : "", "aria-describedby": "amountHelp" });
  const amountOut = h("div", { id: "amountHelp", class: "hint" }, "You can type sums like 120+45 or 500-10%.");
  amount.addEventListener("input", () => {
    const v = evaluate(amount.value);
    amount.setAttribute("aria-invalid", amount.value && v === null ? "true" : "false");
    amountOut.textContent = !amount.value ? "You can type sums like 120+45 or 500-10%."
      : v === null ? "That does not look like a number." : isExpression(amount.value) ? `= ${money(v)}` : money(v);
  });
  amount.addEventListener("blur", () => { const v = evaluate(amount.value); if (v !== null && isExpression(amount.value)) { amount.value = v.toFixed(2); amount.dispatchEvent(new Event("input")); } });
  if (source) amount.dispatchEvent(new Event("input"));

  const date = h("input", { id: "date", type: "date", value: editing ? editing.expense_date : cfg.today, max: "2100-12-31", required: true });
  const desc = h("input", { id: "desc", type: "text", maxlength: "200", value: source ? source.description : "", placeholder: "e.g. Vegetables, milk, petrol", autocomplete: "off" });
  const sub = h("select", { id: "sub" });
  const fillSubs = () => {
    const c = cats.find((x) => x.id === chosenCat);
    const subs = c ? c.subcategories.filter((s) => s.is_active) : [];
    clear(sub, h("option", { value: "" }, subs.length ? "— none —" : "No sub-categories"),
      subs.map((s) => h("option", { value: s.id, selected: source && source.subcategory_id === s.id }, s.name)));
    sub.disabled = !subs.length;
  };
  const catChips = chipGroup(cats.map((c) => [c.id, `${c.icon} ${c.name}`]), chosenCat, (v) => { chosenCat = +v; fillSubs(); }, "Category");
  fillSubs();
  const methodChips = chipGroup(PAYMENT_METHODS.map(([v, l, i]) => [v, `${i} ${l}`]), chosenMethod, (v) => { chosenMethod = v; }, "Payment method");
  const paidBy = h("select", { id: "paidby" }, members.filter((m) => m.status === "ACTIVE").map((m) =>
    h("option", { value: m.id, selected: (source ? source.paid_by_id : me.id) === m.id }, m.full_name)));
  const notes = h("textarea", { id: "notes", maxlength: "1000" }, source ? source.notes || "" : "");
  const tags = h("input", { id: "tags", type: "text", value: source && source.tags ? source.tags.join(", ") : "", placeholder: "e.g. monthly, festival" });
  const receipt = h("input", { id: "receipt", type: "file", accept: "image/jpeg,image/png,image/webp,application/pdf" });

  const body = () => {
    const v = evaluate(amount.value);
    return {
      description: desc.value.trim(), amount: v === null ? "" : v.toFixed(2), expense_date: date.value,
      category_id: chosenCat, subcategory_id: sub.value ? +sub.value : null, payment_method: chosenMethod,
      paid_by_id: paidBy.value ? +paidBy.value : null, notes: notes.value.trim() || null,
      tags: tags.value.split(",").map((t) => t.trim()).filter(Boolean),
    };
  };
  const problems = (b) => {
    const out = [];
    if (!b.amount || +b.amount <= 0) out.push("Enter an amount greater than zero.");
    if (!b.description) out.push("Write what it was for.");
    if (!b.category_id) out.push("Pick a category.");
    if (!b.expense_date) out.push("Pick a date.");
    return out;
  };

  async function save(another, btn) {
    const b = body();
    const errs = problems(b);
    if (errs.length) {
      clear(msg, h("div", { class: "alert error", role: "alert" }, h("ul", null, errs.map((e) => h("li", null, e)))));
      msg.scrollIntoView({ block: "center" });
      return;
    }
    clear(msg);
    await busy(btn, async () => {
      let saved;
      try {
        if (editing) {
          const patch = { ...b };
          if (!patch.subcategory_id) { delete patch.subcategory_id; patch.clear_subcategory = true; }
          saved = await api.patch(`/expenses/${editing.id}`, patch);
        } else {
          saved = await api.post("/expenses", b);
        }
      } catch (err) {
        if (err.code === "DUPLICATE_WARNING") {
          const ok = await confirmDialog(`${err.message} Save it anyway?`, { title: "Looks like a duplicate", ok: "Yes, save it" });
          if (!ok) return;
          try { saved = await api.post("/expenses", { ...b, allow_duplicate: true }); } catch (e2) { return showErr(e2); }
        } else return showErr(err);
      }
      if (receipt.files[0]) {
        const fd = new FormData();
        fd.append("file", receipt.files[0]);
        try { await api.upload(`/expenses/${saved.id}/receipts`, fd); } catch (e) { toast(`Saved, but the receipt failed: ${errorText(e)}`, "error", 7000); }
      }
      broadcast("expenses-changed");
      toast(`Saved: ${saved.description} — ${money(saved.amount)}`, "success");
      if (another) {
        amount.value = ""; desc.value = ""; notes.value = ""; tags.value = ""; receipt.value = "";
        amount.dispatchEvent(new Event("input"));
        amount.focus();
      } else {
        const [y, m] = saved.expense_date.split("-");
        location.href = `/expenses.html?month=${y}-${m}&highlight=${saved.id}`;
      }
    });
  }
  const showErr = (err) => clear(msg, h("div", { class: "alert error", role: "alert" }, errorText(err)));

  const receipts = editing && editing.receipts.length ? h("div", { class: "field" }, h("label", null, "Saved receipts"),
    h("ul", null, editing.receipts.map((r) => h("li", null, h("a", { href: `/api/v1/receipts/${r.id}`, target: "_blank", rel: "noopener" }, r.original_filename), " ",
      h("button", { type: "button", class: "btn small", onclick: async (e) => {
        if (!(await confirmDialog("Remove this receipt?", { danger: true, ok: "Remove" }))) return;
        await api.del(`/receipts/${r.id}`);
        e.target.closest("li").remove();
      } }, "Remove"))))) : null;

  const saveBtn = h("button", { class: "btn primary big", type: "button", onclick: (e) => save(false, e.currentTarget) }, editing ? "💾 Save changes" : "💾 Save");
  const anotherBtn = editing ? null : h("button", { class: "btn big", type: "button", onclick: (e) => save(true, e.currentTarget) }, "Save & add another");
  const delBtn = editing ? h("button", { class: "btn danger", type: "button", onclick: async () => {
    if (!(await confirmDialog(`Delete "${editing.description}" (${money(editing.amount)})?`, { danger: true, ok: "Delete" }))) return;
    await api.del(`/expenses/${editing.id}`);
    broadcast("expenses-changed");
    toast("Expense deleted.", "success");
    location.href = "/expenses.html";
  } }, "🗑 Delete") : null;

  clear($("main"),
    h("div", { class: "page-head" }, h("h1", null, editing ? "Change expense" : p.copy ? "Copy expense" : "Add expense")),
    msg,
    h("div", { class: "card", style: { maxWidth: "46rem" } },
      h("div", { class: "field" }, h("label", { for: "amount" }, "Amount (₹)"), amount, amountOut),
      h("div", { class: "field" }, h("label", { for: "desc" }, "What was it for?"), desc),
      h("div", { class: "field" }, h("span", { class: "label", style: { fontWeight: 600, display: "block", marginBottom: ".3rem" } }, "Category"), catChips),
      h("div", { class: "grid cols-2" },
        h("div", { class: "field" }, h("label", { for: "date" }, "Date"), date,
          h("div", { class: "row", style: { marginTop: ".4rem" } },
            h("button", { type: "button", class: "btn small", onclick: () => { date.value = cfg.today; } }, "Today"),
            h("button", { type: "button", class: "btn small", onclick: () => {
              const d = new Date(cfg.today + "T00:00:00"); d.setDate(d.getDate() - 1);
              date.value = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
            } }, "Yesterday"))),
        h("div", { class: "field" }, h("label", { for: "paidby" }, "Paid by"), paidBy)),
      h("div", { class: "field" }, h("span", { style: { fontWeight: 600, display: "block", marginBottom: ".3rem" } }, "Paid with"), methodChips),
      h("details", { open: !!(source && (source.notes || source.subcategory_id || (source.tags || []).length)) },
        h("summary", { style: { cursor: "pointer", fontWeight: 600, padding: ".6rem 0" } }, "More details (optional)"),
        h("div", { class: "field" }, h("label", { for: "sub" }, "Sub-category"), sub),
        h("div", { class: "field" }, h("label", { for: "notes" }, "Notes"), notes),
        h("div", { class: "field" }, h("label", { for: "tags" }, "Tags (comma separated)"), tags),
        receipts,
        h("div", { class: "field" }, h("label", { for: "receipt" }, "Attach a bill photo or PDF"), receipt,
          h("div", { class: "hint" }, `JPG, PNG, WEBP or PDF, up to ${cfg.max_receipt_mb} MB. Only your household can see it.`))),
      h("div", { class: "row", style: { marginTop: "1rem" } }, saveBtn, anotherBtn, h("span", { class: "spacer" }), delBtn,
        h("a", { class: "btn", href: "/expenses.html" }, "Cancel"))));
  if (!source) amount.focus();
}

run(main);
