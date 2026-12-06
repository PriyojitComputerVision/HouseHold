// Shared bits for the signed-out pages (login, register, forgot, pending).
import { config } from "../api.js";
import { h } from "../ui.js";

export function brand() {
  return h("div", { class: "brand-big" }, "🏠 Household ", h("span", null, "Expenses"));
}

export function zoomRow() {
  return h("div", { class: "row end", style: { marginBottom: ".6rem" } },
    h("div", { class: "zoom", role: "group", "aria-label": "Text size" },
      h("button", { type: "button", "aria-label": "Smaller text", onclick: () => window.HCZoom.dec() }, "A−"),
      h("output", { "data-zoom-out": "" }, `${Math.round(window.HCZoom.get() * 100)}%`),
      h("button", { type: "button", "aria-label": "Bigger text", onclick: () => window.HCZoom.inc() }, "A+")));
}

/** Only allow same-site relative redirects (prevents open redirects). */
export function safeNext(next, fallback = "/dashboard.html") {
  if (!next || typeof next !== "string") return fallback;
  if (!next.startsWith("/") || next.startsWith("//") || next.startsWith("/\\")) return fallback;
  if (/^\/(login|register|forgot)\.html/.test(next)) return fallback;
  return next;
}

export async function passwordHint() {
  try {
    const c = await config();
    return `At least ${c.password_min_length} characters, with upper- and lower-case letters, a number and a symbol.`;
  } catch {
    return "Use a long password with upper- and lower-case letters, a number and a symbol.";
  }
}

export function passwordInput(name, autocomplete) {
  const input = h("input", { type: "password", name, autocomplete, required: true, maxlength: "128" });
  const toggle = h("button", { type: "button", class: "btn small ghost", "aria-label": "Show password", onclick: () => {
    const show = input.type === "password";
    input.type = show ? "text" : "password";
    toggle.textContent = show ? "Hide" : "Show";
    toggle.setAttribute("aria-label", show ? "Hide password" : "Show password");
  } }, "Show");
  const wrap = h("div", { class: "row", style: { flexWrap: "nowrap" } }, input, toggle);
  wrap.input = input;
  return wrap;
}
