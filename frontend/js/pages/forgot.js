// Forgot password: (1) ask an administrator for help, (2) use the one-time code they give you.
import { api } from "../api.js";
import { $, busy, clear, errorText, h, params } from "../ui.js";
import { brand, passwordHint, passwordInput, zoomRow } from "./public.js";

const main = $("main");

async function init() {
  const msg = h("div", { "aria-live": "assertive" });
  const say = (kind, text) => clear(msg, h("div", { class: `alert ${kind}`, role: kind === "error" ? "alert" : "status" }, text));

  const reqForm = h("form", { novalidate: true },
    h("div", { class: "field" }, h("label", { for: "rid" }, "Your User ID or email"),
      h("input", { id: "rid", name: "identifier", type: "text", required: true, autocapitalize: "none" })),
    h("button", { class: "btn primary block", type: "submit" }, "Ask an administrator for help"));
  reqForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const identifier = reqForm.identifier.value.trim();
    if (!identifier) return say("error", "Please enter your User ID or email.");
    await busy(reqForm.querySelector("button"), async () => {
      try { say("success", (await api.post("/auth/forgot-password", { identifier })).message); } catch (err) { say("error", errorText(err)); }
    });
  });

  const pw = passwordInput("new_password", "new-password");
  const pw2 = passwordInput("confirm_password", "new-password");
  const resetForm = h("form", { novalidate: true },
    h("div", { class: "field" }, h("label", { for: "xid" }, "Your User ID or email"),
      h("input", { id: "xid", name: "identifier", type: "text", required: true, autocapitalize: "none", value: params().user || "" })),
    h("div", { class: "field" }, h("label", { for: "code" }, "Reset code from your administrator"),
      h("input", { id: "code", name: "code", type: "text", required: true, autocomplete: "one-time-code", autocapitalize: "characters" })),
    h("div", { class: "field" }, h("label", null, "New password"), pw, h("div", { class: "hint" }, await passwordHint())),
    h("div", { class: "field" }, h("label", null, "Type the new password again"), pw2),
    h("button", { class: "btn primary block", type: "submit" }, "Set new password"));
  resetForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const body = { identifier: resetForm.identifier.value.trim(), code: resetForm.code.value.trim(),
      new_password: pw.input.value, confirm_password: pw2.input.value };
    if (!body.identifier || !body.code || !body.new_password) return say("error", "Please fill in every field.");
    if (body.new_password !== body.confirm_password) return say("error", "The two passwords do not match.");
    await busy(resetForm.querySelector("button"), async () => {
      try {
        say("success", (await api.post("/auth/reset-password", body)).message);
        resetForm.reset();
        setTimeout(() => location.assign("/login.html"), 2500);
      } catch (err) { say("error", errorText(err)); }
    });
  });

  clear(main, zoomRow(), brand(), h("div", { class: "card" }, h("h1", null, "Forgot password"), msg,
    h("h2", null, "1. Ask for help"),
    h("p", { class: "muted" }, "For your safety, passwords are reset by your household administrator. They will give you a one-time code or a temporary password in person."),
    reqForm,
    h("h2", { style: { marginTop: "1.5rem" } }, "2. I have a reset code"), resetForm,
    h("p", { style: { marginTop: "1rem" } }, h("a", { href: "/login.html" }, "← Back to sign in"))));
}

init();
