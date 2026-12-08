// My profile: name/phone/WhatsApp number, all emails on the account (choose the main one), change password
// (forced after an admin-created/temporary password), devices signed in, display preferences.
import { api, broadcast } from "../api.js";
import { initShell, run, signOut } from "../shell.js";
import { $, busy, clear, confirmDialog, errorText, fmtDateTime, h, pill, toast, whatsappChoice } from "../ui.js";
import { passwordHint, passwordInput } from "./public.js";

let me;

function profileCard() {
  const name = h("input", { type: "text", value: me.full_name, maxlength: "120", id: "pname" });
  const phone = h("input", { type: "tel", value: me.phone || "", maxlength: "25", id: "pphone", autocomplete: "tel", inputmode: "tel",
    placeholder: "98765 43210" });
  const wa = whatsappChoice(me);
  const dob = h("input", { type: "date", value: me.date_of_birth || "", id: "pdob", autocomplete: "bday",
    max: new Date().toISOString().slice(0, 10), min: "1900-01-01" });
  return h("div", { class: "card" }, h("h2", null, "About me"),
    h("dl", { class: "kv", style: { marginBottom: "1rem" } },
      h("dt", null, "User ID"), h("dd", null, me.user_id), h("dt", null, "Role"), h("dd", null, me.effective_role.replace("_", " ").toLowerCase()),
      h("dt", null, "Household"), h("dd", null, me.household_name || "—"), h("dt", null, "Last sign-in"), h("dd", null, fmtDateTime(me.last_login_at))),
    h("div", { class: "grid cols-2" },
      h("div", { class: "field" }, h("label", { for: "pname" }, "Full name"), name),
      h("div", { class: "field" }, h("label", { for: "pphone" }, "Mobile number"), phone,
        h("div", { class: "hint" }, "Lets the family call or WhatsApp you in one tap from Home. A 10-digit Indian number gets +91 added."),
        wa.el),
      h("div", { class: "field" }, h("label", { for: "pdob" }, "Date of birth"), dob,
        h("div", { class: "hint" }, me.date_of_birth ? "Used for birthday reminders and age-based investment plans."
          : "Please add it: the family gets a reminder 7 days before your birthday."))),
    h("button", { class: "btn primary", type: "button", onclick: (e) => busy(e.currentTarget, async () => {
      try {
        me = await api.patch("/auth/me", { full_name: name.value.trim(), phone: phone.value.trim(), ...wa.payload(),
          ...(dob.value ? { date_of_birth: dob.value } : {}) });
        toast("Saved.", "success");
      }
      catch (err) { toast(errorText(err), "error"); }
    }) }, "Save"));
}

function emailsCard() {
  return h("div", { class: "card", id: "emails" }, h("h2", null, "My email addresses"),
    h("p", { class: "muted" }, "You can sign in with any of these. If you lost access to an email, ask an administrator to add your new one to this same account."),
    h("ul", { style: { listStyle: "none", padding: 0 } }, (me.emails || []).map((e) => h("li", { class: "row", style: { padding: ".4rem 0", borderBottom: "1px solid var(--border)" } },
      h("span", null, e.email), e.is_primary ? pill("main", "ok") : null, e.verified ? pill("verified", "ok") : null, h("span", { class: "spacer" }),
      e.is_primary ? null : h("button", { class: "btn small", type: "button", onclick: async () => {
        try { me = await api.post(`/auth/me/emails/${e.id}/primary`); render(); toast("Main email changed.", "success"); } catch (err) { toast(errorText(err), "error"); }
      } }, "Make main")))),
    me.emails && me.emails.length ? null : h("p", { class: "muted" }, "No email on this account yet."));
}

async function passwordCard(force) {
  const cur = passwordInput("current_password", "current-password");
  const pw = passwordInput("new_password", "new-password");
  const pw2 = passwordInput("confirm_password", "new-password");
  const msg = h("div", { "aria-live": "assertive" });
  return h("div", { class: "card", id: "password" },
    h("h2", null, force ? "Please choose your own password" : "Change password"),
    force ? h("div", { class: "alert warning" }, "You signed in with a temporary password. Choose a new one to continue.") : null,
    msg,
    me.has_password ? h("div", { class: "field" }, h("label", null, force ? "Temporary password" : "Current password"), cur) : null,
    h("div", { class: "field" }, h("label", null, "New password"), pw, h("div", { class: "hint" }, await passwordHint())),
    h("div", { class: "field" }, h("label", null, "Type the new password again"), pw2),
    h("button", { class: "btn primary", type: "button", onclick: (e) => busy(e.currentTarget, async () => {
      if (pw.input.value !== pw2.input.value) return clear(msg, h("div", { class: "alert error" }, "The two new passwords do not match."));
      try {
        const r = await api.post("/auth/change-password", { current_password: cur.input.value, new_password: pw.input.value, confirm_password: pw2.input.value });
        toast(r.message, "success");
        broadcast("password-changed");
        if (force) location.replace("/dashboard.html");
        cur.input.value = pw.input.value = pw2.input.value = "";
        clear(msg);
      } catch (err) { clear(msg, h("div", { class: "alert error", role: "alert" }, errorText(err))); }
    }) }, "Change password"));
}

async function sessionsCard() {
  const list = await api.get("/sessions");
  const active = list.filter((s) => !s.revoked_at);
  return h("div", { class: "card", id: "sessions" }, h("div", { class: "card-head" }, h("h2", null, "Where I am signed in"),
    h("button", { class: "btn small danger", type: "button", onclick: async () => {
      if (!(await confirmDialog("Sign out from every device, including this one?", { danger: true, ok: "Sign out everywhere" }))) return;
      await api.post("/auth/logout-all");
      broadcast("signed-out");
      location.href = "/login.html";
    } }, "Sign out everywhere")),
  h("ul", { style: { listStyle: "none", padding: 0 } }, active.map((s) => h("li", { style: { padding: ".6rem 0", borderBottom: "1px solid var(--border)" } },
    h("div", { class: "row" }, h("strong", null, s.device || "Unknown device"), s.current ? pill("this device", "ok") : null,
      s.remember_me ? pill("kept signed in", "warning") : null, h("span", { class: "spacer" }),
      h("button", { class: "btn small", type: "button", onclick: async () => {
        if (s.current) return signOut();
        await api.del(`/sessions/${s.id}`);
        toast("That device was signed out.", "success");
        render();
      } }, s.current ? "Sign out" : "Sign out that device")),
    h("div", { class: "muted" }, `Signed in ${fmtDateTime(s.created_at)} · last used ${fmtDateTime(s.last_used_at)} · via ${s.auth_method}${s.ip_address ? " · " + s.ip_address : ""}`)))));
}

function displayCard() {
  const themes = [["light", "☀️ Light"], ["dark", "🌙 Dark"], ["contrast", "◐ High contrast (easiest to read)"]];
  const cur = document.documentElement.dataset.theme;
  return h("div", { class: "card" }, h("h2", null, "Display"),
    h("p", { class: "muted" }, "Text size is saved on this device. You can also use Ctrl + and Ctrl − on a computer, or pinch to zoom on a phone."),
    h("div", { class: "row" }, h("button", { class: "btn big", type: "button", onclick: () => window.HCZoom.dec() }, "A− Smaller"),
      h("output", { "data-zoom-out": "", style: { fontWeight: 800, minWidth: "4rem", textAlign: "center" } }, `${Math.round(window.HCZoom.get() * 100)}%`),
      h("button", { class: "btn big", type: "button", onclick: () => window.HCZoom.inc() }, "A+ Bigger"),
      h("button", { class: "btn", type: "button", onclick: () => window.HCZoom.reset() }, "Normal")),
    h("div", { class: "chips", style: { marginTop: "1rem" } }, themes.map(([v, l]) => h("button", { class: "chip", type: "button", "aria-pressed": String(cur === v),
      onclick: (e) => { window.HCZoom.theme(v); e.currentTarget.parentElement.querySelectorAll(".chip").forEach((c) => c.setAttribute("aria-pressed", String(c === e.currentTarget))); } }, l))));
}

async function render() {
  me = await api.get("/auth/me");
  const force = !!me.must_change_password;
  const parts = force ? [await passwordCard(true)] : [profileCard(), displayCard(), emailsCard(), await passwordCard(false), await sessionsCard()];
  clear($("main"), h("div", { class: "page-head" }, h("h1", null, "My profile")), parts);
  if (location.hash) document.querySelector(location.hash)?.scrollIntoView();
}

async function main() {
  me = await initShell({ allowPasswordChange: true });
  await render();
}

run(main);
