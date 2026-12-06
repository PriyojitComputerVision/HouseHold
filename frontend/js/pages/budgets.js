// Budgets: live utilisation bars, +5% / −5% / custom % with an instant preview of the new
// amounts (and chart) before saving, per-category amounts, copy previous month, history.
import { api, broadcast, onBroadcast } from "../api.js";
import { bars, line } from "../charts.js";
import { initShell, run } from "../shell.js";
import { $, addMonths, bar, busy, clear, confirmDialog, errorText, h, money, monthName, params, pct, toast, toNum } from "../ui.js";

let me;
let canManage = false;
let ym = [0, 0];
let data = null;
let previewPct = 0;

const lvl = (u) => (u === null ? "" : u >= 100 ? "over" : u >= 85 ? "danger" : u >= 70 ? "warning" : "");
const scaled = (v) => (v === null ? null : Math.round(toNum(v) * (1 + previewPct / 100) * 100) / 100);

function budgetRow(e, isOverall) {
  const b = scaled(e.budget);
  const spent = toNum(e.spent);
  const util = b ? Math.round((spent / b) * 1000) / 10 : null;
  const remaining = b === null ? null : Math.round((b - spent) * 100) / 100;
  const input = canManage ? h("input", { type: "number", min: "0", step: "100", inputmode: "decimal", value: e.budget === null ? "" : toNum(e.budget),
    "aria-label": `Budget for ${e.name}`, style: { maxWidth: "9rem" } }) : null;
  const save = canManage ? h("button", { class: "btn small", type: "button", onclick: (ev) => busy(ev.currentTarget, async () => {
    if (input.value === "") return toast("Type an amount first.", "error");
    try {
      await api.put("/budgets", { year: ym[0], month: ym[1], category_id: isOverall ? null : e.category_id, amount: (+input.value).toFixed(2) });
      toast(`Budget saved for ${e.name}.`, "success");
      broadcast("budgets-changed");
      await load();
    } catch (err) { toast(errorText(err), "error"); }
  }) }, "Save") : null;
  const remove = canManage && e.budget_id && !e.inherited_from ? h("button", { class: "btn small ghost", type: "button", "aria-label": `Remove budget for ${e.name}`, onclick: async () => {
    if (!(await confirmDialog(`Remove the budget for ${e.name}? Future months will no longer inherit it.`, { danger: true, ok: "Remove" }))) return;
    await api.del(`/budgets/${e.budget_id}`);
    await load();
  } }, "✕") : null;
  return h("div", { class: isOverall ? "" : "card", style: isOverall ? null : { padding: ".8rem 1rem" } },
    h("div", { class: "row" }, h("strong", { style: { fontSize: isOverall ? "1.2rem" : "1.05rem" } }, `${e.icon || ""} ${e.name}`),
      h("span", { class: "spacer" }), util !== null ? h("span", { class: `pill ${lvl(util) || "ok"}` }, pct(util)) : h("span", { class: "muted" }, "no budget")),
    b !== null ? bar(util, lvl(util)) : null,
    h("div", { class: "row muted", style: { marginTop: ".3rem" } },
      h("span", null, "Spent ", h("strong", null, money(spent))),
      b !== null ? h("span", null, " of ", h("strong", null, money(b)), previewPct ? h("span", { class: "pill warning" }, `preview ${previewPct > 0 ? "+" : ""}${previewPct}%`) : null) : null,
      remaining !== null ? h("span", { class: remaining < 0 ? "delta-up" : "delta-down" }, remaining < 0 ? `Over by ${money(-remaining)}` : `${money(remaining)} left`) : null,
      e.inherited_from ? h("span", null, `(carried from ${e.inherited_from})`) : null),
    canManage ? h("div", { class: "row", style: { marginTop: ".5rem" } }, input, save, remove) : null);
}

function render() {
  const o = data.overall;
  const ob = scaled(o.budget);
  const proj = toNum(o.run_rate_projection);
  clear($("#overall"),
    budgetRow({ ...o, name: "Whole household" }, true),
    h("p", { class: "muted", style: { marginTop: ".6rem" } },
      `Day ${o.days_elapsed} of ${o.days_in_month}. At this pace the month will end near `, h("strong", null, money(proj)),
      ob ? (proj > ob ? h("span", { class: "delta-up" }, ` — about ${money(proj - ob)} over budget.`) : h("span", { class: "delta-down" }, " — within budget.")) : "."));
  clear($("#cats"), data.categories.map((c) => budgetRow(c, false)));
  const withB = data.categories.filter((c) => c.budget !== null);
  $("#bvaWrap").hidden = !withB.length;
  bars($("#bva"), withB.map((c) => c.name), [
    { label: previewPct ? `Budget (preview ${previewPct > 0 ? "+" : ""}${previewPct}%)` : "Budget", color: "#9aa6bb", data: withB.map((c) => scaled(c.budget)) },
    { label: "Spent", color: "#1f6feb", data: withB.map((c) => toNum(c.spent)) }]);
}

async function load() {
  $("#month").textContent = monthName(ym[0], ym[1]);
  data = await api.get("/budgets", { year: ym[0], month: ym[1] });
  render();
  const hist = await api.get("/budgets/history", { months: 12 });
  line($("#hist"), hist.map((x) => x.label), [
    { label: "Budget", color: "#9aa6bb", data: hist.map((x) => toNum(x.budget)), borderDash: [6, 4] },
    { label: "Spent", color: "#1f6feb", data: hist.map((x) => toNum(x.spent)), fill: true }]);
}

function adjustPanel() {
  const out = h("output", { style: { fontWeight: 800, minWidth: "4rem", textAlign: "center", fontSize: "1.3rem" } }, "0%");
  const slider = h("input", { type: "range", min: "-50", max: "50", step: "1", value: "0", "aria-label": "Change all budgets by percent", style: { flex: "1 1 12rem" } });
  const custom = h("input", { type: "number", min: "-99", max: "500", step: "0.5", placeholder: "%", "aria-label": "Custom percent", style: { maxWidth: "6rem" } });
  const setPreview = (v) => {
    previewPct = Math.max(-99, Math.min(500, Math.round(v * 10) / 10));
    out.textContent = `${previewPct > 0 ? "+" : ""}${previewPct}%`;
    if (Math.abs(previewPct) <= 50) slider.value = String(previewPct);
    render();
  };
  slider.addEventListener("input", () => setPreview(+slider.value));
  custom.addEventListener("input", () => { if (custom.value !== "") setPreview(+custom.value); });
  const step = (d) => h("button", { class: "btn", type: "button", onclick: () => setPreview(previewPct + d) }, `${d > 0 ? "+" : "−"}${Math.abs(d)}%`);
  return h("div", { class: "card no-print" }, h("h2", null, "Raise or lower all budgets"),
    h("p", { class: "muted" }, "Move the slider or press the buttons. The amounts and the chart change right away as a preview — nothing is saved until you press Apply."),
    h("div", { class: "row" }, step(-10), step(-5), slider, out, step(5), step(10)),
    h("div", { class: "row", style: { marginTop: ".6rem" } }, h("label", { class: "sr-only" }, "Custom percent"), custom,
      h("button", { class: "btn primary", type: "button", onclick: (e) => busy(e.currentTarget, async () => {
        if (!previewPct) return toast("Choose a percentage first.", "error");
        const ok = await confirmDialog(`Change every budget for ${monthName(ym[0], ym[1])} by ${previewPct > 0 ? "+" : ""}${previewPct}%?`, { ok: "Apply" });
        if (!ok) return;
        try {
          const r = await api.post("/budgets/adjust", { year: ym[0], month: ym[1], percent: String(previewPct), all_scopes: true });
          toast(`Updated ${r.changed} budget(s).`, "success");
          setPreview(0); custom.value = "";
          await load();
        } catch (err) { toast(errorText(err), "error"); }
      }) }, "Apply"),
      h("button", { class: "btn", type: "button", onclick: () => { setPreview(0); custom.value = ""; } }, "Reset preview"),
      h("button", { class: "btn", type: "button", onclick: (e) => busy(e.currentTarget, async () => {
        try {
          const r = await api.post("/budgets/copy-previous", { year: ym[0], month: ym[1] });
          toast(r.copied ? `Copied ${r.copied} budget(s) from last month.` : "Nothing to copy from last month.", r.copied ? "success" : "info");
          await load();
        } catch (err) { toast(errorText(err), "error"); }
      }) }, "Copy last month")));
}

async function main() {
  me = await initShell();
  canManage = me.permissions.includes("budgets.manage");
  const today = (await api.get("/config/public")).today;
  ym = today.split("-").slice(0, 2).map(Number);
  const p = params();
  if (p.month && /^\d{4}-\d{2}$/.test(p.month)) ym = p.month.split("-").map(Number);
  const go = (k) => { ym = addMonths(ym[0], ym[1], k); previewPct = 0; load(); };
  clear($("main"),
    h("div", { class: "page-head" }, h("h1", null, "Budgets")),
    h("div", { class: "row", style: { justifyContent: "center", marginBottom: "1rem" } },
      h("button", { class: "btn", type: "button", onclick: () => go(-1) }, "‹ Previous"),
      h("h2", { id: "month", style: { margin: 0, minWidth: "11rem", textAlign: "center" }, "aria-live": "polite" }),
      h("button", { class: "btn", type: "button", onclick: () => go(1) }, "Next ›")),
    canManage ? null : h("div", { class: "alert info" }, "Only an administrator can change budgets. You can see how much is left."),
    h("div", { id: "overall", class: "card" }),
    canManage ? adjustPanel() : null,
    h("h2", null, "By category"),
    h("div", { id: "cats", class: "grid cols-2" }),
    h("div", { id: "bvaWrap", class: "card" }, h("h2", null, "Budget vs spent"), h("div", { class: "chart-box tall" }, h("canvas", { id: "bva", role: "img", "aria-label": "Budget versus spent by category" }))),
    h("div", { class: "card" }, h("h2", null, "Last 12 months"), h("div", { class: "chart-box" }, h("canvas", { id: "hist", role: "img", "aria-label": "Budget and spending history" }))));
  await load();
  onBroadcast((m) => { if (m.type === "expenses-changed" || m.type === "budgets-changed") load(); });
}

run(main);
