// Sign in: User ID/email + password, optional Google and Neon Auth. "Keep me signed in"
// keeps this browser signed in (HttpOnly cookie) for the configured number of days.
import { api, broadcast, config } from "../api.js";
import { $, busy, clear, errorText, h, params } from "../ui.js";
import { brand, passwordInput, safeNext, zoomRow } from "./public.js";

const main = $("main");
const msg = h("div", { "aria-live": "assertive" });
const next = safeNext(params().next);

function done(res) {
  broadcast("signed-in");
  const target = res.next && res.next !== "/dashboard.html" ? res.next : next;
  location.replace(target);
}

async function init() {
  // Already signed in on this device? Go straight in.
  try {
    await api.get("/auth/me");
    location.replace(next);
    return;
  } catch { /* not signed in */ }

  const cfg = await config().catch(() => ({}));
  const pwd = passwordInput("password", "current-password");
  const remember = h("input", { type: "checkbox", name: "remember_me" });
  const form = h("form", { novalidate: true },
    h("div", { class: "field" }, h("label", { for: "identifier" }, "User ID or email"),
      h("input", { id: "identifier", name: "identifier", type: "text", autocomplete: "username", required: true, autocapitalize: "none", spellcheck: "false" })),
    h("div", { class: "field" }, h("label", { for: "pw" }, "Password"), pwd),
    h("div", { class: "field" }, h("label", { class: "check" }, remember,
      `Keep me signed in on this device${cfg.remember_me_days ? ` (${cfg.remember_me_days} days)` : ""}`),
    h("div", { class: "hint" }, "Only tick this on your own phone or computer.")),
    h("button", { class: "btn primary big block", type: "submit" }, "Sign in"));
  pwd.input.id = "pw";

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    clear(msg);
    const identifier = form.identifier.value.trim();
    const password = pwd.input.value;
    if (!identifier || !password) {
      clear(msg, h("div", { class: "alert error", role: "alert" }, "Please enter your User ID (or email) and password."));
      return;
    }
    await busy(form.querySelector("button[type=submit]"), async () => {
      try {
        done(await api.post("/auth/login", { identifier, password, remember_me: remember.checked }));
      } catch (err) {
        clear(msg, h("div", { class: "alert error", role: "alert" }, errorText(err)));
        pwd.input.value = "";
        pwd.input.focus();
      }
    });
  });

  const extra = h("div", { class: "stack" });
  if (cfg.google_client_id) extra.appendChild(googleBlock(cfg.google_client_id, remember));
  if (cfg.neon_auth_url) extra.appendChild(neonBlock(cfg.neon_auth_url, remember));

  clear(main, zoomRow(), brand(),
    h("div", { class: "card" }, h("h1", null, "Sign in"), msg, form,
      extra.childElementCount ? h("div", null, h("p", { class: "muted", style: { textAlign: "center", margin: "1rem 0 .6rem" } }, "— or —"), extra) : null,
      h("p", { style: { marginTop: "1rem" } }, h("a", { href: "/forgot.html" }, "Forgot password?")),
      h("p", null, "New here? ", h("a", { href: "/register.html" }, "Create an account"))));
  form.identifier.focus();
}

function googleBlock(clientId, remember) {
  const box = h("div", { id: "gsi", style: { display: "flex", justifyContent: "center", minHeight: "2.75rem" } });
  const s = document.createElement("script");
  s.src = "https://accounts.google.com/gsi/client";
  s.async = true;
  s.onload = () => {
    window.google.accounts.id.initialize({
      client_id: clientId,
      ux_mode: "popup",
      callback: async (r) => {
        try {
          done(await api.post("/auth/google", { credential: r.credential, remember_me: remember.checked }));
        } catch (err) {
          clear(msg, h("div", { class: "alert error", role: "alert" }, errorText(err)));
        }
      },
    });
    window.google.accounts.id.renderButton(box, { theme: "outline", size: "large", text: "signin_with", shape: "pill" });
  };
  s.onerror = () => clear(box, h("p", { class: "muted" }, "Google sign-in is unavailable right now."));
  document.head.appendChild(s);
  return box;
}

function neonBlock(neonUrl, remember) {
  // Neon Auth (Better Auth): sign in there, fetch a short-lived JWT, exchange it for our own session.
  const base = neonUrl.replace(/\/+$/, "");
  const email = h("input", { type: "email", name: "neon_email", autocomplete: "email", required: true });
  const pwd = passwordInput("neon_password", "current-password");
  const form = h("form", { class: "stack" },
    h("div", { class: "field" }, h("label", null, "Email"), email),
    h("div", { class: "field" }, h("label", null, "Password"), pwd),
    h("button", { class: "btn block", type: "submit" }, "Sign in with Neon Auth"));
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    await busy(form.querySelector("button"), async () => {
      try {
        const r = await fetch(`${base}/sign-in/email`, {
          method: "POST", credentials: "include", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ email: email.value.trim(), password: pwd.input.value }),
        });
        if (!r.ok) throw new Error("Email or password is incorrect, or the email is not verified yet.");
        const t = await fetch(`${base}/token`, { credentials: "include" });
        const body = t.ok ? await t.json() : {};
        if (!body.token) throw new Error("Neon Auth did not return a sign-in token.");
        done(await api.post("/auth/neon", { credential: body.token, remember_me: remember.checked }));
      } catch (err) {
        clear(msg, h("div", { class: "alert error", role: "alert" }, errorText(err)));
      }
    });
  });
  return h("details", null, h("summary", { class: "btn block" }, "Use a Neon Auth account"), form);
}

init();
