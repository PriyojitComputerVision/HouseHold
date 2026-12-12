// DOM + formatting helpers. All user/server text goes through textContent — never innerHTML.

/** h("div", {class: "x", onclick: fn}, "text", child) */
export function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (v === undefined || v === null || v === false) continue;
      if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
      else if (k === "class") el.className = v;
      else if (k === "dataset") Object.assign(el.dataset, v);
      else if (k === "style" && typeof v === "object") Object.assign(el.style, v);
      else if (k === "style") el.style.cssText = String(v); // CSSOM, allowed by the strict CSP (no inline style attribute)
      else if (k === "value") el.value = v;
      else if (k === "checked" || k === "disabled" || k === "selected" || k === "hidden") el[k] = !!v;
      else el.setAttribute(k, v === true ? "" : String(v));
    }
  }
  append(el, children);
  return el;
}

function append(el, children) {
  for (const c of children.flat(Infinity)) {
    if (c === null || c === undefined || c === false) continue;
    el.appendChild(c instanceof Node ? c : document.createTextNode(String(c)));
  }
}

export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

export function clear(el, ...children) {
  el.replaceChildren();
  append(el, children);
  return el;
}

// ---------------------------------------------------------------- formatting
const inr = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", minimumFractionDigits: 2, maximumFractionDigits: 2 });
const inr0 = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", maximumFractionDigits: 0 });
const num = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 2 });

export function toNum(v) {
  if (v === null || v === undefined || v === "") return null;
  const n = typeof v === "number" ? v : parseFloat(v);
  return Number.isFinite(n) ? n : null;
}
export function money(v, { whole = false, dash = "—" } = {}) {
  const n = toNum(v);
  if (n === null) return dash;
  return (whole ? inr0 : inr).format(n);
}
export function number(v) {
  const n = toNum(v);
  return n === null ? "—" : num.format(n);
}
export function pct(v, digits = 1) {
  const n = toNum(v);
  return n === null ? "—" : `${n.toFixed(digits)}%`;
}
export function signedPct(v) {
  const n = toNum(v);
  if (n === null) return "—";
  return `${n > 0 ? "▲ +" : n < 0 ? "▼ " : ""}${n.toFixed(1)}%`;
}
/** Paise-exact addition for money strings ("12.30" + "0.70"). */
export function sumMoney(values) {
  let paise = 0;
  for (const v of values) {
    const n = toNum(v);
    if (n !== null) paise += Math.round(n * 100);
  }
  return paise / 100;
}

const dFmt = new Intl.DateTimeFormat("en-IN", { day: "2-digit", month: "short", year: "numeric", timeZone: "Asia/Kolkata" });
const dtFmt = new Intl.DateTimeFormat("en-IN", { day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", timeZone: "Asia/Kolkata" });
export function fmtDate(iso) {
  if (!iso) return "—";
  const d = iso.length === 10 ? new Date(iso + "T00:00:00+05:30") : new Date(iso);
  return isNaN(d) ? iso : dFmt.format(d);
}
export function fmtDateTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  return isNaN(d) ? iso : dtFmt.format(d) + " IST";
}
export function ago(iso) {
  if (!iso) return "";
  const s = Math.round((Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return fmtDateTime(iso);
}
export const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
export function monthName(y, m) { return `${MONTHS[m - 1]} ${y}`; }
/** Monday of the ISO week containing a YYYY-MM-DD date (same rule as the server's weekly groups). */
export function weekStart(iso) {
  const [y, m, d] = iso.split("-").map(Number);
  const t = new Date(Date.UTC(y, m - 1, d));
  t.setUTCDate(t.getUTCDate() - ((t.getUTCDay() + 6) % 7));
  return t.toISOString().slice(0, 10);
}
/** The key an expense row falls under for a given group_by, matching the server's group "key". */
export function groupKeyOf(row, by) {
  if (by === "contributor") return String(row.paid_by_id ?? "");
  if (by === "week") return weekStart(row.expense_date);
  if (by === "month") return `${row.expense_date.slice(0, 7)}-01`;
  if (by === "year") return `${row.expense_date.slice(0, 4)}-01-01`;
  return row.expense_date;
}
export const GROUP_BY = [["contributor", "Person (paid by)"], ["date", "Date"], ["week", "Week"], ["month", "Month"], ["year", "Year"]];
/** YYYY-MM-DD plus k days. */
export function addDaysIso(iso, k) {
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d + k)).toISOString().slice(0, 10);
}
/** Human label for an expense group from GET /expenses?group_by=… (short: for chart axes). */
export function groupLabel(by, key, name, short = false) {
  const day = (iso) => (short ? fmtDate(iso).slice(0, 6) : fmtDate(iso));
  if (by === "contributor") return short ? (name || "Unassigned") : `👤 ${name || "Unassigned"}`;
  if (by === "year") return short ? key.slice(0, 4) : `📆 ${key.slice(0, 4)}`;
  if (by === "month") {
    const [y, m] = [+key.slice(0, 4), +key.slice(5, 7)];
    return short ? `${MONTHS[m - 1].slice(0, 3)} ${y}` : `📅 ${monthName(y, m)}`;
  }
  if (by === "week") return short ? `${day(key)}–${day(addDaysIso(key, 6))}` : `🗓 Week ${day(key)} – ${day(addDaysIso(key, 6))}`;
  return day(key);
}
export function addMonths(y, m, k) {
  const t = y * 12 + (m - 1) + k;
  return [Math.floor(t / 12), (t % 12) + 1];
}
export const PAYMENT_METHODS = [
  ["CASH", "Cash", "💵"], ["UPI", "UPI", "📱"], ["DEBIT_CARD", "Debit card", "💳"], ["CREDIT_CARD", "Credit card", "💳"],
  ["NET_BANKING", "Net banking", "🏦"], ["BANK_TRANSFER", "Bank transfer", "🔁"], ["WALLET", "Wallet", "👛"], ["CHEQUE", "Cheque", "🧾"], ["OTHER", "Other", "•"],
];
export function methodLabel(code) {
  const m = PAYMENT_METHODS.find((p) => p[0] === code);
  return m ? m[1] : (code || "—");
}

// ---------------------------------------------------------------- feedback
export function toast(message, kind = "info", ms = 4000) {
  let box = document.getElementById("toasts");
  if (!box) {
    box = h("div", { id: "toasts", role: "status", "aria-live": "polite" });
    document.body.appendChild(box);
  }
  const t = h("div", { class: `toast ${kind}` }, message);
  box.appendChild(t);
  setTimeout(() => t.remove(), ms);
}

export function errorText(err) {
  if (!err) return "Something went wrong.";
  if (err.details && Array.isArray(err.details) && err.details.length > 1 && err.code === "VALIDATION_ERROR") {
    return err.details.map((d) => (d.field ? `${d.field}: ${d.message}` : d.message)).join(" · ");
  }
  return err.message || String(err);
}
export function showError(err, where) {
  const msg = errorText(err);
  if (where) {
    clear(where, h("div", { class: "alert error", role: "alert" }, msg));
  } else toast(msg, "error", 6000);
}

/** Disable a button while an async action runs; returns the action's result. */
export async function busy(btn, fn) {
  const old = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.textContent = "Please wait…"; }
  try { return await fn(); } finally { if (btn) { btn.disabled = false; btn.textContent = old; } }
}

// ---------------------------------------------------------------- dialogs
export function dialog({ title, body, actions = [], onClose } = {}) {
  const foot = h("div", { class: "dlg-foot" });
  const dlg = h("dialog", { "aria-label": title || "Dialog" },
    h("div", { class: "dlg-body" }, title ? h("h2", null, title) : null, body), foot);
  const close = (v) => { dlg.close(); dlg.remove(); if (onClose) onClose(v); };
  for (const a of actions) {
    foot.appendChild(h("button", {
      class: `btn ${a.kind || ""}`, type: "button",
      onclick: async (e) => {
        if (!a.handler) return close(a.value);
        const keep = await busy(e.currentTarget, () => a.handler(close));
        if (keep !== false && dlg.open && a.closes !== false) close(a.value);
      },
    }, a.label));
  }
  dlg.addEventListener("cancel", () => { dlg.remove(); if (onClose) onClose(null); });
  document.body.appendChild(dlg);
  dlg.showModal();
  return { dlg, close };
}

export function confirmDialog(message, { title = "Please confirm", ok = "Yes", danger = false } = {}) {
  return new Promise((resolve) => {
    dialog({
      title, body: h("p", null, message), onClose: (v) => resolve(v === true),
      actions: [{ label: "Cancel", value: false }, { label: ok, kind: danger ? "danger" : "primary", value: true }],
    });
  });
}

/** Show a secret (temporary password / reset code) exactly once. */
export function secretDialog(title, label, secret, note) {
  dialog({
    title,
    body: h("div", null, h("p", null, label), h("p", null, h("code", { class: "secret" }, secret)),
      note ? h("p", { class: "muted" }, note) : null,
      h("button", { class: "btn small", type: "button", onclick: async (e) => {
        try { await navigator.clipboard.writeText(secret); e.target.textContent = "Copied ✓"; } catch { /* ignore */ }
      } }, "Copy")),
    actions: [{ label: "Done", kind: "primary" }],
  });
}

// ---------------------------------------------------------------- forms
export function formData(form) {
  const out = {};
  for (const el of form.elements) {
    if (!el.name || el.disabled) continue;
    if (el.type === "checkbox") out[el.name] = el.checked;
    else if (el.type === "radio") { if (el.checked) out[el.name] = el.value; }
    else out[el.name] = el.value.trim();
  }
  return out;
}
export function field(label, input, hint) {
  const id = input.id || `f_${Math.random().toString(36).slice(2, 9)}`;
  input.id = id;
  return h("div", { class: "field" }, h("label", { for: id }, label), input, hint ? h("div", { class: "hint" }, hint) : null);
}
export function select(name, options, value, attrs = {}) {
  return h("select", { name, ...attrs },
    options.map(([v, l]) => h("option", { value: v, selected: String(v) === String(value ?? "") }, l)));
}
export function params() {
  return Object.fromEntries(new URLSearchParams(location.search));
}
export function debounce(fn, ms = 250) {
  let t;
  return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
}
export function pill(text, kind) {
  return h("span", { class: `pill ${kind || text}` }, String(text).replaceAll("_", " ").toLowerCase());
}
export function bar(pctValue, level) {
  const w = Math.max(0, Math.min(100, toNum(pctValue) || 0));
  return h("div", { class: `bar ${level || ""}`, role: "progressbar", "aria-valuenow": String(w), "aria-valuemin": "0", "aria-valuemax": "100" },
    h("span", { style: { width: `${w}%` } }));
}

// WhatsApp number: "Same as mobile number" (default) or "A different number" with its own box.
// Returns { el, payload() } where payload() gives the fields for PATCH /auth/me or /users/{id}.
let whatsappSeq = 0;
export function whatsappChoice(user) {
  const name = `wa-choice-${++whatsappSeq}`;
  const different = !!(user && user.whatsapp_same_as_phone === false);
  const same = h("input", { type: "radio", name, value: "same", checked: !different });
  const other = h("input", { type: "radio", name, value: "other", checked: different });
  const number = h("input", { type: "tel", inputmode: "tel", maxlength: "25", value: (user && user.whatsapp) || "",
    placeholder: "98765 43210", autocomplete: "off", "aria-label": "WhatsApp number" });
  const box = h("div", { class: "field", hidden: !different }, number,
    h("div", { class: "hint" }, "The number WhatsApp is set up on. A 10-digit Indian number gets +91 added."));
  const sync = () => { box.hidden = !other.checked; if (other.checked) number.focus(); };
  same.addEventListener("change", sync);
  other.addEventListener("change", sync);
  const el = h("fieldset", { class: "stack", style: { border: "0", padding: "0", margin: ".4rem 0" } },
    h("legend", null, "WhatsApp number"),
    h("label", { class: "check" }, same, "Same as mobile number"),
    h("label", { class: "check" }, other, "A different number"),
    box);
  return {
    el,
    payload: () => (other.checked ? { whatsapp_same_as_phone: false, whatsapp: number.value.trim() }
      : { whatsapp_same_as_phone: true }),
  };
}
