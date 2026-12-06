// ML model management: training switch (Super Admin), start training, watch progress,
// compare each model with the baseline and the production model, publish / reject / roll back.
import { api } from "../api.js";
import { bars, line } from "../charts.js";
import { initShell, run } from "../shell.js";
import { $, bar, busy, clear, confirmDialog, dialog, errorText, fmtDate, fmtDateTime, h, money, number, pct, pill, toast } from "../ui.js";

let me;
let settings;
let poll = null;

// Each loss value is shown with its 95% bootstrap confidence interval underneath.
const fmtVal = (label, x) => (x === undefined || x === null ? "—" : label.includes("%") || label === "R²" ? number(x) : money(x));
const metricRow = (label, key, m, b, p) => h("tr", null, h("td", null, label),
  ...[m, b, p].map((obj) => {
    const x = obj ? obj[key] : null;
    const ci = obj && obj.ci95 && obj.ci95.available ? obj.ci95[key] : null;
    return h("td", { class: "num" }, fmtVal(label, x), ci ? h("div", { class: "muted", style: { fontSize: ".8rem" } }, `95% CI ${fmtVal(label, ci[0])} – ${fmtVal(label, ci[1])}`) : null);
  }));

function metricsTable(title, m = {}, b = {}, p = null) {
  return h("div", null, h("h3", null, title), h("div", { class: "table-wrap" }, h("table", null,
    h("thead", null, h("tr", null, h("th", null, "Measure"), h("th", { class: "num" }, "This model"), h("th", { class: "num" }, "Baseline"), h("th", { class: "num" }, "Production"))),
    h("tbody", null,
      metricRow("Average error (MAE)", "mae", m, b, p), metricRow("Typical big error (RMSE)", "rmse", m, b, p),
      metricRow("WAPE %", "wape", m, b, p), metricRow("R²", "r2", m, b, p), metricRow("MAPE %", "mape", m, b, p)))),
    m.ci95 && m.ci95.available ? h("p", { class: "muted" }, `Loss = MAE (lower is better). Intervals: ${m.ci95.method}, ${Math.round(m.ci95.level * 100)}% level.`) : null,
    m.mape_note ? h("p", { class: "muted" }, m.mape_note) : null);
}

async function modelDetail(id) {
  let m;
  try { m = await api.get(`/ml/models/${id}`); } catch (e) { return toast(errorText(e), "error"); }
  const x = m.metrics || {};
  const ev = m.evaluations || {};
  const folds = (ev.folds && ev.folds.details) || [];
  const imp = ((ev.feature_importance && ev.feature_importance.details) || []).slice(0, 15);
  const foldCanvas = h("canvas", { id: "foldChart", role: "img", "aria-label": "Validation months" });
  const impCanvas = h("canvas", { id: "impChart", role: "img", "aria-label": "Feature importance" });
  const lossCanvas = h("canvas", { id: "lossChart", role: "img", "aria-label": "Training and validation loss" });
  const lc = x.loss_curve;
  const unc = x.uncertainty || {};
  const note = h("textarea", { maxlength: "1000", placeholder: "Note (optional)", "aria-label": "Review note" });
  const risky = ["NOT_RECOMMENDED", "INSUFFICIENT_DATA"].includes(m.recommendation);
  const ack = h("input", { type: "checkbox" });
  const canPublish = settings.can_publish && m.status === "AWAITING_APPROVAL";

  const body = h("div", { class: "stack" },
    h("div", { class: "row" }, pill(m.status), m.recommendation ? pill(m.recommendation) : null, h("span", { class: "muted" }, `v${m.version} · ${m.algorithm}`)),
    h("dl", { class: "kv" },
      h("dt", null, "Trained"), h("dd", null, `${fmtDateTime(m.trained_at)} by ${m.trained_by || "scheduler"}`),
      h("dt", null, "Data used"), h("dd", null, x.training_period || `${fmtDate(m.dataset_start)} – ${fmtDate(m.dataset_end)}`),
      h("dt", null, "Rows"), h("dd", null, `${number(x.train_rows)} training · ${number(x.validation_rows)} validation`),
      h("dt", null, "Checked on"), h("dd", null, (x.validation_months || []).join(", ") || "—"),
      h("dt", null, "Better than baseline"), h("dd", null, `categories ${pct(x.improvement_category_pct)} · household total ${pct(x.improvement_total_pct)}`),
      h("dt", null, "Checksum"), h("dd", { style: { overflowWrap: "anywhere" } }, m.checksum || "—")),
    m.recommendation_reasons && m.recommendation_reasons.length ? h("div", { class: `alert ${risky ? "warning" : "info"}` },
      h("strong", null, "Why this recommendation"), h("ul", null, m.recommendation_reasons.map((r) => h("li", null, r)))) : null,
    x.category ? metricsTable("Per category per month", x.category, x.category_baseline, x.production && x.production.category) : null,
    x.total ? metricsTable("Household total per month", x.total, x.total_baseline, x.production && x.production.total) : null,
    h("p", { class: "muted" }, `Baseline: ${x.baseline || "3-month moving average"}. Lower error is better.`),
    lc ? h("div", null, h("h3", null, `Loss curve (${lc.metric}, validated on ${lc.validated_on})`),
      h("p", { class: "muted" }, `Best validation loss ${lc.best_validation_loss} at round ${lc.best_round} of ${lc.n_rounds}; final ${lc.final_validation_loss}. `,
        lc.final_validation_loss > lc.best_validation_loss * 1.1 ? "Validation loss rises at the end — some over-fitting." : "No sign of strong over-fitting."),
      h("div", { class: "chart-box" }, lossCanvas)) : null,
    unc.level ? h("p", { class: "muted" }, `Forecast ranges are ${Math.round(unc.level * 100)}% prediction intervals (${unc.method}).` +
      (unc.total_rel_error_q95 !== undefined ? ` Household total ±${pct(unc.total_rel_error_q95 * 100)}.` : "") +
      (unc.category_rel_error_q95 !== undefined ? ` Per category ±${pct(unc.category_rel_error_q95 * 100)}.` : "")) : null,
    folds.length ? h("div", null, h("h3", null, "Each validation month"), h("div", { class: "chart-box" }, foldCanvas)) : null,
    imp.length ? h("div", null, h("h3", null, "What the model relies on most"), h("div", { class: "chart-box tall" }, impCanvas)) : null,
    canPublish ? h("div", null, h("h3", null, "Decision"), note,
      risky ? h("label", { class: "check" }, ack, "I understand the warnings and still want to publish") : null) : null);
  const actions = [{ label: "Close" }];
  if (canPublish) {
    actions.unshift({ label: "Reject", handler: async () => {
      try { await api.post(`/ml/models/${id}/reject`, { note: note.value || null }); toast("Model rejected.", "success"); load(); } catch (e) { toast(errorText(e), "error"); return false; }
    } });
    actions.push({ label: "Publish", kind: "primary", handler: async () => {
      if (risky && !ack.checked) { toast("Tick the box to confirm you read the warnings.", "error"); return false; }
      try { await api.post(`/ml/models/${id}/publish`, { note: note.value || null, acknowledge_warnings: ack.checked }); toast("Published — forecasts now use this model.", "success"); load(); }
      catch (e) { toast(errorText(e), "error"); return false; }
    } });
  }
  dialog({ title: `Model v${m.version}`, body, actions });
  if (folds.length) {
    line(foldCanvas, folds.map((f) => f.month), [
      { label: "Actual", color: "#495057", data: folds.map((f) => f.actual_total) },
      { label: "Model", color: "#1f6feb", data: folds.map((f) => f.model_total) },
      { label: "Baseline", color: "#f59f00", data: folds.map((f) => f.baseline_total), borderDash: [6, 4] }]);
  }
  if (lc) {
    line(lossCanvas, lc.rounds, [
      { label: "Training loss", color: "#9aa6bb", data: lc.train },
      { label: "Validation loss", color: "#c4282d", data: lc.validation }],
    { scales: { y: { beginAtZero: false, ticks: { callback: (v) => v } } }, plugins: { tooltip: { callbacks: { label: (c) => `${c.dataset.label}: ${c.parsed.y}` } } } });
  }
  if (imp.length) {
    bars(impCanvas, imp.map((i) => i.feature), [{ label: "Importance", data: imp.map((i) => i.importance) }],
      { indexAxis: "y", scales: { x: { ticks: { callback: (v) => v } } } });
  }
}

async function load() {
  settings = await api.get("/ml/settings");
  const [jobs, models, pubs, ready] = await Promise.all([api.get("/ml/training"), api.get("/ml/models"),
    api.get("/ml/publications"), api.get("/ml/readiness")]);
  const running = jobs.some((j) => ["QUEUED", "RUNNING"].includes(j.status));

  const sw = (key, label, disabled) => {
    const c = h("input", { type: "checkbox", checked: !!settings[key], disabled });
    c.addEventListener("change", async () => {
      try { settings = { ...settings, ...(await api.put("/ml/settings", { [key]: c.checked })) }; toast("Saved.", "success"); load(); } catch (e) { c.checked = !c.checked; toast(errorText(e), "error"); }
    });
    return h("label", { class: "check" }, c, label);
  };
  const interval = h("input", { type: "number", min: "7", max: "365", value: settings.schedule_interval_days, style: { maxWidth: "6rem" }, disabled: !settings.can_change_settings, "aria-label": "Days between scheduled trainings" });
  interval.addEventListener("change", async () => {
    try { await api.put("/ml/settings", { schedule_interval_days: +interval.value }); toast("Saved.", "success"); } catch (e) { toast(errorText(e), "error"); }
  });

  clear($("#settings"), h("h2", null, "Training"),
    settings.can_change_settings ? null : h("p", { class: "muted" }, "Only the Super Admin can change these switches."),
    sw("training_enabled", "Allow model training", !settings.can_change_settings),
    sw("scheduled_training_enabled", "Train automatically on a schedule", !settings.can_change_settings),
    h("div", { class: "row" }, h("span", null, "Every"), interval, h("span", null, "days"),
      settings.last_scheduled_run_at ? h("span", { class: "muted" }, `· last ${fmtDateTime(settings.last_scheduled_run_at)}`) : null),
    h("div", { class: "row", style: { marginTop: "1rem" } },
      h("button", { class: "btn primary", type: "button", disabled: !settings.training_enabled || !settings.can_train || running || !ready.ready, onclick: (e) => busy(e.currentTarget, async () => {
        try { await api.post("/ml/training"); toast("Training started. This page updates by itself.", "success"); load(); } catch (err) { toast(errorText(err), "error"); }
      }) }, running ? "Training in progress…" : "🧠 Train a new model"),
      !settings.training_enabled ? h("span", { class: "muted" }, "Training is switched off.") : !settings.can_train ? h("span", { class: "muted" }, "You need the ml.train permission.") : null),
    // Training (manual or scheduled) only starts once there is enough real history.
    h("div", { class: `alert ${ready.ready ? "success" : "info"}`, style: { marginTop: ".8rem" } },
      ready.ready
        ? `Enough data to train: ${ready.complete_months} complete months and ${ready.expenses} expenses.`
        : h("div", null,
          h("strong", null, "Not enough data to train yet. "),
          `Training starts only with at least ${ready.needed_months} complete months and ${ready.needed_expenses} expenses `
            + "(the current month is not counted). Until then forecasts use a simple average, which is fine.",
          h("div", { style: { marginTop: ".5rem" } }, `Complete months: ${ready.complete_months} of ${ready.needed_months}`),
          bar(Math.min(100, ready.complete_months / ready.needed_months * 100)),
          h("div", { style: { marginTop: ".4rem" } }, `Expenses: ${ready.expenses} of ${ready.needed_expenses}`),
          bar(Math.min(100, ready.expenses / ready.needed_expenses * 100)),
          settings.scheduled_training_enabled ? h("div", { class: "muted", style: { marginTop: ".4rem" } },
            "Scheduled training waits too: it checks again each day and starts once the data is there.") : null)),
    h("p", { class: "muted", style: { marginTop: ".6rem" } }, "New models are never used automatically: they are tested against a simple baseline on months they never saw, then an administrator decides."));

  clear($("#jobs"), jobs.length ? h("table", { class: "cards-sm" },
    h("thead", null, h("tr", null, ["Started", "By", "Status", "Progress", "Stage"].map((t) => h("th", null, t)))),
    h("tbody", null, jobs.slice(0, 10).map((j) => h("tr", null, h("td", { "data-label": "Started" }, fmtDateTime(j.created_at)), h("td", { "data-label": "By" }, j.requested_by),
      h("td", { "data-label": "Status" }, pill(j.status)), h("td", { "data-label": "Progress" }, `${j.progress || 0}%`),
      h("td", { "data-label": "Stage" }, j.error || j.stage || "—")))))
    : h("p", { class: "muted" }, "No training yet."));

  const published = models.find((m) => m.status === "PUBLISHED");
  clear($("#models"), models.length ? h("table", { class: "cards-sm" },
    h("thead", null, h("tr", null, ["Version", "Status", "Recommendation", "Error (WAPE) model / baseline", "Trained", ""].map((t) => h("th", null, t)))),
    h("tbody", null, models.map((m) => h("tr", null, h("td", { "data-label": "Version" }, `v${m.version}`), h("td", { "data-label": "Status" }, pill(m.status)),
      h("td", { "data-label": "Recommendation" }, m.recommendation ? pill(m.recommendation) : "—"),
      h("td", { "data-label": "WAPE" }, m.metrics && m.metrics.category ? `${pct(m.metrics.category.wape)} / ${pct(m.metrics.category_baseline && m.metrics.category_baseline.wape)}` : "—"),
      h("td", { "data-label": "Trained" }, fmtDateTime(m.trained_at)),
      h("td", { "data-label": "" }, h("button", { class: "btn small", type: "button", onclick: () => modelDetail(m.id) }, m.status === "AWAITING_APPROVAL" ? "Review" : "Details"))))))
    : h("p", { class: "muted" }, "No models yet."));

  clear($("#pubs"), h("div", { class: "row" },
    h("span", null, published ? ["In use: ", h("strong", null, `v${published.version}`), ` since ${fmtDateTime(published.published_at)}`] : "In use: baseline (no published model)"),
    h("span", { class: "spacer" }),
    settings.can_publish && pubs.length ? h("button", { class: "btn", type: "button", onclick: async () => {
      if (!(await confirmDialog("Go back to the previously published model?", { ok: "Roll back" }))) return;
      try { const m = await api.post("/ml/models/rollback", { note: "Rolled back from the ML page" }); toast(`Now using v${m.version}.`, "success"); load(); } catch (e) { toast(errorText(e), "error"); }
    } }, "↩ Roll back") : null),
  pubs.length ? h("ul", null, pubs.slice(0, 10).map((p) => h("li", null, `${fmtDateTime(p.created_at)} — ${p.action.toLowerCase()} model #${p.model_id}${p.note ? ` (“${p.note}”)` : ""}`))) : null);

  clearInterval(poll);
  if (running) poll = setInterval(load, 4000);
}

async function main() {
  me = await initShell({ admin: true });
  clear($("main"),
    h("div", { class: "page-head" }, h("h1", null, "ML models"), h("a", { class: "btn", href: "/predictions.html" }, "See the forecast")),
    h("div", { class: "card", id: "settings" }),
    h("div", { class: "card" }, h("h2", null, "Model in use"), h("div", { id: "pubs" })),
    h("div", { class: "card" }, h("h2", null, "Models"), h("div", { id: "models", class: "table-wrap" })),
    h("div", { class: "card" }, h("h2", null, "Training history"), h("div", { id: "jobs", class: "table-wrap" })));
  await load();
  void me;
}

run(main);
