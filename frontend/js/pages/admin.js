// Administration: approvals, users (status/role/emails/permissions/passwords/sessions),
// password-reset requests, households, categories, Google Sheets and the audit log.
// The server enforces RBAC + ABAC on every call; the UI only hides what cannot be used.
import { api } from "../api.js";
import { initShell, run } from "../shell.js";
import {
  $, busy, clear, confirmDialog, dialog, errorText, field, fmtDateTime, h, pill, secretDialog, select, toast,
  whatsappChoice,
} from "../ui.js";

let me;
let households = [];
const TABS = [
  ["users", "👥 Users"], ["notices", "📢 Notices"], ["resets", "🔑 Password help"], ["categories", "🏷️ Categories"],
  ["sheets", "📗 Google Sheets"], ["audit", "📜 Activity log"], ["households", "🏘️ Households"],
];

const can = (p) => me.permissions.includes(p);
const fail = (e) => toast(errorText(e), "error", 7000);

// ------------------------------------------------------------------ users
const today = () => new Date().toISOString().slice(0, 10);
const dobInput = (value) => h("input", { type: "date", value: value || "", max: today(), min: "1900-01-01", "aria-label": "Date of birth" });
const RELATIONSHIPS = ["Father", "Mother", "Wife", "Son", "Daughter"];
const relInput = (value) => {
  const sel = select("relationship", [["", "— Not set —"], ...RELATIONSHIPS.map((r) => [r, r])], value || "");
  sel.setAttribute("aria-label", "Relationship");
  return sel;
};
const birthdayText = (dob) => (dob ? new Date(`${dob}T00:00:00`).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" }) : null);

async function usersTab(box) {
  const [all, pending] = await Promise.all([api.get("/users"), api.get("/users/pending")]);
  const pendingBox = pending.length ? h("div", { class: "card", id: "pendingCard" }, h("h2", null, `Waiting for approval (${pending.length})`),
    pending.map((u) => h("div", { class: "row", style: { padding: ".5rem 0", borderBottom: "1px solid var(--border)" } },
      h("div", null, h("strong", null, u.full_name), ` (${u.user_id})`, h("div", { class: "muted" }, `${u.email || "no email"} · registered ${fmtDateTime(u.created_at)}`)),
      h("span", { class: "spacer" }),
      me.is_super_admin && households.length > 1 ? select("hh", households.map((x) => [x.id, x.name]), me.household_id, { "aria-label": "Household", id: `hh${u.id}`, style: "max-width:12rem" }) : null,
      h("button", { class: "btn primary", type: "button", onclick: (e) => busy(e.currentTarget, async () => {
        const hh = document.getElementById(`hh${u.id}`);
        try { await api.post("/users/approve", { user_pk: u.id, household_id: hh ? +hh.value : null }); toast(`${u.full_name} approved.`, "success"); show("users"); } catch (err) { fail(err); }
      }) }, "✔ Approve"),
      h("button", { class: "btn", type: "button", onclick: async () => {
        if (!(await confirmDialog(`Reject ${u.full_name}'s registration?`, { danger: true, ok: "Reject" }))) return;
        try { await api.post("/users/reject", { user_pk: u.id }); show("users"); } catch (err) { fail(err); }
      } }, "✖ Reject")))) : null;

  const rows = all.filter((u) => u.status !== "PENDING");
  const noBday = rows.filter((u) => !u.date_of_birth && u.status === "ACTIVE");
  const missingBox = noBday.length ? h("div", { class: "alert warning" },
    h("strong", null, `🎂 ${noBday.length} ${noBday.length === 1 ? "person has" : "people have"} no birthday yet. `),
    "Birthdays are needed for reminders. Add them here:",
    h("div", { class: "row", style: { marginTop: ".5rem", flexWrap: "wrap" } }, noBday.map((u) => {
      const inp = dobInput();
      return h("span", { class: "row", style: { gap: ".4rem" } }, h("span", null, u.full_name), inp,
        h("button", { class: "btn small primary", type: "button", onclick: (e) => busy(e.currentTarget, async () => {
          if (!inp.value) return toast("Pick the date of birth first.", "error");
          try {
            if (u.id === me.id) await api.patch("/auth/me", { date_of_birth: inp.value });
            else await api.patch(`/users/${u.id}`, { date_of_birth: inp.value });
            toast(`Saved ${u.full_name}'s birthday.`, "success"); show("users", true);
          } catch (err) { fail(err); }
        }) }, "Save"));
    }))) : null;
  clear(box, pendingBox, missingBox,
    h("div", { class: "card" }, h("div", { class: "card-head" }, h("h2", null, "Everyone"), h("button", { class: "btn primary", type: "button", onclick: createUser }, "➕ Create account")),
      h("div", { class: "table-wrap" }, h("table", { class: "cards-sm" },
        h("thead", null, h("tr", null, ["Name", "User ID", "Main email", "Birthday", "Role", "Status", "Household", "Last sign-in", ""].map((t) => h("th", null, t)))),
        h("tbody", null, rows.map((u) => h("tr", null,
          h("td", { "data-label": "Name" }, h("strong", null, u.full_name), u.relationship ? h("span", { class: "muted" }, ` (${u.relationship})`) : null), h("td", { "data-label": "User ID" }, u.user_id),
          h("td", { "data-label": "Email" }, u.email || "—", u.emails && u.emails.length > 1 ? h("span", { class: "muted" }, ` +${u.emails.length - 1}`) : null),
          h("td", { "data-label": "Birthday" }, birthdayText(u.date_of_birth) || pill("missing", "warning")),
          h("td", { "data-label": "Role" }, (u.role || "").replace("_", " ").toLowerCase()), h("td", { "data-label": "Status" }, pill(u.status), u.locked ? pill("locked", "danger") : null),
          h("td", { "data-label": "Household" }, u.household_name || "—"), h("td", { "data-label": "Last sign-in" }, fmtDateTime(u.last_login_at)),
          h("td", { "data-label": "" }, u.id === me.id ? h("a", { class: "btn small", href: "/profile.html" }, "My profile")
            : h("button", { class: "btn small", type: "button", onclick: () => manageUser(u.id) }, "Manage")))))))));
}

function createUser() {
  const f = { user_id: h("input", { type: "text", maxlength: "40", autocapitalize: "none" }), full_name: h("input", { type: "text", maxlength: "120" }),
    email: h("input", { type: "email", maxlength: "254" }), date_of_birth: dobInput(), relationship: relInput(), temporary_password: h("input", { type: "text", maxlength: "128", placeholder: "Leave empty to generate one" }),
    role: select("role", me.is_super_admin ? [["MEMBER", "Member"], ["ADMIN", "Admin"]] : [["MEMBER", "Member"]], "MEMBER"),
    household_id: me.is_super_admin ? select("household_id", households.map((x) => [x.id, x.name]), me.household_id) : null };
  dialog({
    title: "Create an account",
    body: h("div", null, h("p", { class: "muted" }, "The person will be asked to choose their own password at first sign-in."),
      field("Full name", f.full_name), field("User ID (for signing in)", f.user_id), field("Date of birth", f.date_of_birth),
      field("Relationship in the family (optional)", f.relationship), field("Email (optional)", f.email),
      field("Temporary password", f.temporary_password), field("Role", f.role), f.household_id ? field("Household", f.household_id) : null),
    actions: [{ label: "Cancel" }, { label: "Create", kind: "primary", handler: async () => {
      if (!f.date_of_birth.value) { toast("Date of birth is required for every new account.", "error"); return false; }
      try {
        const r = await api.post("/users/create", { user_id: f.user_id.value.trim(), full_name: f.full_name.value.trim(), email: f.email.value.trim() || null,
          date_of_birth: f.date_of_birth.value, relationship: f.relationship.value.trim() || null,
          temporary_password: f.temporary_password.value || null, role: f.role.value, household_id: f.household_id ? +f.household_id.value : null });
        secretDialog("Account created", `Give these to ${r.user.full_name} in person — User ID: ${r.user.user_id}. Temporary password:`, r.temporary_password, r.message);
        show("users");
      } catch (e) { fail(e); return false; }
    } }],
  });
}

async function manageUser(pk) {
  let u;
  try { u = await api.get(`/users/${pk}`); } catch (e) { return fail(e); }
  const refresh = () => { d.close(); manageUser(pk); show("users", true); };
  const act = (label, fn, kind = "") => h("button", { class: `btn small ${kind}`, type: "button", onclick: (e) => busy(e.currentTarget, async () => {
    try { await fn(); } catch (err) { fail(err); }
  }) }, label);

  const statusSel = select("status", [["ACTIVE", "Active"], ["DISABLED", "Disabled (cannot sign in)"]], u.status === "DISABLED" ? "DISABLED" : "ACTIVE");
  const roleSel = me.is_super_admin ? select("role", [["MEMBER", "Member"], ["ADMIN", "Admin"]], u.role) : null;
  const hhSel = me.is_super_admin ? select("hh", households.map((x) => [x.id, x.name]), u.household_id) : null;
  const dob = dobInput(u.date_of_birth);
  const rel = relInput(u.relationship);
  const mobile = h("input", { type: "tel", inputmode: "tel", maxlength: "25", value: u.phone || "", placeholder: "98765 43210", "aria-label": "Mobile number" });
  const wa = whatsappChoice(u);
  const newEmail = h("input", { type: "email", placeholder: "new.address@example.com", "aria-label": "New email" });
  const makePrimary = h("input", { type: "checkbox", checked: true });
  const merge = h("input", { type: "checkbox" });

  const perms = me.is_super_admin && u.role === "ADMIN" ? await api.get(`/users/${pk}/permissions`).catch(() => null) : null;
  const catalog = perms ? await api.get("/users/permissions") : [];

  const body = h("div", { class: "stack" },
    h("dl", { class: "kv" }, h("dt", null, "User ID"), h("dd", null, u.user_id), h("dt", null, "Status"), h("dd", null, pill(u.status)),
      h("dt", null, "Signs in with"), h("dd", null, `${u.has_password ? "password" : ""}${u.google_linked ? " · Google" : ""}${u.auth_provider === "neon" ? " · Neon Auth" : ""}`),
      h("dt", null, "Created"), h("dd", null, fmtDateTime(u.created_at)), h("dt", null, "Last sign-in"), h("dd", null, fmtDateTime(u.last_login_at))),
    h("h3", null, "Birthday"),
    h("div", { class: "row" }, dob, act("Save birthday", async () => {
      if (!dob.value) return toast("Pick the date of birth first.", "error");
      await api.patch(`/users/${pk}`, { date_of_birth: dob.value }); toast("Birthday saved.", "success"); refresh();
    })),
    h("h3", null, "Mobile and WhatsApp number"),
    h("div", { class: "row" }, mobile),
    wa.el,
    h("div", { class: "row" }, act("Save numbers", async () => {
      await api.patch(`/users/${pk}`, { phone: mobile.value.trim(), ...wa.payload() }); toast("Numbers saved.", "success"); refresh();
    })),
    h("h3", null, "Relationship in the family"),
    h("div", { class: "row" }, rel, act("Save relationship", async () => {
      await api.patch(`/users/${pk}`, { relationship: rel.value.trim() }); toast("Relationship saved.", "success"); refresh();
    })),
    h("h3", null, "Access"),
    h("div", { class: "row" }, statusSel, act("Save status", async () => { await api.post(`/users/${pk}/status`, { status: statusSel.value }); toast("Status saved.", "success"); refresh(); })),
    roleSel ? h("div", { class: "row" }, roleSel, act("Save role", async () => { await api.post(`/users/${pk}/role`, { role: roleSel.value }); toast("Role saved.", "success"); refresh(); })) : null,
    hhSel ? h("div", { class: "row" }, hhSel, act("Move household", async () => { await api.post(`/users/${pk}/household`, { household_id: +hhSel.value }); toast("Moved.", "success"); refresh(); })) : null,
    h("h3", null, "Email addresses"),
    h("p", { class: "muted" }, "Add a new email if the person lost access to the old one — it stays the same account with all its expenses."),
    h("ul", { style: { listStyle: "none", padding: 0 } }, u.emails.map((e) => h("li", { class: "row", style: { padding: ".3rem 0" } },
      h("span", null, e.email), e.is_primary ? pill("main", "ok") : null, h("span", { class: "spacer" }),
      e.is_primary ? null : act("Make main", async () => { await api.post(`/users/${pk}/emails/${e.id}/primary`); refresh(); }),
      u.emails.length > 1 ? act("Remove", async () => {
        if (!(await confirmDialog(`Remove ${e.email} from this account?`, { danger: true, ok: "Remove" }))) return;
        await api.del(`/users/${pk}/emails/${e.id}`); refresh();
      }, "ghost") : null))),
    h("div", { class: "row" }, newEmail, act("Add email", async () => {
      try {
        await api.post(`/users/${pk}/emails`, { email: newEmail.value.trim(), make_primary: makePrimary.checked, merge_pending_duplicate: merge.checked });
        toast("Email added.", "success"); refresh();
      } catch (err) {
        if (err.code === "EMAIL_ON_PENDING_DUPLICATE") toast(`${err.message} Tick "remove the duplicate registration" and try again.`, "error", 9000); else throw err;
      }
    })),
    h("label", { class: "check" }, makePrimary, "Make it the main email"),
    h("label", { class: "check" }, merge, "If this email was used for a new (pending) registration, remove that duplicate registration"),
    h("h3", null, "Password help"),
    h("div", { class: "row" },
      act("Give a temporary password", async () => {
        if (!(await confirmDialog(`Create a new temporary password for ${u.full_name}? Their current password stops working and they are signed out everywhere.`, { ok: "Yes" }))) return;
        const r = await api.post(`/users/${pk}/temporary-password`, {});
        secretDialog("Temporary password", `Give this to ${u.full_name} in person:`, r.temporary_password, r.message);
      }),
      act("Give a one-time reset code", async () => {
        const r = await api.post(`/users/${pk}/reset-code`);
        secretDialog("Reset code", `${u.full_name} can use this on the Forgot Password page (valid until ${fmtDateTime(r.expires_at)}):`, r.reset_code, r.message);
      }),
      act("Sign out all devices", async () => { const r = await api.post(`/users/${pk}/sessions/revoke-all`); toast(r.message, "success"); })),
    h("h3", { style: { color: "var(--danger)" } }, "Danger zone"),
    h("div", { class: "alert error" },
      h("p", null, "Deleting an account is permanent. Choose what happens to the expenses and investments this person added."),
      h("button", { class: "btn danger", type: "button", onclick: () => deleteUser(u, () => { d.close(); show("users"); }) }, `🗑 Delete ${u.full_name}…`)),
    perms ? h("div", null, h("h3", null, "Extra permissions (Admins only)"),
      h("p", { class: "muted" }, "Tick to allow, untick to deny. ‘Default’ follows the Admin role."),
      catalog.map((c) => {
        const ov = perms.overrides[c.code];
        const s = select(`p_${c.code}`, [["", `Default (${perms.role_defaults.includes(c.code) ? "allowed" : "not allowed"})`], ["true", "Allowed"], ["false", "Not allowed"]],
          ov === undefined || ov === null ? "" : String(ov));
        s.addEventListener("change", async () => {
          try {
            await api.put(`/users/${pk}/permissions`, { changes: { [c.code]: s.value === "" ? null : s.value === "true" } });
            toast("Permission saved.", "success");
          } catch (err) { fail(err); }
        });
        return h("div", { class: "row", style: { padding: ".3rem 0", borderBottom: "1px dashed var(--border)" } },
          h("div", { style: { flex: "1 1 14rem" } }, h("strong", null, c.code), h("div", { class: "muted" }, c.description)), s);
      })) : (me.is_super_admin && u.role === "MEMBER" ? h("p", { class: "muted" }, "Make this person an Admin to grant extra permissions.") : null));
  const d = dialog({ title: `Manage ${u.full_name}`, body, actions: [{ label: "Close", kind: "primary" }] });
}

function deleteUser(u, done) {
  const confirmInput = h("input", { type: "text", autocomplete: "off", autocapitalize: "none", placeholder: u.user_id, "aria-label": "Type the User ID to confirm" });
  const keep = h("input", { type: "radio", name: "recs", value: "keep", checked: true });
  const purge = h("input", { type: "radio", name: "recs", value: "purge" });
  dialog({
    title: `Delete ${u.full_name}?`,
    body: h("div", { class: "stack" },
      h("label", { class: "check" }, keep, "Keep their expenses and investments (they will show as ‘unassigned’)"),
      h("label", { class: "check" }, purge, "Also delete everything they added — expenses, receipts, recurring items and investments"),
      h("p", null, "To confirm, type their User ID: ", h("strong", null, u.user_id)), confirmInput,
      h("p", { class: "muted" }, "This cannot be undone. The deletion is recorded in the activity log.")),
    actions: [{ label: "Cancel" }, { label: "Delete permanently", kind: "danger", handler: async () => {
      if (confirmInput.value.trim().toLowerCase() !== u.user_id.toLowerCase()) { toast("The User ID does not match.", "error"); return false; }
      try {
        const r = await api.post(`/users/${u.id}/delete`, { confirm_user_id: confirmInput.value.trim(), delete_records: purge.checked });
        toast(r.records_deleted ? `Deleted ${r.deleted_user} and ${r.expenses} expense(s), ${r.investments} investment(s).` : `Deleted ${r.deleted_user}. Their records were kept.`, "success", 7000);
        done();
      } catch (e) { fail(e); return false; }
    } }],
  });
}

// ------------------------------------------------------------------ password reset requests
async function resetsTab(box) {
  const list = await api.get("/users/password-resets");
  clear(box, h("div", { class: "card" }, h("h2", null, "People who asked for password help"),
    list.length ? list.map((r) => h("div", { class: "row", style: { padding: ".5rem 0", borderBottom: "1px solid var(--border)" } },
      h("div", null, h("strong", null, r.user.full_name), ` (${r.user.user_id})`, h("div", { class: "muted" }, `Asked ${fmtDateTime(r.requested_at)} · ${r.status.toLowerCase()}`)),
      h("span", { class: "spacer" }),
      h("button", { class: "btn small", type: "button", onclick: (e) => busy(e.currentTarget, async () => {
        try { const x = await api.post(`/users/${r.user.id}/reset-code`); secretDialog("Reset code", `Give this to ${r.user.full_name}:`, x.reset_code, x.message); show("resets", true); } catch (err) { fail(err); }
      }) }, "Give reset code"),
      h("button", { class: "btn small", type: "button", onclick: (e) => busy(e.currentTarget, async () => {
        try { const x = await api.post(`/users/${r.user.id}/temporary-password`, {}); secretDialog("Temporary password", `Give this to ${r.user.full_name}:`, x.temporary_password, x.message); show("resets", true); } catch (err) { fail(err); }
      }) }, "Give temporary password")))
      : h("p", { class: "empty" }, "No open requests.")));
}

// ------------------------------------------------------------------ categories
async function categoriesTab(box) {
  const list = await api.get("/categories", { include_inactive: true });
  const name = h("input", { type: "text", maxlength: "80", placeholder: "New category name", "aria-label": "New category name" });
  const icon = h("input", { type: "text", maxlength: "16", placeholder: "Emoji", "aria-label": "Icon", style: { maxWidth: "6rem" } });
  const color = h("input", { type: "color", value: "#1f6feb", "aria-label": "Colour", style: { width: "3.5rem", height: "2.9rem" } });
  clear(box, h("div", { class: "card" }, h("h2", null, "Add a category"),
    h("div", { class: "row" }, icon, name, color, h("button", { class: "btn primary", type: "button", onclick: (e) => busy(e.currentTarget, async () => {
      try { await api.post("/categories", { name: name.value.trim(), icon: icon.value.trim(), color: color.value }); toast("Added.", "success"); show("categories", true); } catch (err) { fail(err); }
    }) }, "Add"))),
  h("div", { class: "grid cols-2" }, list.map((c) => {
    const sub = h("input", { type: "text", maxlength: "80", placeholder: "Add sub-category", "aria-label": `Add sub-category to ${c.name}` });
    const rn = h("input", { type: "text", maxlength: "80", value: c.name, "aria-label": "Category name" });
    return h("div", { class: "card", style: { opacity: c.is_active ? 1 : 0.6 } },
      h("div", { class: "row" }, h("span", { style: { fontSize: "1.5rem" } }, c.icon), rn,
        h("button", { class: "btn small", type: "button", onclick: async () => { try { await api.patch(`/categories/${c.id}`, { name: rn.value.trim() }); toast("Renamed.", "success"); } catch (err) { fail(err); } } }, "Rename")),
      h("p", { class: "muted", style: { margin: ".4rem 0" } }, c.subcategories.length ? c.subcategories.map((s) => s.name).join(", ") : "No sub-categories"),
      h("div", { class: "row" }, sub, h("button", { class: "btn small", type: "button", onclick: async () => {
        try { await api.post(`/categories/${c.id}/subcategories`, { name: sub.value.trim() }); show("categories", true); } catch (err) { fail(err); }
      } }, "Add"),
      h("button", { class: "btn small ghost", type: "button", onclick: async () => {
        try { await api.patch(`/categories/${c.id}`, { is_active: !c.is_active }); show("categories", true); } catch (err) { fail(err); }
      } }, c.is_active ? "Hide" : "Show again")));
  })));
}

// ------------------------------------------------------------------ Google Sheets
async function sheetsTab(box) {
  const s = await api.get("/google-sheets/status");
  const id = h("input", { type: "text", value: s.spreadsheet_id || "", placeholder: "Paste the Google Sheet link or ID", "aria-label": "Spreadsheet" });
  const chk = (v) => h("input", { type: "checkbox", checked: v });
  const enabled = chk(s.enabled); const auto = chk(s.auto_sync); const allIn = chk(s.all_in_one_sheet); const monthly = chk(s.monthly_sheets);
  const queue = s.queue || {};
  clear(box, h("div", { class: "card" }, h("h2", null, "Google Sheets"),
    s.credentials_configured ? null : h("div", { class: "alert warning" }, "The server has no Google key yet. Follow the ",
      h("a", { href: "https://github.com/PriyojitComputerVision/HouseHold/blob/main/docs/google-sheets.md", target: "_blank", rel: "noopener noreferrer" }, "Google Sheets setup guide ↗"),
      ". It is free and needs no credit card."),
    s.service_account_email ? h("div", { class: "alert info" }, "Share your Google Sheet with ", h("strong", null, s.service_account_email), " as an Editor.") : null,
    field("Spreadsheet", id),
    h("label", { class: "check" }, enabled, "Sync is on"),
    h("label", { class: "check" }, auto, "Update the sheet automatically after every change"),
    h("p", { class: "hint" }, "When sync is on, the whole sheet is also refreshed every night at 12 AM IST (or at the next check if the server was asleep)."),
    h("label", { class: "check" }, allIn, "Keep one ‘All Expenses’ sheet with everything (with an auto-sum total)"),
    h("label", { class: "check" }, monthly, "Also keep one sheet per month"),
    h("div", { class: "row", style: { marginTop: "1rem" } },
      h("button", { class: "btn primary", type: "button", onclick: (e) => busy(e.currentTarget, async () => {
        try {
          await api.put("/google-sheets/config", { enabled: enabled.checked, spreadsheet_id: id.value.trim() || null, auto_sync: auto.checked, all_in_one_sheet: allIn.checked, monthly_sheets: monthly.checked });
          toast("Saved.", "success"); show("sheets", true);
        } catch (err) { fail(err); }
      }) }, "Save"),
      h("button", { class: "btn", type: "button", onclick: (e) => busy(e.currentTarget, async () => {
        try { const r = await api.post("/google-sheets/test"); toast(r.ok ? `Connected to “${r.spreadsheet_title}”.` : `Could not connect: ${r.error}`, r.ok ? "success" : "error", 8000); } catch (err) { fail(err); }
      }) }, "Test connection"),
      h("button", { class: "btn", type: "button", onclick: (e) => busy(e.currentTarget, async () => {
        if (!(await confirmDialog("Rewrite the whole Google Sheet from the app's data? Manual edits in those sheets will be replaced.", { ok: "Dump everything now" }))) return;
        try { const r = await api.post("/google-sheets/sync"); toast(r.message, "success"); } catch (err) { fail(err); }
      }) }, "⬆ Dump everything now"),
      queue.FAILED ? h("button", { class: "btn", type: "button", onclick: async () => { const r = await api.post("/google-sheets/retry-failed"); toast(`Retrying ${r.requeued} job(s).`, "success"); show("sheets", true); } }, "Retry failed") : null),
    h("dl", { class: "kv", style: { marginTop: "1rem" } },
      h("dt", null, "Sheet"), h("dd", null, s.spreadsheet_url ? h("a", { href: s.spreadsheet_url, target: "_blank", rel: "noopener noreferrer" }, "Open in Google Sheets ↗") : "—"),
      h("dt", null, "Last success"), h("dd", null, fmtDateTime(s.last_success_at)),
      h("dt", null, "Last problem"), h("dd", null, s.last_error ? `${s.last_error} (${fmtDateTime(s.last_error_at)})` : "none"),
      h("dt", null, "Queue"), h("dd", null, Object.entries(queue).map(([k, v]) => `${k.toLowerCase()}: ${v}`).join(" · ") || "empty"))));
}

// ------------------------------------------------------------------ audit log
async function auditTab(box, page = 1) {
  const action = h("input", { type: "search", placeholder: "Filter, e.g. expense. or auth.", "aria-label": "Action filter", value: box.dataset.filter || "" });
  const r = await api.get("/audit-logs", { page, page_size: 50, action: box.dataset.filter || undefined });
  action.addEventListener("change", () => { box.dataset.filter = action.value.trim(); auditTab(box, 1); });
  const pages = Math.max(1, Math.ceil(r.total / r.page_size));
  clear(box, h("div", { class: "card" }, h("div", { class: "card-head" }, h("h2", null, "Activity log"), action),
    h("div", { class: "table-wrap" }, h("table", { class: "cards-sm" },
      h("thead", null, h("tr", null, ["When", "What", "Who", "Item", "Details"].map((t) => h("th", null, t)))),
      h("tbody", null, r.items.map((a) => h("tr", null, h("td", { "data-label": "When" }, fmtDateTime(a.created_at)), h("td", { "data-label": "What" }, a.action),
        h("td", { "data-label": "Who" }, a.actor_user_id ? `#${a.actor_user_id}` : "system"), h("td", { "data-label": "Item" }, a.entity_type ? `${a.entity_type} ${a.entity_id || ""}` : "—"),
        h("td", { "data-label": "Details", style: { maxWidth: "28rem", overflowWrap: "anywhere" } }, a.details ? JSON.stringify(a.details) : "")))))),
    h("div", { class: "row", style: { justifyContent: "center", marginTop: ".6rem" } },
      h("button", { class: "btn", type: "button", disabled: page <= 1, onclick: () => auditTab(box, page - 1) }, "‹ Newer"),
      h("span", null, `Page ${page} of ${pages}`),
      h("button", { class: "btn", type: "button", disabled: page >= pages, onclick: () => auditTab(box, page + 1) }, "Older ›"))));
}

// ------------------------------------------------------------------ households
async function householdsTab(box) {
  households = await api.get("/households");
  const name = h("input", { type: "text", maxlength: "120", placeholder: "Household name", "aria-label": "Household name" });
  clear(box, h("div", { class: "card" }, h("h2", null, "Households"),
    h("p", { class: "muted" }, "Each household's money is completely separate. People only ever see their own household."),
    h("ul", null, households.map((x) => h("li", null, `${x.name} (#${x.id})`))),
    h("div", { class: "row" }, name, h("button", { class: "btn primary", type: "button", onclick: (e) => busy(e.currentTarget, async () => {
      try { await api.post("/households", { name: name.value.trim() }); toast("Household created.", "success"); show("households", true); } catch (err) { fail(err); }
    }) }, "Create"))));
}

// ------------------------------------------------------------------ tabs
async function noticesTab(box) {
  clear(box, h("div", { class: "card" }, h("h2", null, "Notice board"),
    h("p", null, "Post important messages for everyone — they show at the top of everyone's Home page, and important or urgent ones also ring the 🔔 bell."),
    h("a", { class: "btn primary big", href: "/notices.html" }, "Open the notice board")));
}

const RENDER = { notices: noticesTab, users: usersTab, resets: resetsTab, categories: categoriesTab, sheets: sheetsTab, audit: auditTab, households: householdsTab };
const allowed = () => TABS.filter(([k]) => ({
  users: can("users.manage"), notices: can("notices.manage"), resets: can("users.manage"), categories: can("categories.manage"), sheets: can("sheets.manage"),
  audit: can("audit.view"), households: me.is_super_admin,
})[k]);

async function show(tab, keepScroll) {
  const tabs = allowed();
  if (!tabs.some(([k]) => k === tab)) tab = tabs.length ? tabs[0][0] : null;
  document.querySelectorAll(".tabs button").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.tab === tab)));
  if (!tab) return clear($("#tab"), h("div", { class: "alert info" }, "You do not have any administration permissions."));
  if (location.hash !== `#${tab}`) history.replaceState(null, "", `#${tab}`);
  const box = $("#tab");
  const y = window.scrollY;
  box.classList.add("loading");
  try { await RENDER[tab](box); } catch (e) { clear(box, h("div", { class: "alert error" }, errorText(e))); } finally { box.classList.remove("loading"); }
  if (keepScroll) window.scrollTo(0, y);
}

async function main() {
  me = await initShell({ admin: true });
  if (me.is_super_admin) households = await api.get("/households").catch(() => []);
  clear($("main"),
    h("div", { class: "page-head" }, h("h1", null, "Administration")),
    h("div", { class: "tabs", role: "tablist" }, allowed().map(([k, l]) => h("button", { type: "button", role: "tab", "data-tab": k, onclick: () => show(k) }, l))),
    h("div", { id: "tab", role: "tabpanel" }));
  await show((location.hash || "#users").slice(1));
}

run(main);
