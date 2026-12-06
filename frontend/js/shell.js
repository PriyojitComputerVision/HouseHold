// App shell shared by every signed-in page: header (menu, zoom, theme, bell, sign out),
// side navigation filtered by role/permissions, phone bottom bar, notification polling.
import { api, broadcast, onBroadcast } from "./api.js";
import { $, ago, clear, h, toast } from "./ui.js";

const NAV = [
  { section: "Money" },
  { href: "/dashboard.html", ico: "🏠", label: "Home" },
  { href: "/notices.html", ico: "📢", label: "Notices" },
  { href: "/add-expense.html", ico: "➕", label: "Add expense" },
  { href: "/expenses.html", ico: "📒", label: "Expenses" },
  { href: "/budgets.html", ico: "🎯", label: "Budgets" },
  { href: "/recurring.html", ico: "🔁", label: "Recurring" },
  { href: "/investments.html", ico: "💰", label: "Investments" },
  { section: "Insights" },
  { href: "/analytics.html", ico: "📊", label: "Analytics" },
  { href: "/predictions.html", ico: "🔮", label: "Forecast & tips" },
  { href: "/reports.html", ico: "🧾", label: "Reports" },
  { section: "Account" },
  { href: "/profile.html", ico: "👤", label: "My profile" },
  { href: "/admin.html", ico: "🛡️", label: "Administration", admin: true },
  { href: "/ml-management.html", ico: "🧠", label: "ML models", admin: true },
];
const BOTTOM = [
  { href: "/dashboard.html", ico: "🏠", label: "Home" },
  { href: "/expenses.html", ico: "📒", label: "Expenses" },
  { href: "/add-expense.html", ico: "＋", label: "Add", cls: "add" },
  { href: "/budgets.html", ico: "🎯", label: "Budgets" },
  { href: "/analytics.html", ico: "📊", label: "Charts" },
];

let me = null;
export const currentUser = () => me;

function isCurrent(href) {
  const p = location.pathname === "/" ? "/dashboard.html" : location.pathname;
  return p === href;
}

function zoomControl() {
  return h("div", { class: "zoom", role: "group", "aria-label": "Text size" },
    h("button", { type: "button", title: "Smaller text (Ctrl -)", "aria-label": "Smaller text", onclick: () => window.HCZoom.dec() }, "A−"),
    h("output", { "data-zoom-out": "", "aria-live": "polite" }, `${Math.round(window.HCZoom.get() * 100)}%`),
    h("button", { type: "button", title: "Bigger text (Ctrl +)", "aria-label": "Bigger text", onclick: () => window.HCZoom.inc() }, "A+"));
}

function themeButton() {
  const order = ["light", "dark", "contrast"];
  const names = { light: "☀️", dark: "🌙", contrast: "◐" };
  const btn = h("button", { class: "btn ghost icon-btn", type: "button", title: "Change colours (light / dark / high contrast)", "aria-label": "Change colours" });
  const paint = () => { btn.textContent = names[document.documentElement.dataset.theme] || "☀️"; };
  btn.addEventListener("click", () => {
    const cur = document.documentElement.dataset.theme || "light";
    window.HCZoom.theme(order[(order.indexOf(cur) + 1) % order.length]);
    paint();
  });
  paint();
  return btn;
}

// ---------------------------------------------------------------- notifications
let bellBadge, dropdown;
async function refreshCount() {
  try {
    const { unread } = await api.get("/notifications/count");
    bellBadge.textContent = unread > 99 ? "99+" : String(unread);
    bellBadge.hidden = !unread;
  } catch { /* offline or signed out: ignore */ }
}
async function openNotifications(anchor) {
  if (dropdown) { dropdown.remove(); dropdown = null; return; }
  dropdown = h("div", { class: "dropdown", role: "dialog", "aria-label": "Notifications" }, h("div", { class: "item" }, "Loading…"));
  anchor.parentElement.appendChild(dropdown);
  try {
    const data = await api.get("/notifications");
    const list = data.items.length ? data.items.map((n) => h("div", { class: `item ${n.read_at ? "" : "unread"}` },
      n.link ? h("a", { href: n.link, class: "t" }, n.title) : h("div", { class: "t" }, n.title),
      n.message ? h("div", { class: "m" }, n.message) : null,
      h("div", { class: "d" }, ago(n.created_at)))) : [h("div", { class: "empty" }, "No notifications yet.")];
    clear(dropdown,
      h("div", { class: "item row" }, h("strong", null, "Notifications"), h("span", { class: "spacer" }),
        h("button", { class: "btn small", type: "button", onclick: async () => {
          await api.post("/notifications/read", {});
          bellBadge.hidden = true;
          broadcast("notifications");
          dropdown.querySelectorAll(".unread").forEach((e) => e.classList.remove("unread"));
        } }, "Mark all read")),
      list);
  } catch (e) {
    clear(dropdown, h("div", { class: "item" }, e.message));
  }
}
document.addEventListener("click", (e) => {
  if (dropdown && !dropdown.contains(e.target) && !e.target.closest("[data-bell]")) { dropdown.remove(); dropdown = null; }
});

// ---------------------------------------------------------------- build
function buildChrome(user) {
  const main = $("main");
  main.classList.add("content");
  main.id = main.id || "main";

  const bell = h("button", { class: "btn ghost icon-btn", type: "button", "aria-label": "Notifications", "data-bell": "", onclick: (e) => openNotifications(e.currentTarget) },
    "🔔", (bellBadge = h("span", { class: "badge", hidden: true }, "0")));
  const top = h("header", { class: "topbar no-print" },
    h("button", { class: "btn ghost icon-btn menu-toggle", type: "button", "aria-label": "Open menu", onclick: () => document.body.classList.toggle("menu-open") }, "☰"),
    h("a", { href: "/dashboard.html", class: "brand" }, "Household ", h("span", null, "Expenses")),
    zoomControl(), themeButton(), h("div", { style: { position: "relative" } }, bell),
    h("button", { class: "btn small", type: "button", onclick: signOut, title: "Sign out of this device" }, "Sign out"));

  const nav = h("nav", { class: "sidenav no-print", "aria-label": "Main menu" },
    h("div", { class: "nav-section" }, `${user.full_name} · ${user.effective_role.replace("_", " ").toLowerCase()}`),
    NAV.filter((n) => !n.admin || user.is_admin).map((n) => n.section
      ? h("div", { class: "nav-section" }, n.section)
      : h("a", { href: n.href, "aria-current": isCurrent(n.href) ? "page" : null }, h("span", { class: "ico", "aria-hidden": "true" }, n.ico), n.label)));
  nav.addEventListener("click", (e) => { if (e.target.closest("a")) document.body.classList.remove("menu-open"); });

  const bottom = h("nav", { class: "bottomnav no-print", "aria-label": "Quick menu" },
    BOTTOM.map((n) => h("a", { href: n.href, class: n.cls || "", "aria-current": isCurrent(n.href) ? "page" : null },
      h("span", { class: "ico", "aria-hidden": "true" }, n.ico), h("span", null, n.label))));

  const layout = h("div", { class: "layout" }, nav);
  main.replaceWith(layout);
  layout.appendChild(main);
  document.body.prepend(h("a", { href: "#main", class: "skip-link" }, "Skip to content"), top);
  document.body.appendChild(bottom);
  document.body.addEventListener("click", (e) => {
    if (document.body.classList.contains("menu-open") && !e.target.closest(".sidenav, .menu-toggle")) document.body.classList.remove("menu-open");
  });
}

export async function signOut() {
  try { await api.post("/auth/logout"); } catch { /* already signed out */ }
  broadcast("signed-out");
  location.href = "/login.html";
}

function toLogin() {
  const next = encodeURIComponent(location.pathname + location.search);
  location.href = `/login.html?next=${next}`;
}

/**
 * Start a signed-in page. Options: admin (require Admin/Super Admin), superAdmin,
 * allowPasswordChange (profile page). Returns the /auth/me payload.
 */
export async function initShell({ admin = false, superAdmin = false, allowPasswordChange = false } = {}) {
  window.addEventListener("hc:signed-out", toLogin);
  try {
    me = await api.get("/auth/me");
  } catch {
    toLogin();
    throw new Error("signed out");
  }
  if (me.status === "PENDING") { location.href = "/pending.html"; throw new Error("pending"); }
  if (me.must_change_password && !allowPasswordChange) { location.href = "/profile.html?force=1"; throw new Error("password"); }
  if ((admin && !me.is_admin) || (superAdmin && !me.is_super_admin)) {
    location.href = "/dashboard.html";
    throw new Error("forbidden");
  }
  buildChrome(me);
  refreshCount();
  setInterval(() => { if (document.visibilityState === "visible") refreshCount(); }, 30000);
  document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") refreshCount(); });
  onBroadcast((m) => {
    if (m.type === "signed-out") location.href = "/login.html";
    if (m.type === "notifications" || m.type === "expenses-changed") refreshCount();
  });
  return me;
}

/** Wrap a page's async main() with consistent error handling. */
export function run(main) {
  main().catch((e) => {
    if (["signed out", "pending", "password", "forbidden"].includes(e.message)) return;
    console.error(e);
    toast(e.message || "Something went wrong.", "error", 7000);
  });
}
