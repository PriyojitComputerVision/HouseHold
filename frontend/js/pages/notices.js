// Notice board: important messages for everyone. Admins (notices.manage) post, edit,
// pin, schedule and remove notices; the Super Admin can also post to every household.
import { api } from "../api.js";
import { initShell, run } from "../shell.js";
import { $, clear, confirmDialog, dialog, errorText, field, fmtDateTime, h, select, toast } from "../ui.js";

let me;
let canManage = false;
const PRI = [["info", "ℹ️ Information"], ["important", "⚠️ Important"], ["urgent", "🚨 Urgent"]];
const KIND = { info: "info", important: "warning", urgent: "error" };

const toLocalInput = (iso) => {
  if (!iso) return "";
  const d = new Date(iso);
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
};
const fromLocalInput = (v) => (v ? new Date(v).toISOString() : null);

export function noticeCard(n, { onRead, manage } = {}) {
  return h("article", { class: `alert ${KIND[n.priority] || "info"}`, style: { opacity: n.live ? 1 : 0.6 } },
    h("div", { class: "row" },
      h("strong", { style: { fontSize: "1.1rem" } }, `${n.pinned ? "📌 " : ""}${PRI.find((p) => p[0] === n.priority)?.[1].split(" ")[0] || ""} ${n.title}`),
      h("span", { class: "spacer" }),
      n.for_all_households ? h("span", { class: "pill" }, "everyone") : null,
      n.live ? null : h("span", { class: "pill warning" }, "not showing")),
    h("p", { style: { margin: ".4rem 0", whiteSpace: "pre-wrap" } }, n.message),
    h("div", { class: "row muted", style: { fontSize: ".85rem" } },
      h("span", null, `${n.author} · ${fmtDateTime(n.created_at)}${n.expires_at ? ` · until ${fmtDateTime(n.expires_at)}` : ""}`),
      h("span", { class: "spacer" }),
      !n.read && onRead ? h("button", { class: "btn small", type: "button", onclick: () => onRead(n) }, "✓ Got it") : null,
      manage && n.can_manage ? manage(n) : null));
}

function edit(n) {
  const f = {
    title: h("input", { type: "text", maxlength: "150", value: n ? n.title : "" }),
    message: h("textarea", { maxlength: "5000", style: { minHeight: "8rem" } }, n ? n.message : ""),
    priority: select("priority", PRI, n ? n.priority : "info"),
    pinned: h("input", { type: "checkbox", checked: n ? n.pinned : false }),
    starts_at: h("input", { type: "datetime-local", value: n ? toLocalInput(n.starts_at) : "" }),
    expires_at: h("input", { type: "datetime-local", value: n ? toLocalInput(n.expires_at) : "" }),
    all: h("input", { type: "checkbox" }),
  };
  dialog({
    title: n ? "Change notice" : "New notice",
    body: h("div", null, field("Heading", f.title), field("Message", f.message), field("How important", f.priority, "Important and urgent notices also ring everyone's 🔔."),
      h("label", { class: "check" }, f.pinned, "Pin to the top"),
      h("div", { class: "grid cols-2" }, field("Show from (optional)", f.starts_at), field("Show until (optional)", f.expires_at)),
      !n && me.is_super_admin ? h("label", { class: "check" }, f.all, "Show to every household") : null),
    actions: [{ label: "Cancel" }, { label: n ? "Save" : "Post notice", kind: "primary", handler: async () => {
      const body = { title: f.title.value.trim(), message: f.message.value.trim(), priority: f.priority.value, pinned: f.pinned.checked,
        starts_at: fromLocalInput(f.starts_at.value), expires_at: fromLocalInput(f.expires_at.value) };
      if (!body.title || !body.message) { toast("Write a heading and a message.", "error"); return false; }
      try {
        if (n) await api.patch(`/notices/${n.id}`, body);
        else await api.post("/notices", { ...body, for_all_households: f.all.checked });
        toast(n ? "Notice updated." : "Notice posted.", "success");
        load();
      } catch (e) { toast(errorText(e), "error"); return false; }
    } }],
  });
}

const manageButtons = (n) => h("span", { class: "row" },
  h("button", { class: "btn small", type: "button", onclick: () => edit(n) }, "Edit"),
  h("button", { class: "btn small", type: "button", onclick: async () => {
    await api.patch(`/notices/${n.id}`, { is_active: !n.is_active });
    load();
  } }, n.is_active ? "Hide" : "Show"),
  h("button", { class: "btn small ghost", type: "button", onclick: async () => {
    if (!(await confirmDialog(`Remove the notice “${n.title}”?`, { danger: true, ok: "Remove" }))) return;
    await api.del(`/notices/${n.id}`);
    load();
  } }, "🗑"));

async function load() {
  const list = await api.get("/notices", { include_inactive: canManage });
  clear($("#list"), list.length ? list.map((n) => noticeCard(n, {
    onRead: async (x) => { await api.post(`/notices/${x.id}/read`); load(); },
    manage: canManage ? manageButtons : null,
  })) : h("div", { class: "empty card" }, "No notices right now."));
}

async function main() {
  me = await initShell();
  canManage = me.permissions.includes("notices.manage");
  clear($("main"),
    h("div", { class: "page-head" }, h("h1", null, "📢 Notices"),
      canManage ? h("button", { class: "btn primary big", type: "button", onclick: () => edit(null) }, "➕ New notice") : null),
    h("p", { class: "muted" }, "Important messages for everyone in the family."),
    h("div", { id: "list" }));
  await load();
}

if (location.pathname.endsWith("/notices.html")) run(main);
