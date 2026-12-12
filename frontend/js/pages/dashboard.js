// Home: big, plain-language summary first, then charts that update in place when filters change.
import { api, onBroadcast } from "../api.js";
import { bars, doughnut, line } from "../charts.js";
import { initShell, run } from "../shell.js";
import { noticeCard } from "./notices.js";
import {
  $, addMonths, bar, clear, dialog, errorText, field, fmtDate, GROUP_BY, groupLabel, h, money, pct, select, signedPct, toast, toNum,
} from "../ui.js";

const GROUP_KEY = "dashboard.group_by";
let state = { year: null, month: null, category_id: "", group_by: "week" };
try {
  const saved = localStorage.getItem(GROUP_KEY);
  if (GROUP_BY.some(([v]) => v === saved)) state.group_by = saved;
} catch { /* storage blocked: keep the default */ }
let cats = [];

function stat(label, value, sub, extra) {
  return h("div", { class: "stat" }, h("div", { class: "label" }, label), h("div", { class: "value" }, value),
    sub ? h("div", { class: "sub" }, sub) : null, extra || null);
}
function delta(v, words) {
  const n = toNum(v);
  if (n === null) return h("span", { class: "muted" }, "No earlier data");
  return h("span", { class: n > 0 ? "delta-up" : n < 0 ? "delta-down" : "" }, `${signedPct(n)} ${words}`);
}

async function load() {
  const p = { category_id: state.category_id || undefined };
  if (state.year) Object.assign(p, { year: state.year, month: state.month });
  const d = await api.get("/analytics/dashboard", p);
  const c = d.cards;
  const util = toNum(c.budget_utilization_pct);
  const level = util === null ? "" : util >= 100 ? "over" : util >= 85 ? "danger" : util >= 70 ? "warning" : "";

  clear($("#cards"),
    stat(`Spent in ${c.month_label}`, money(c.month_total), delta(c.mom_same_period_change_pct, `vs same days of ${c.prev_month_label}`)),
    stat("Spent today", money(c.today_total), `${c.transaction_count} entries this month`),
    stat("Budget left", c.budget ? money(c.budget_remaining) : "No budget",
      c.budget ? `${pct(util)} of ${money(c.budget, { whole: true })} used` : h("a", { href: "/budgets.html" }, "Set a monthly budget"),
      c.budget ? bar(util, level) : null),
    stat("Biggest category", c.top_category ? c.top_category.name : "—",
      c.top_category ? `${money(c.top_category.amount)} · ${pct(c.top_category.pct)}` : "Nothing spent yet"),
    stat("Average per day", money(c.avg_daily), `This year so far: ${money(c.year_total, { whole: true })}`),
    stat(`Last month (${c.prev_month_label})`, money(c.prev_month_total), delta(c.mom_change_pct, "this month so far")));

  loadGroups(d.period).catch((e) => clear($("#groupNote"), errorText(e)));

  const s = d.selection;
  clear($("#selection"), h("strong", null, d.period.label), ` · ${s.count} entries · Total ${money(s.total)}`,
    s.count ? ` · Average ${money(s.stats.average)} · Largest ${money(s.stats.max)}` : "");

  const hasCat = d.by_category.length > 0;
  $("#noData").hidden = hasCat;
  doughnut($("#catChart"), d.by_category);
  clear($("#catList"), d.by_category.slice(0, 8).map((i) => h("li", null, `${i.icon || ""} ${i.label}: `, h("strong", null, money(i.amount)), ` (${pct(i.pct)})`)));
  bars($("#monthChart"), d.monthly.map((m) => m.label), [{ label: "Spent", data: d.monthly.map((m) => toNum(m.amount)) }]);
  if (d.daily.length) {
    line($("#dailyChart"), d.daily.map((x) => fmtDate(x.date).slice(0, 6)), [{
      label: "Daily spending", data: d.daily.map((x) => toNum(x.amount)), fill: true,
      pointRadius: d.daily.map((x) => (x.spike ? 6 : 2)), pointBackgroundColor: d.daily.map((x) => (x.spike ? "#c4282d" : "#1f6feb")),
    }]);
  }
  bars($("#compareChart"), d.category_comparison.labels,
    d.category_comparison.series.map((s2) => ({ label: s2.label, color: s2.color, data: s2.values.map(toNum) })));
  bars($("#memberChart"), d.by_member.map((m) => m.label), [{ label: "Paid", data: d.by_member.map((m) => toNum(m.amount)) }], { indexAxis: "y" });
  doughnut($("#methodChart"), d.by_payment_method);

  // Budget vs spent: the whole-month budget first, then every category that has its own budget.
  const b = d.budget_vs_actual;
  const o = b.overall;
  const rows = [
    ...(o.budget !== null ? [{ name: "Whole month", budget: o.budget, spent: o.spent }] : []),
    ...b.categories.filter((x) => x.budget !== null),
  ];
  const box = $("#bvaChart").closest(".chart-box");
  box.hidden = rows.length === 0;
  const note = o.budget === null
    ? [h("span", null, `No budget set for ${b.label}. `), h("a", { href: "/budgets.html" }, "Set a monthly budget")]
    : [`${b.label}: spent ${money(o.spent)} of ${money(o.budget)}`,
      o.run_rate_projection ? ` · at this pace about ${money(o.run_rate_projection)} by month end` : "",
      rows.length === 1 ? " · add category budgets on the Budgets page to see each one here" : ""];
  clear($("#bvaNote"), ...note);
  if (rows.length) {
    bars($("#bvaChart"), rows.map((x) => x.name), [
      { label: "Budget", color: "#9aa6bb", data: rows.map((x) => toNum(x.budget)) },
      { label: "Spent", color: "#1f6feb", data: rows.map((x) => toNum(x.spent)) }],
      { indexAxis: rows.length > 4 ? "y" : "x" });
  }
}

// Spending grouped by person, date, week, month or year, for the chosen period and category. Uses the same
// GET /expenses?group_by=… as the Expenses page, so the totals match it exactly. "Month" covers the 12 months
// up to the chosen one (a single month would be one bar); "Year" covers every year up to it.
async function loadGroups(period) {
  const by = state.group_by;
  let from = period.start;
  if (by === "year") from = undefined;
  else if (by === "month") {
    const [y, m] = addMonths(+period.start.slice(0, 4), +period.start.slice(5, 7), -11);
    from = `${y}-${String(m).padStart(2, "0")}-01`;
  }
  const res = await api.get("/expenses", { group_by: by, sort: "expense_date", date_from: from, date_to: period.end,
    category_id: state.category_id || undefined, page_size: 1 });
  const groups = res.groups || [];
  const total = toNum(res.total_amount) || 0;
  const range = by === "year" ? `Every year up to ${fmtDate(period.end)}`
    : by === "month" ? `${fmtDate(from)} – ${fmtDate(period.end)}` : period.label;
  const month = period.start.slice(0, 7);
  clear($("#groupNote"), `${range} · ${res.total} entries · Total ${money(res.total_amount)} · `,
    h("a", { href: by === "month" || by === "year" ? `/expenses.html?all=1&group=${by}` : `/expenses.html?month=${month}&group=${by}` }, "See the entries"));
  $("#groupEmpty").hidden = groups.length > 0;
  $("#groupChart").closest(".chart-box").hidden = groups.length === 0;
  bars($("#groupChart"), groups.map((g) => groupLabel(by, g.key, g.label, true)),
    [{ label: "Spent", data: groups.map((g) => toNum(g.amount)) }], { indexAxis: by === "contributor" ? "y" : "x" });
  clear($("#groupTable"), groups.map((g) => h("tr", null,
    h("td", null, groupLabel(by, g.key, g.label)), h("td", { class: "num" }, `${g.count}`),
    h("td", { class: "num" }, money(g.amount)), h("td", { class: "num muted" }, total ? pct((toNum(g.amount) / total) * 100) : "—"))));
}

async function loadNotices() {
  // Unread live notices appear at the top of Home until the person taps "Got it".
  const list = (await api.get("/notices").catch(() => [])).filter((n) => !n.read || n.pinned);
  clear($("#notices"), list.slice(0, 5).map((n) => noticeCard(n, {
    onRead: async (x) => { await api.post(`/notices/${x.id}/read`); loadNotices(); },
  })), list.length > 5 ? h("a", { href: "/notices.html" }, `See all ${list.length} notices`) : null);
}

async function loadBirthdays(me) {
  // Next birthdays in the family, each with a one-tap "Add to Google Calendar" (yearly event).
  const data = await api.get("/birthdays").catch(() => null);
  if (!data) return;
  const soon = data.upcoming.slice(0, 5);
  const when = (b) => (b.days_until === 0 ? "🎉 Today!" : b.days_until === 1 ? "Tomorrow" : `in ${b.days_until} days`);
  const noOwn = !me.date_of_birth;
  if (!soon.length && !noOwn) { clear($("#birthdays")); return; }
  clear($("#birthdays"), h("div", { class: "card" }, h("h2", null, "🎂 Birthdays"),
    noOwn ? h("div", { class: "alert info" }, "Your birthday is missing. ", h("a", { href: "/profile.html" }, "Add it in My profile"),
      " so the family gets a reminder.") : null,
    soon.length ? h("ul", { class: "birthday-list" }, soon.map((b) => h("li", { class: `row${b.days_until <= 7 ? " soon" : ""}` },
      h("div", null, h("strong", null, b.name), b.relationship ? h("span", { class: "muted" }, ` (${b.relationship})`) : null, h("div", { class: "muted" }, `${b.birthday} · turns ${b.turning} · ${when(b)}`)),
      h("span", { class: "spacer" }),
      b.wish_whatsapp_url && b.user_pk !== me.id ? h("a", { class: "btn small primary", href: b.wish_whatsapp_url, target: "_blank",
        rel: "noopener noreferrer", "aria-label": `Wish ${b.name} a happy birthday on WhatsApp` }, "💬 Wish on WhatsApp") : null,
      h("a", { class: "btn small", href: b.google_calendar_url, target: "_blank", rel: "noopener noreferrer" },
        "📅 Add to Google Calendar")))) : null,
    data.missing.length ? h("p", { class: "muted" }, `${data.missing.length} ${data.missing.length === 1 ? "person has" : "people have"} no birthday yet — `,
      h("a", { href: "/admin.html#users" }, "add them in Administration"), ".") : null));
}

// Family: one-tap phone call / WhatsApp for every member, the family WhatsApp group and video calls.
// tel: links open the phone's dialler with the number filled in (one tap on Call dials it).
async function loadFamily(me) {
  const f = await api.get("/family").catch(() => null);
  if (!f) return;
  const isAdmin = me.permissions.includes("users.manage");
  const L = f.links;
  const ext = { target: "_blank", rel: "noopener noreferrer" };
  const others = f.members.filter((m) => !m.you);
  const mine = f.members.find((m) => m.you);
  const settings = isAdmin ? familySettings(L) : null;
  clear($("#family"), h("div", { class: "card" },
    h("div", { class: "card-head" }, h("h2", null, "👨‍👩‍👧 Family"),
      settings ? h("button", { class: "btn small ghost", type: "button", onclick: () => { settings.hidden = !settings.hidden; } }, "⚙️ Links") : null),
    h("div", { class: "row", style: { flexWrap: "wrap" } },
      h("button", { class: "btn primary", type: "button", onclick: () => conferenceDialog(f) }, "📞 Start a conference call"),
      h("a", { class: "btn", href: L.video_call_url, ...ext }, "🎥 Family video room"),
      h("a", { class: "btn", href: L.meet_url || L.new_meet_url, ...ext }, L.meet_url ? "📹 Family Google Meet" : "📹 New Google Meet"),
      L.whatsapp_group_url ? h("a", { class: "btn", href: L.whatsapp_group_url, ...ext }, "💬 Family WhatsApp group") : null),
    h("p", { class: "muted", style: { margin: ".4rem 0" } }, "The video call link is private to your family and always the same; share it only with family."),
    mine && !mine.has_phone ? h("div", { class: "alert info" }, "Add your mobile number in ", h("a", { href: "/profile.html" }, "My profile"),
      " so the family can call or WhatsApp you.") : null,
    others.length ? h("ul", { class: "birthday-list" }, others.map((m) => h("li", { class: "row" },
      h("div", null, h("strong", null, m.name), m.relationship ? h("span", { class: "muted" }, ` (${m.relationship})`) : null,
        h("div", { class: "muted" }, m.phone || (m.whatsapp ? "" : "No number yet")),
        m.whatsapp && m.whatsapp !== m.phone ? h("div", { class: "muted" }, `WhatsApp: ${m.whatsapp}`) : null),
      h("span", { class: "spacer" }),
      m.tel_url ? h("a", { class: "btn small primary", href: m.tel_url, "aria-label": `Call ${m.name}` }, "📞 Call") : null,
      m.whatsapp_url ? h("a", { class: "btn small", href: m.whatsapp_url, ...ext, "aria-label": `WhatsApp ${m.name}` }, "💬 WhatsApp") : null))) : null,
    others.some((m) => m.tel_url) ? h("p", { class: "muted", style: { fontSize: ".9rem" } },
      "On a phone, Call opens the dialler with the number ready. On a laptop it works through Windows Phone Link (or iPhone/FaceTime on a Mac) linked to your mobile.") : null,
    f.missing_phone && f.missing_phone.length ? h("p", { class: "muted" }, `No number yet for ${f.missing_phone.join(", ")} — add it in `,
      h("a", { href: "/admin.html#users" }, "Administration"), " (Manage).") : null,
    settings));
}

// One WhatsApp button per invited person: it opens their chat with the invite already typed, so it is
// just "Send" (WhatsApp never lets a website send by itself). Tapped buttons are ticked off.
function invitesOnWhatsApp(invites) {
  const reachable = (invites || []).filter((i) => i.whatsapp_url);
  const missing = (invites || []).filter((i) => !i.whatsapp_url);
  if (!reachable.length && !missing.length) return null;
  return h("div", { class: "stack" },
    reachable.length ? h("p", null, "To reach them faster, send the link on WhatsApp. Each button opens that person's chat with the message ready — just tap Send:") : null,
    reachable.length ? h("ul", { class: "birthday-list" }, reachable.map((i) => {
      const done = h("span", { class: "muted", hidden: true }, "✓ Opened");
      const btn = h("a", { class: "btn small primary", href: i.whatsapp_url, target: "_blank", rel: "noopener noreferrer",
        "aria-label": `Send the call link to ${i.name} on WhatsApp`,
        onclick: () => { done.hidden = false; btn.classList.remove("primary"); } }, `💬 Send to ${i.name}`);
      return h("li", { class: "row" }, btn, done);
    })) : null,
    missing.length ? h("p", { class: "muted" }, `No WhatsApp number for ${missing.map((i) => i.name).join(", ")} — they still get the in-app notification.`) : null);
}

// Conference call: everyone is ticked by default; untick anyone, choose video or voice, and start.
// The chosen members get an in-app notification with the join link; it can also be shared on WhatsApp.
function conferenceDialog(f) {
  const others = f.members.filter((m) => !m.you);
  const boxes = others.map((m) => ({ m, box: h("input", { type: "checkbox", checked: true }) }));
  const voice = h("input", { type: "checkbox" });
  const methods = [["app", "📞 App call (video or voice, free, no account)"],
    ...(f.links.whatsapp_group_url ? [["whatsapp", "💬 WhatsApp group call"]] : []),
    ...(f.links.meet_url ? [["meet", "📹 Google Meet"]] : [])];
  const how = select("method", methods, "app", { "aria-label": "Call with" });
  const all = (v) => boxes.forEach((b) => { b.box.checked = v; });
  dialog({
    title: "Conference call",
    body: h("div", { class: "stack" },
      h("p", { class: "muted" }, "Everyone is added. Untick anyone you do not want to call."),
      h("div", { class: "row" }, h("button", { class: "btn small ghost", type: "button", onclick: () => all(true) }, "Select all"),
        h("button", { class: "btn small ghost", type: "button", onclick: () => all(false) }, "Clear")),
      others.length ? boxes.map(({ m, box }) => h("label", { class: "check" }, box, m.name, m.relationship ? ` (${m.relationship})` : ""))
        : h("p", { class: "muted" }, "No one else in the family yet."),
      field("Call with", how, methods.length < 3 ? "WhatsApp group and Google Meet appear here once an admin saves their links (Family → ⚙️ Links)." : ""),
      h("label", { class: "check" }, voice, "Voice only (cameras off at the start)")),
    actions: [{ label: "Cancel" }, { label: "Start call", kind: "primary", handler: async () => {
      const ids = boxes.filter((b) => b.box.checked).map((b) => b.m.id);
      if (!ids.length) { toast("Choose at least one person.", "error"); return false; }
      try {
        const r = await api.post("/family/conference", { member_ids: ids, audio_only: voice.checked, method: how.value });
        window.open(r.url, "_blank", "noopener");
        const waGroup = f.links.whatsapp_group_url;
        dialog({
          title: "Call started",
          body: h("div", { class: "stack" },
            h("p", null, `${r.invited.join(", ")} ${r.invited.length === 1 ? "has" : "have"} been notified in the app.`),
            r.method === "whatsapp" ? h("p", null, "In the WhatsApp group, tap the 📞 or 📹 button to start the group call.") : null,
            invitesOnWhatsApp(r.invites)),
          actions: [
            { label: "💬 Send to someone else", handler: () => { window.open(`https://wa.me/?text=${encodeURIComponent(r.share_text)}`, "_blank", "noopener"); return false; } },
            waGroup ? { label: "Open family group", handler: () => { window.open(waGroup, "_blank", "noopener"); return false; } } : null,
            { label: "Join the call", kind: "primary", handler: () => { window.open(r.url, "_blank", "noopener"); } },
          ].filter(Boolean),
        });
      } catch (err) { toast(errorText(err), "error"); return false; }
    } }],
  });
}

// Admins: the family WhatsApp group invite link, a fixed Google Meet link, and a new video-call link if needed.
function familySettings(L) {
  const wa = h("input", { type: "url", value: L.whatsapp_group_url || "", placeholder: "https://chat.whatsapp.com/…", "aria-label": "WhatsApp group invite link" });
  const meet = h("input", { type: "url", value: L.meet_url || "", placeholder: "https://meet.google.com/abc-defg-hij", "aria-label": "Google Meet link" });
  const save = (body, msg) => async (e) => {
    const btn = e.currentTarget; btn.disabled = true;
    try { await api.put("/family/links", body()); toast(msg, "success"); loadFamily(await api.get("/auth/me")); } catch (err) { toast(errorText(err), "error"); } finally { btn.disabled = false; }
  };
  return h("div", { class: "stack", hidden: true, style: { marginTop: ".8rem" } },
    h("label", null, "Family WhatsApp group invite link (WhatsApp → group → Invite via link → Copy)"), wa,
    h("label", null, "Fixed Google Meet link (optional; otherwise each call opens a new Meet)"), meet,
    h("div", { class: "row" },
      h("button", { class: "btn primary", type: "button", onclick: save(() => ({ whatsapp_group_url: wa.value.trim(), meet_url: meet.value.trim() }), "Links saved.") }, "Save links"),
      h("button", { class: "btn ghost", type: "button", onclick: save(() => ({ new_video_room: true }), "New video-call link made. The old one no longer belongs to the family.") }, "New video-call link")));
}

async function main() {
  const me = await initShell();
  const [months, categories] = await Promise.all([api.get("/analytics/months"), api.get("/categories")]);
  cats = categories;
  const monthSel = select("period", [["", "This month"], ...months.map((m) => [`${m.year}-${m.month}`, m.label])], "");
  const catSel = select("category", [["", "All categories"], ...cats.map((c) => [c.id, `${c.icon} ${c.name}`])], "");
  monthSel.addEventListener("change", () => {
    const [y, m] = monthSel.value.split("-");
    state.year = y ? +y : null; state.month = m ? +m : null;
    load();
  });
  catSel.addEventListener("change", () => { state.category_id = catSel.value; load(); });
  const groupSel = select("group_by", GROUP_BY, state.group_by, { id: "g", style: "max-width:16rem" });
  groupSel.addEventListener("change", () => {
    state.group_by = groupSel.value;
    try { localStorage.setItem(GROUP_KEY, state.group_by); } catch { /* not saved; fine */ }
    load();
  });

  const chart = (id, title, cls = "") => h("div", { class: "card", id: id + "Card" }, h("h2", null, title),
    h("div", { class: `chart-box ${cls}` }, h("canvas", { id, role: "img", "aria-label": title })));

  clear($("main"),
    h("div", { class: "page-head" }, h("h1", null, `Namaste, ${me.full_name.split(" ")[0]} 🙏`),
      h("a", { class: "btn primary big", href: "/add-expense.html" }, "➕ Add expense")),
    h("div", { id: "notices" }),
    h("div", { id: "birthdays" }),
    h("div", { id: "family" }),
    h("div", { id: "cards", class: "grid cols-3" }),
    h("div", { class: "card no-print", style: { marginTop: "1rem" } },
      h("div", { class: "row" }, h("label", { class: "sr-only", for: "p" }, "Period"), Object.assign(monthSel, { id: "p", style: "max-width:14rem" }),
        h("label", { class: "sr-only", for: "c" }, "Category"), Object.assign(catSel, { id: "c", style: "max-width:16rem" })),
      h("p", { id: "selection", class: "muted", style: { margin: ".6rem 0 0" } })),
    h("div", { id: "noData", class: "alert info", hidden: true }, "No expenses for this selection yet. ",
      h("a", { href: "/add-expense.html" }, "Add your first expense")),
    h("div", { class: "card", id: "groupCard" },
      h("div", { class: "card-head" }, h("h2", null, "Spending grouped by"),
        h("label", { class: "sr-only", for: "g" }, "Group by"), groupSel),
      h("p", { id: "groupNote", class: "muted" }),
      h("p", { id: "groupEmpty", class: "muted", hidden: true }, "Nothing spent in this period."),
      h("div", { class: "chart-box" }, h("canvas", { id: "groupChart", role: "img", "aria-label": "Spending by group" })),
      h("details", null, h("summary", { style: { cursor: "pointer", fontWeight: 600 } }, "Show as a table"),
        h("div", { class: "table-wrap" }, h("table", null,
          h("thead", null, h("tr", null, h("th", null, "Group"), h("th", { class: "num" }, "Entries"), h("th", { class: "num" }, "Spent"), h("th", { class: "num" }, "Share"))),
          h("tbody", { id: "groupTable" }))))),
    h("div", { class: "grid cols-2" },
      h("div", { class: "card" }, h("h2", null, "Where the money went"), h("div", { class: "chart-box" }, h("canvas", { id: "catChart", role: "img", "aria-label": "Spending by category" })),
        h("ul", { id: "catList", class: "muted" })),
      chart("monthChart", "Last 12 months")),
    h("div", { class: "grid cols-2" }, chart("dailyChart", "Day by day"), chart("compareChart", "Top categories, last 6 months")),
    h("div", { class: "grid cols-2" }, chart("memberChart", "Who paid"), chart("methodChart", "How it was paid")),
    h("div", { class: "card", id: "bvaChartCard" }, h("h2", null, "Budget vs spent (this month)"),
      h("p", { id: "bvaNote", class: "muted" }),
      h("div", { class: "chart-box" }, h("canvas", { id: "bvaChart", role: "img", "aria-label": "Budget versus spent" }))));
  await Promise.all([load(), loadNotices(), loadBirthdays(me), loadFamily(me)]);
  onBroadcast((m) => { if (m.type === "expenses-changed") load(); });
}

run(main);
