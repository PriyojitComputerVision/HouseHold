// Self-registration: creates a PENDING account that an administrator must approve.
import { api } from "../api.js";
import { $, busy, clear, errorText, h } from "../ui.js";
import { brand, passwordHint, passwordInput, zoomRow } from "./public.js";

const main = $("main");

async function init() {
  const msg = h("div", { "aria-live": "assertive" });
  const pw = passwordInput("password", "new-password");
  const pw2 = passwordInput("confirm_password", "new-password");
  const hint = await passwordHint();
  const form = h("form", { novalidate: true },
    h("div", { class: "field" }, h("label", { for: "full_name" }, "Your full name"),
      h("input", { id: "full_name", name: "full_name", type: "text", autocomplete: "name", required: true, maxlength: "120" })),
    h("div", { class: "field" }, h("label", { for: "user_id" }, "Choose a User ID"),
      h("input", { id: "user_id", name: "user_id", type: "text", autocomplete: "username", required: true, maxlength: "40", autocapitalize: "none", spellcheck: "false" }),
      h("div", { class: "hint" }, "3–40 letters, numbers, dot, dash or underscore. You will sign in with this.")),
    h("div", { class: "field" }, h("label", { for: "date_of_birth" }, "Date of birth"),
      h("input", { id: "date_of_birth", name: "date_of_birth", type: "date", autocomplete: "bday", required: true,
        max: new Date().toISOString().slice(0, 10), min: "1900-01-01" }),
      h("div", { class: "hint" }, "Used for birthday reminders in the family and for age-based investment plans.")),
    h("div", { class: "field" }, h("label", { for: "email" }, "Email"),
      h("input", { id: "email", name: "email", type: "email", autocomplete: "email", required: true, maxlength: "254" })),
    h("div", { class: "field" }, h("label", null, "Password"), pw, h("div", { class: "hint" }, hint)),
    h("div", { class: "field" }, h("label", null, "Type the password again"), pw2),
    h("button", { class: "btn primary big block", type: "submit" }, "Create account"));

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    clear(msg);
    const body = {
      full_name: form.full_name.value.trim(), user_id: form.user_id.value.trim(), email: form.email.value.trim(),
      password: pw.input.value, confirm_password: pw2.input.value, date_of_birth: form.date_of_birth.value,
    };
    if (!body.full_name || !body.user_id || !body.email || !body.password || !body.date_of_birth) {
      clear(msg, h("div", { class: "alert error", role: "alert" }, "Please fill in every field."));
      return;
    }
    if (body.password !== body.confirm_password) {
      clear(msg, h("div", { class: "alert error", role: "alert" }, "The two passwords do not match."));
      return;
    }
    await busy(form.querySelector("button[type=submit]"), async () => {
      try {
        const r = await api.post("/auth/register", body);
        clear(main, zoomRow(), brand(), h("div", { class: "card" },
          h("h1", null, "Thank you!"), h("div", { class: "alert success" }, r.message),
          h("p", null, "You can sign in now — you will see a waiting page until an administrator approves you."),
          h("a", { class: "btn primary big block", href: "/login.html" }, "Go to sign in")));
      } catch (err) {
        clear(msg, h("div", { class: "alert error", role: "alert" }, errorText(err)));
      }
    });
  });

  clear(main, zoomRow(), brand(), h("div", { class: "card" }, h("h1", null, "Create an account"),
    h("p", { class: "muted" }, "An administrator of your household will approve your account."), msg, form,
    h("p", { style: { marginTop: "1rem" } }, "Already have an account? ", h("a", { href: "/login.html" }, "Sign in"))));
}

init();
