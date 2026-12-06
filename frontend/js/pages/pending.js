// Shown while an account waits for approval. Re-checks every 30 s and moves on automatically.
import { api } from "../api.js";
import { $, clear, h } from "../ui.js";
import { brand, zoomRow } from "./public.js";

const main = $("main");

async function check() {
  try {
    const me = await api.get("/auth/me");
    if (me.status === "ACTIVE") location.replace(me.must_change_password ? "/profile.html?force=1" : "/dashboard.html");
    return me;
  } catch {
    location.replace("/login.html");
    return null;
  }
}

async function init() {
  const me = await check();
  if (!me) return;
  clear(main, zoomRow(), brand(), h("div", { class: "card", style: { textAlign: "center" } },
    h("div", { style: { fontSize: "3rem" } }, "⏳"),
    h("h1", null, `Hello ${me.full_name}`),
    h("p", null, "Your account is waiting for an administrator to approve it."),
    h("p", { class: "muted" }, "This page checks again by itself every 30 seconds. You can also ask your administrator to approve you now."),
    h("div", { class: "row", style: { justifyContent: "center" } },
      h("button", { class: "btn primary", type: "button", onclick: check }, "Check again"),
      h("button", { class: "btn", type: "button", onclick: async () => {
        try { await api.post("/auth/logout"); } finally { location.replace("/login.html"); }
      } }, "Sign out"))));
  setInterval(check, 30000);
}

init();
