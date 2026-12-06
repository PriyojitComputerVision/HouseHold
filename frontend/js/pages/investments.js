// Investments: LIC, PPF, NPS, mutual funds, shares, bonds, FD/RD, EPF, SSY, gold, property.
// Portfolio totals, gain and XIRR, allocation, holdings you can add/edit/delete (your own;
// admins any), cash-flow entries, value updates and a forecast with 95% ranges.
import { api, config } from "../api.js";
import { evaluate } from "../calc.js";
import { doughnut, upsert } from "../charts.js";
import { initShell, run } from "../shell.js";
import {
  $, busy, clear, confirmDialog, dialog, errorText, field, fmtDate, h, money, pct, pill, select, toast, toNum,
} from "../ui.js";

let me;
let types = [];
let members = [];
let today = "";
let years = 10;
let untilAge = null; // when set, project until the signed-in person reaches this age
let realMoney = false; // admins: show the forecast in today's money (inflation-adjusted)
const isAdmin = () => me && me.permissions.includes("users.manage");

const FREQ = [["NONE", "No regular payment"], ["MONTHLY", "Every month"], ["QUARTERLY", "Every 3 months"], ["HALF_YEARLY", "Every 6 months"], ["YEARLY", "Every year"]];
const COMP = [["YEARLY", "Yearly"], ["HALF_YEARLY", "Half-yearly"], ["QUARTERLY", "Quarterly"], ["MONTHLY", "Monthly"]];
const KINDS = [["CONTRIBUTION", "Money put in"], ["WITHDRAWAL", "Money taken out"], ["INCOME", "Dividend / interest received"], ["FEE", "Charges"]];
const typeInfo = (code) => types.find((t) => t.code === code) || { label: code, icon: "💼", kind: "market" };
const amt = (input) => { const v = evaluate(input.value); return v === null ? null : v.toFixed(2); };
const fail = (e) => toast(errorText(e), "error", 7000);

function gainSpan(v, p) {
  const n = toNum(v);
  if (n === null) return "—";
  return h("span", { class: n >= 0 ? "delta-down" : "delta-up" }, `${n >= 0 ? "▲ +" : "▼ "}${money(Math.abs(n))}${p !== null && p !== undefined ? ` (${pct(p)})` : ""}`);
}

// ------------------------------------------------------------------ add / edit form
function investmentForm(inv) {
  const t = h("select", { name: "type" }, types.map((x) => h("option", { value: x.code, selected: inv ? inv.type === x.code : x.code === "MUTUAL_FUND" }, `${x.icon} ${x.label}`)));
  const f = {
    name: h("input", { type: "text", maxlength: "120", value: inv ? inv.name : "", placeholder: "e.g. LIC Jeevan Anand, SBI PPF, Nifty 50 SIP" }),
    institution: h("input", { type: "text", maxlength: "120", value: inv ? inv.institution || "" : "", placeholder: "Bank, AMC, broker, LIC branch" }),
    reference: h("input", { type: "text", maxlength: "60", value: inv ? inv.reference || "" : "", autocomplete: "off" }),
    start_date: h("input", { type: "date", value: inv ? inv.start_date : today }),
    maturity_date: h("input", { type: "date", value: inv && inv.maturity_date ? inv.maturity_date : "" }),
    interest_rate: h("input", { type: "number", step: "0.01", min: "0", max: "50", value: inv && inv.interest_rate !== null ? toNum(inv.interest_rate) : "", inputmode: "decimal" }),
    compounding: select("compounding", COMP, inv ? inv.compounding : "YEARLY"),
    contribution_amount: h("input", { type: "text", inputmode: "decimal", value: inv && inv.contribution_amount ? toNum(inv.contribution_amount) : "" }),
    contribution_frequency: select("contribution_frequency", FREQ, inv ? inv.contribution_frequency : "NONE"),
    sum_assured: h("input", { type: "text", inputmode: "decimal", value: inv && inv.sum_assured ? toNum(inv.sum_assured) : "" }),
    expected_maturity_value: h("input", { type: "text", inputmode: "decimal", value: inv && inv.expected_maturity_value ? toNum(inv.expected_maturity_value) : "" }),
    owner_id: select("owner_id", members.map((m) => [m.id, m.full_name]), inv ? inv.owner_id : me.id),
    notes: h("textarea", { maxlength: "1000" }, inv ? inv.notes || "" : ""),
    opening_amount: h("input", { type: "text", inputmode: "decimal", placeholder: "Amount invested at the start" }),
    invested_so_far: h("input", { type: "text", inputmode: "decimal", placeholder: "e.g. 2,40,000" }),
    current_value: h("input", { type: "text", inputmode: "decimal", placeholder: "Today's value, if you know it" }),
  };
  const rateHint = h("span");
  const rateBox = h("div", { class: "grid cols-2" }, field("Interest rate (% a year)", f.interest_rate, rateHint), field("Interest added", f.compounding));
  // What has been paid so far: no need to type every past payment.
  // When changing an investment, the payments are kept unless the person chooses to redo them
  // (for example after correcting a wrong start date).
  const HISTORY = [
    ...(inv ? [["keep", "Keep the payments as they are"]] : []),
    ["total", inv ? "Redo: I know the total I have paid so far" : "I know the total I have paid so far"],
    ["regular", inv ? "Redo: I have paid the regular amount since the start date" : "I have paid the regular amount since the start date"],
    ["opening", inv ? "Redo: one amount at the start" : "One amount at the start"],
    ["none", inv ? "Remove the payments put in so far" : "Nothing yet / I will add payments later"]];
  const hist = h("div", { class: "stack", role: "radiogroup", "aria-label": "What has been paid so far" },
    HISTORY.map(([v, label], i) => h("label", { class: "check" }, h("input", { type: "radio", name: "hist", value: v, checked: i === 0 }), label)));
  const histValue = () => (hist.querySelector("input:checked") || {}).value;
  const totalBox = field("Total paid so far (₹)", f.invested_so_far, "We spread it over your regular payment dates (or put it on the start date) for the return calculation.");
  const openingBox = field("Amount invested at start (₹)", f.opening_amount);
  const regularNote = h("div", { class: "hint" }, "Every past payment is filled in from the start date using the regular amount and how often you pay below.");
  const syncHist = () => { const v = histValue(); totalBox.hidden = v !== "total"; openingBox.hidden = v !== "opening"; regularNote.hidden = v !== "regular"; };
  hist.addEventListener("change", syncHist);
  syncHist();
  const licBox = h("div", { class: "grid cols-2" }, field("Sum assured (₹)", f.sum_assured), field("Expected maturity amount (₹, optional)", f.expected_maturity_value));
  const sync = () => {
    const k = typeInfo(t.value);
    rateBox.hidden = k.kind !== "fixed";
    rateHint.textContent = k.typical_rate ? `Not sure? Leave it empty: about ${k.typical_rate}% a year is assumed (shown as an assumption).` : "";
    licBox.hidden = t.value !== "LIC";
  };
  t.addEventListener("change", sync);
  sync();
  const body = h("div", null,
    field("Type", t), field("Name", f.name),
    h("div", { class: "grid cols-2" }, field("Where (institution)", f.institution), field("Policy / folio / account no.", f.reference, "Stored encrypted.")),
    h("div", { class: "grid cols-2" }, field("Start date", f.start_date), field("Maturity date (if any)", f.maturity_date)),
    rateBox, licBox,
    h("div", { class: "grid cols-2" }, field("Regular payment (SIP / premium / deposit) ₹", f.contribution_amount),
      field("How often", f.contribution_frequency, "Monthly, quarterly, half-yearly or yearly.")),
    h("fieldset", { class: "card", style: { padding: ".8rem 1rem", margin: ".6rem 0" } },
      h("legend", null, inv ? "Payments made so far" : "What have you paid so far?"),
      inv ? h("p", { class: "hint" }, "Corrected the start date or the regular payment? Choose a \"Redo\" option and the past payments are worked out again from the new dates. Money taken out, interest and values are not touched.") : null,
      hist, totalBox, openingBox, regularNote,
      inv ? null : field("Value today (₹, optional)", f.current_value, "From the latest statement, app or passbook, if you know it.")),
    field("Belongs to", f.owner_id), field("Notes", f.notes));
  const value = () => {
    const out = {
      name: f.name.value.trim(), type: t.value, institution: f.institution.value.trim() || null, reference: f.reference.value.trim() || null,
      start_date: f.start_date.value, maturity_date: f.maturity_date.value || null,
      interest_rate: rateBox.hidden || f.interest_rate.value === "" ? null : String(f.interest_rate.value),
      compounding: f.compounding.value, contribution_amount: amt(f.contribution_amount), contribution_frequency: f.contribution_frequency.value,
      sum_assured: licBox.hidden ? null : amt(f.sum_assured), expected_maturity_value: licBox.hidden ? null : amt(f.expected_maturity_value),
      owner_id: +f.owner_id.value, notes: f.notes.value.trim() || null,
    };
    const v = histValue();
    if (!inv) out.current_value = amt(f.current_value);
    if (!inv || v !== "keep") {
      out.invested_so_far = v === "total" ? amt(f.invested_so_far) : null;
      out.opening_amount = v === "opening" ? amt(f.opening_amount) : null;
      out.paid_regularly_since_start = v === "regular";
      if (inv) out.rebuild_history = true;
    }
    return out;
  };
  return { body, value };
}

function edit(inv) {
  const form = investmentForm(inv);
  dialog({
    title: inv ? `Change ${inv.name}` : "Add an investment", body: form.body,
    actions: [{ label: "Cancel" }, { label: "Save", kind: "primary", handler: async () => {
      const v = form.value();
      if (!v.name || !v.start_date) { toast("Please give a name and a start date.", "error"); return false; }
      if (v.rebuild_history && !(await confirmDialog("The money-put-in entries of this investment will be worked out again from the start date. Continue?", { ok: "Yes, redo them" }))) return false;
      try {
        if (inv) await api.patch(`/investments/${inv.id}`, v); else await api.post("/investments", v);
        toast("Saved.", "success");
        load();
      } catch (e) { fail(e); return false; }
    } }],
  });
}

// Correct one entry: date, type or amount.
function editEntry(x, inv, done) {
  const d = h("input", { type: "date", value: x.date, min: inv.start_date, max: today, "aria-label": "Date" });
  const k = select("kind", KINDS, x.kind, { "aria-label": "Type of entry" });
  const a = h("input", { type: "text", inputmode: "decimal", value: toNum(x.amount), "aria-label": "Amount" });
  dialog({
    title: "Change this entry",
    body: h("div", null, field("Date", d, `From ${fmtDate(inv.start_date)} (the start date) to today.`), field("Type", k), field("Amount (₹)", a)),
    actions: [{ label: "Cancel" }, { label: "Save", kind: "primary", handler: async () => {
      const amount = amt(a);
      if (!amount || +amount <= 0) { toast("Enter an amount.", "error"); return false; }
      try {
        await api.patch(`/investments/transactions/${x.id}`, { txn_date: d.value, kind: k.value, amount });
        toast("Entry changed.", "success");
        setTimeout(done, 0);
      } catch (err) { fail(err); return false; }
    } }],
  });
}

// ------------------------------------------------------------------ detail
async function detail(id) {
  let inv;
  try { inv = await api.get(`/investments/${id}`); } catch (e) { return fail(e); }
  const s = inv.summary;
  const tDate = h("input", { type: "date", value: today, max: today, "aria-label": "Date" });
  const tKind = select("kind", KINDS, "CONTRIBUTION", { "aria-label": "Type of entry" });
  const tAmt = h("input", { type: "text", inputmode: "decimal", placeholder: "Amount ₹", "aria-label": "Amount" });
  const vDate = h("input", { type: "date", value: today, max: today, "aria-label": "Valuation date" });
  const vAmt = h("input", { type: "text", inputmode: "decimal", placeholder: "Value ₹", "aria-label": "Value" });
  const reopen = () => { d.close(); detail(id); load(); };

  const body = h("div", { class: "stack" },
    h("div", { class: "row" }, pill(inv.type_label, inv.kind === "fixed" ? "ok" : "warning"), inv.is_active ? null : pill("closed", "danger"),
      h("span", { class: "muted" }, [inv.institution, inv.reference ? `No. ${inv.reference}` : null, inv.owner_name].filter(Boolean).join(" · "))),
    h("div", { class: "grid cols-2" },
      h("div", { class: "stat" }, h("div", { class: "label" }, "Value now"), h("div", { class: "value" }, money(s.current_value)), h("div", { class: "sub" }, s.value_basis)),
      h("div", { class: "stat" }, h("div", { class: "label" }, "Gain"), h("div", { class: "value" }, gainSpan(s.gain, s.gain_pct)),
        h("div", { class: "sub" }, `Put in ${money(s.contributed)} · XIRR ${s.xirr_pct === null ? "—" : pct(s.xirr_pct)}`))),
    h("dl", { class: "kv" },
      h("dt", null, "Started"), h("dd", null, fmtDate(inv.start_date)), h("dt", null, "Matures"), h("dd", null, fmtDate(inv.maturity_date)),
      h("dt", null, "Rate"), h("dd", null, inv.interest_rate !== null ? `${toNum(inv.interest_rate)}% a year` : "—"),
      h("dt", null, "Regular payment"), h("dd", null, inv.contribution_amount ? `${money(inv.contribution_amount)} · ${FREQ.find((f) => f[0] === inv.contribution_frequency)?.[1]}` : "—"),
      inv.sum_assured ? [h("dt", null, "Sum assured"), h("dd", null, money(inv.sum_assured))] : null),
    inv.can_edit ? h("div", null, h("h3", null, "Add an entry"),
      h("div", { class: "row" }, tDate, tKind, tAmt, h("button", { class: "btn primary", type: "button", onclick: (e) => busy(e.currentTarget, async () => {
        const a = amt(tAmt);
        if (!a || +a <= 0) return toast("Enter an amount.", "error");
        try { await api.post(`/investments/${id}/transactions`, { txn_date: tDate.value, kind: tKind.value, amount: a }); toast("Added.", "success"); reopen(); } catch (err) { fail(err); }
      }) }, "Add")),
      h("h3", null, "Update the value"),
      h("p", { class: "muted" }, "Copy it from your statement, app or passbook. Regular updates make the forecast smarter."),
      h("div", { class: "row" }, vDate, vAmt, h("button", { class: "btn primary", type: "button", onclick: (e) => busy(e.currentTarget, async () => {
        const a = amt(vAmt);
        if (a === null) return toast("Enter the value.", "error");
        try { await api.put(`/investments/${id}/valuations`, { as_of: vDate.value, value: a }); toast("Value saved.", "success"); reopen(); } catch (err) { fail(err); }
      }) }, "Save value"))) : h("p", { class: "muted" }, "Only the owner or an administrator can change this investment."),
    h("h3", null, "Entries"),
    inv.transactions.length ? h("table", { class: "cards-sm" }, h("tbody", null, inv.transactions.map((x) => h("tr", null,
      h("td", { "data-label": "Date" }, fmtDate(x.date)), h("td", { "data-label": "Type" }, KINDS.find((k) => k[0] === x.kind)?.[1] || x.kind),
      h("td", { class: "num", "data-label": "Amount" }, money(x.amount)),
      h("td", { "data-label": "" }, inv.can_edit ? h("div", { class: "row" },
        h("button", { class: "btn small ghost", type: "button", "aria-label": "Change entry", onclick: () => editEntry(x, inv, reopen) }, "✏️"),
        h("button", { class: "btn small ghost", type: "button", "aria-label": "Delete entry", onclick: async () => {
          if (!(await confirmDialog(`Delete this entry of ${money(x.amount)}?`, { danger: true, ok: "Delete" }))) return;
          try { await api.del(`/investments/transactions/${x.id}`); reopen(); } catch (err) { fail(err); }
        } }, "🗑")) : null))))) : h("p", { class: "muted" }, "No entries yet."),
    inv.can_edit && inv.transactions.length > 1 ? h("button", { class: "btn small danger", type: "button", onclick: async () => {
      if (!(await confirmDialog(`Delete all ${inv.transactions.length} entries of “${inv.name}”? The investment itself stays.`, { danger: true, ok: "Delete all" }))) return;
      try { const r = await api.del(`/investments/${id}/transactions`); toast(r.message, "success"); reopen(); } catch (err) { fail(err); }
    } }, "🗑 Delete all entries") : null,
    h("h3", null, "Value history"),
    inv.valuations.length ? h("table", { class: "cards-sm" }, h("tbody", null, inv.valuations.map((v) => h("tr", null,
      h("td", { "data-label": "Date" }, fmtDate(v.as_of)), h("td", { class: "num", "data-label": "Value" }, money(v.value)),
      h("td", { "data-label": "" }, inv.can_edit ? h("button", { class: "btn small ghost", type: "button", "aria-label": "Delete value", onclick: async () => {
        if (!(await confirmDialog("Delete this value?", { danger: true, ok: "Delete" }))) return;
        try { await api.del(`/investments/valuations/${v.id}`); reopen(); } catch (err) { fail(err); }
      } }, "🗑") : null))))) : h("p", { class: "muted" }, "No values yet."));
  const actions = [{ label: "Close", kind: "primary" }];
  if (inv.can_edit) {
    actions.unshift({ label: "🗑 Delete", kind: "danger", handler: async () => {
      if (!(await confirmDialog(`Delete “${inv.name}” and all its entries?`, { danger: true, ok: "Delete" }))) return false;
      try { await api.del(`/investments/${id}`); toast("Investment deleted.", "success"); load(); } catch (e) { fail(e); return false; }
    } });
    actions.unshift({ label: "✏️ Edit", handler: () => { setTimeout(() => edit(inv), 0); } });
  }
  const d = dialog({ title: `${inv.icon} ${inv.name}`, body, actions });
}

// ------------------------------------------------------------------ page
async function loadForecast() {
  let f;
  try {
    f = await api.get("/investments/forecast", untilAge ? { until_age: untilAge } : { years });
  } catch (e) {
    untilAge = null;
    clear($("#fcText"), h("div", { class: "alert warning" }, errorText(e),
      e.code === "DATE_OF_BIRTH_MISSING" ? [" ", h("a", { href: "/profile.html" }, "Open My profile")] : null));
    return;
  }
  const yrs = f.years;
  const age = f.age;
  const infl = f.inflation; // only sent to admins
  const real = Boolean(realMoney && infl);
  // Inflation-adjusted figures replace the plain ones when "today's money" is on.
  const p = f.portfolio.map((x) => (real ? { ...x, p2_5: x.p2_5_real, p50: x.p50_real, p97_5: x.p97_5_real,
    planned_contributions: x.planned_contributions_real } : x));
  const nominalLast = f.portfolio[f.portfolio.length - 1];
  $("#fcCard").hidden = !f.holdings.length;
  if (!f.holdings.length) return;
  const labels = p.map((x) => (x.year === 0 ? "Now" : age ? `Age ${age.current_age + x.year}` : `${x.year}y`));
  upsert($("#fcChart"), {
    type: "line",
    data: {
      labels,
      datasets: [
        { label: "Likely (middle)", data: p.map((x) => x.p50), borderColor: "#1f6feb", backgroundColor: "#1f6feb", tension: 0.25, pointRadius: 3 },
        { label: "Low end of 95% range", data: p.map((x) => x.p2_5), borderColor: "rgba(31,111,235,.35)", backgroundColor: "rgba(31,111,235,.12)", fill: "+1", borderDash: [5, 4], pointRadius: 0 },
        { label: "High end of 95% range", data: p.map((x) => x.p97_5), borderColor: "rgba(31,111,235,.35)", backgroundColor: "rgba(31,111,235,.12)", fill: false, borderDash: [5, 4], pointRadius: 0 },
        { label: "Money you will have put in", data: p.map((x) => toNum(f.current_value) + x.planned_contributions), borderColor: "#868e96", borderDash: [2, 3], pointRadius: 0 },
      ],
    },
    options: { interaction: { mode: "index", intersect: false }, plugins: { legend: { position: "bottom" } } },
  });
  const last = p[p.length - 1];
  const toggle = infl ? h("label", { class: "check" },
    h("input", { type: "checkbox", checked: realMoney, onchange: (e) => { realMoney = e.target.checked; loadForecast(); } }),
    `Show in today's money (after ${infl.pct}% a year inflation)`) : null;
  clear($("#fcText"),
    toggle,
    real ? h("div", { class: "alert info" }, infl.note, " Plain amount at the end: ", h("strong", null, money(nominalLast.p50, { whole: true })),
      "; in today's money: ", h("strong", null, money(nominalLast.p50_real, { whole: true })), ".") : null,
    h("p", null, real ? "In today's money, " : "", age ? `By age ${age.until_age} (in about ${yrs} years) your investments are most likely to be worth about `
      : `In ${yrs} years your investments are most likely to be worth about `, h("strong", null, money(last.p50, { whole: true })),
      ". With 95% confidence, between ", h("strong", null, money(last.p2_5, { whole: true })), " and ", h("strong", null, money(last.p97_5, { whole: true })), "."),
    h("p", { class: "muted" }, f.method_note),
    h("details", null, h("summary", { style: { cursor: "pointer", fontWeight: 600 } }, "How each investment is forecast (and how well the model tested)"),
      h("div", { class: "table-wrap", style: { marginTop: ".6rem" } }, h("table", { class: "cards-sm" },
        h("thead", null, h("tr", null, ["Investment", "Method", "Test on your history", `In ${yrs} years (95% range)`, "At maturity"].map((x) => h("th", null, x)))),
        h("tbody", null, f.holdings.map((x) => {
          const bt = x.details && x.details.backtest;
          const end = x.projection[x.projection.length - 1];
          return h("tr", null, h("td", { "data-label": "Investment" }, x.name),
            h("td", { "data-label": "Method" }, h("strong", null, x.method), h("div", { class: "muted" }, x.method_note)),
            h("td", { "data-label": "Test" }, bt ? `${bt.periods} periods. Loss (MAE) ${bt.model_mae} [95% CI ${bt.model_mae_ci95 ? bt.model_mae_ci95.join("–") : "—"}] vs no-growth ${bt.baseline_mae}. 95% range held ${bt.interval_coverage_95}% of the time.` : "Not enough history yet"),
            h("td", { class: "num", "data-label": "Range" }, `${money(real ? end.p50_real : end.p50, { whole: true })}`,
              h("div", { class: "muted" }, `${money(real ? end.p2_5_real : end.p2_5, { whole: true })} – ${money(real ? end.p97_5_real : end.p97_5, { whole: true })}`)),
            h("td", { class: "num", "data-label": "Maturity" }, x.maturity ? [`${fmtDate(x.maturity.date)}: ${money(x.maturity.p50, { whole: true })}`,
              x.maturity.p2_5 !== x.maturity.p97_5 ? h("div", { class: "muted" }, `${money(x.maturity.p2_5, { whole: true })} – ${money(x.maturity.p97_5, { whole: true })}`) : null] : "—"));
        }))))));
}

async function load() {
  const [pf, list] = await Promise.all([api.get("/investments/portfolio"), api.get("/investments", { include_closed: true })]);
  clear($("#cards"),
    h("div", { class: "stat" }, h("div", { class: "label" }, "Total value now"), h("div", { class: "value" }, money(pf.current_value)), h("div", { class: "sub" }, `${pf.count} investments`)),
    h("div", { class: "stat" }, h("div", { class: "label" }, "Money put in"), h("div", { class: "value" }, money(pf.contributed)), h("div", { class: "sub" }, `Taken out ${money(pf.withdrawn)}`)),
    h("div", { class: "stat" }, h("div", { class: "label" }, "Gain so far"), h("div", { class: "value" }, gainSpan(pf.gain, pf.gain_pct)),
      h("div", { class: "sub" }, `Yearly return (XIRR): ${pf.xirr_pct === null ? "—" : pct(pf.xirr_pct)}`)));
  $("#allocCard").hidden = !pf.by_type.length;
  doughnut($("#alloc"), pf.by_type.map((b) => ({ label: b.label, icon: b.icon, amount: b.current_value })));
  clear($("#allocList"), pf.by_type.map((b) => h("li", null, `${b.icon} ${b.label}: `, h("strong", null, money(b.current_value)), ` (${pct(b.pct)})`)));
  clear($("#upcoming"), pf.upcoming.length ? h("ul", null, pf.upcoming.map((u) => h("li", null, `${fmtDate(u.date)} — ${u.name}: `,
    u.kind === "maturity" ? h("strong", null, "matures") : ["payment due ", h("strong", null, money(u.amount))]))) : h("p", { class: "muted" }, "Nothing due in the next year."));

  const groups = new Map();
  for (const i of list) {
    if (!groups.has(i.type)) groups.set(i.type, []);
    groups.get(i.type).push(i);
  }
  clear($("#list"), list.length ? [...groups.entries()].map(([type, items]) => {
    const info = typeInfo(type);
    return h("div", { class: "card" }, h("h2", null, `${info.icon} ${info.label}`),
      h("div", { class: "table-wrap" }, h("table", { class: "cards-sm" },
        h("thead", null, h("tr", null, ["Name", "Belongs to", "Put in", "Value now", "Gain", ""].map((x, k) => h("th", { class: k >= 2 && k <= 4 ? "num" : "" }, x)))),
        h("tbody", null, items.map((i) => h("tr", { style: { opacity: i.is_active ? 1 : 0.6 } },
          h("td", { "data-label": "Name" }, h("strong", null, i.name), i.maturity_date ? h("div", { class: "muted" }, `Matures ${fmtDate(i.maturity_date)}`) : null),
          h("td", { "data-label": "Belongs to" }, i.owner_name || "—"),
          h("td", { class: "num", "data-label": "Put in" }, money(i.summary.contributed)),
          h("td", { class: "num", "data-label": "Value now" }, money(i.summary.current_value)),
          h("td", { class: "num", "data-label": "Gain" }, gainSpan(i.summary.gain, i.summary.gain_pct)),
          h("td", { "data-label": "" }, h("button", { class: "btn small", type: "button", onclick: () => detail(i.id) }, i.can_edit ? "Open / edit" : "Open"))))))));
  }) : h("div", { class: "empty card" }, "No investments yet. Press “Add an investment” to start — LIC, PPF, NPS, mutual funds, shares, bonds and more."));
  await loadForecast();
}

// Admins: inflation and the expected yearly return for each kind of investment (used when there is no
// rate or not enough statement history). Defaults are labelled estimates; changes apply to the whole household.
async function loadAssumptions() {
  if (!isAdmin()) return;
  let a;
  try { a = await api.get("/investments/assumptions"); } catch { return; }
  const inflation = h("input", { type: "number", step: "0.1", min: "0", max: "30", value: a.inflation_pct, inputmode: "decimal", "aria-label": "Inflation % a year", style: { maxWidth: "7rem" } });
  const inputs = Object.fromEntries(a.rates.map((r) => [r.type, h("input", { type: "number", step: "0.1", min: "-20", max: "40", value: r.pct, inputmode: "decimal", "aria-label": `${r.label} % a year`, style: { maxWidth: "7rem" } })]));
  clear($("#assumptions"), h("details", { class: "card" },
    h("summary", { style: { cursor: "pointer", fontWeight: 700, fontSize: "1.15rem" } }, "⚙️ Assumptions: inflation and expected returns (admins only)"),
    h("p", { class: "muted" }, "Used for forecasts when an investment has no rate of its own or not enough statement history (for example NPS or a mutual fund SIP). They are estimates, not promises: change them to your own view."),
    h("div", { class: "row" }, h("label", null, "Inflation (% a year)"), inflation, h("span", { class: "muted" }, `Estimate: ${a.inflation_default_pct}%`)),
    h("div", { class: "table-wrap" }, h("table", { class: "cards-sm" },
      h("thead", null, h("tr", null, h("th", null, "Investment"), h("th", { class: "num" }, "Expected % a year"), h("th", { class: "num" }, "Estimate"))),
      h("tbody", null, a.rates.map((r) => h("tr", null, h("td", { "data-label": "Investment" }, `${r.icon} ${r.label}`),
        h("td", { class: "num", "data-label": "Expected % a year" }, inputs[r.type]),
        h("td", { class: "num", "data-label": "Estimate" }, `${r.default_pct}%`, r.custom ? h("div", { class: "muted" }, "changed") : null)))))),
    h("div", { class: "row" },
      h("button", { class: "btn primary", type: "button", onclick: (e) => busy(e.currentTarget, async () => {
        const rates = Object.fromEntries(Object.entries(inputs).map(([k, el]) => [k, el.value === "" ? null : String(el.value)]));
        try {
          await api.put("/investments/assumptions", { inflation_pct: inflation.value === "" ? null : String(inflation.value), reset_inflation: inflation.value === "", rates });
          toast("Assumptions saved. Forecasts updated.", "success");
          types = await api.get("/investments/types");
          loadAssumptions(); load();
        } catch (err) { fail(err); }
      }) }, "Save"),
      h("button", { class: "btn ghost", type: "button", onclick: (e) => busy(e.currentTarget, async () => {
        if (!(await confirmDialog("Put inflation and every expected return back to the estimates?", { ok: "Use estimates" }))) return;
        try {
          await api.put("/investments/assumptions", { reset_inflation: true, rates: Object.fromEntries(a.rates.map((r) => [r.type, null])) });
          toast("Back to the estimates.", "success");
          types = await api.get("/investments/types");
          loadAssumptions(); load();
        } catch (err) { fail(err); }
      }) }, "Use the estimates"))));
}

async function main() {
  me = await initShell();
  today = (await config()).today;
  [types, members] = await Promise.all([api.get("/investments/types"), api.get("/users/members")]);
  members = members.filter((m) => m.status === "ACTIVE");
  const yearsSel = select("years", [[5, "5 years"], [10, "10 years"], [15, "15 years"], [20, "20 years"], [30, "30 years"],
    ["age", "Until my age…"]], years, { "aria-label": "Forecast years", style: "max-width:12rem" });
  const ageInput = h("input", { type: "number", min: "1", max: "110", value: "60", inputmode: "numeric", "aria-label": "Age", style: { maxWidth: "6rem" } });
  const ageBox = h("span", { class: "row", hidden: true, style: { gap: ".4rem" } }, h("span", null, "Age"), ageInput,
    h("button", { class: "btn small primary", type: "button", onclick: () => { untilAge = +ageInput.value || 60; loadForecast(); } }, "Show"));
  yearsSel.addEventListener("change", () => {
    ageBox.hidden = yearsSel.value !== "age";
    if (yearsSel.value === "age") {
      if (!me.date_of_birth) {
        clear($("#fcText"), h("div", { class: "alert warning" }, "Add your date of birth in ", h("a", { href: "/profile.html" }, "My profile"),
          " to project until an age."));
        return;
      }
      untilAge = +ageInput.value || 60;
    } else { untilAge = null; years = +yearsSel.value; }
    loadForecast();
  });
  clear($("main"),
    h("div", { class: "page-head" }, h("h1", null, "Investments"), h("button", { class: "btn primary big", type: "button", onclick: () => edit(null) }, "➕ Add an investment")),
    h("div", { id: "cards", class: "grid cols-3" }),
    h("div", { class: "grid cols-2", style: { marginTop: "1rem" } },
      h("div", { class: "card", id: "allocCard" }, h("h2", null, "Where it is invested"), h("div", { class: "chart-box" }, h("canvas", { id: "alloc", role: "img", "aria-label": "Allocation" })), h("ul", { id: "allocList", class: "muted" })),
      h("div", { class: "card" }, h("h2", null, "Coming up"), h("div", { id: "upcoming" }))),
    h("div", { class: "card", id: "fcCard" }, h("div", { class: "card-head" }, h("h2", null, "🔮 Forecast"), h("span", { class: "row", style: { gap: ".5rem", flexWrap: "wrap" } }, yearsSel, ageBox)),
      h("div", { class: "chart-box tall" }, h("canvas", { id: "fcChart", role: "img", "aria-label": "Investment forecast with 95% range" })),
      h("div", { id: "fcText" })),
    h("div", { id: "assumptions" }),
    h("div", { id: "list" }));
  await Promise.all([load(), loadAssumptions()]);
}

run(main);
