// Front-end unit tests (Node built-in runner, no dependencies): cd frontend && npm test
import assert from "node:assert/strict";
import test from "node:test";

import { evaluate, isExpression } from "../js/calc.js";
import { addDaysIso, addMonths, groupKeyOf, groupLabel, signedPct, sumMoney, toNum, weekStart } from "../js/ui.js";

test("calculator: plain numbers, sums and precedence", () => {
  assert.equal(evaluate("120"), 120);
  assert.equal(evaluate("120+45.5*2"), 211);
  assert.equal(evaluate("(500-50)/3"), 150);
  assert.equal(evaluate("1,250 + 18"), 1268);
  assert.equal(evaluate("₹ 99.999"), 100);
});

test("calculator: shop-style percentages", () => {
  assert.equal(evaluate("500-10%"), 450);
  assert.equal(evaluate("1000+18%"), 1180);
  assert.equal(evaluate("18%"), 0.18);
  assert.equal(evaluate("200*10%"), 20);
});

test("calculator: rejects anything that is not arithmetic (no eval)", () => {
  for (const bad of ["alert(1)", "1/0", "2**3", "1..2", "(1+2", "", "constructor", "1e5"]) {
    assert.equal(evaluate(bad), null, bad);
  }
  assert.equal(isExpression("-5"), false);
  assert.equal(isExpression("5+5"), true);
});

test("money helpers add in paise without floating-point drift", () => {
  assert.equal(sumMoney(["0.10", "0.20", "0.30"]), 0.6);
  assert.equal(sumMoney(["1234.56", null, "", "0.44"]), 1235);
  assert.equal(toNum("abc"), null);
  assert.equal(signedPct(12.345), "▲ +12.3%");
  assert.deepEqual(addMonths(2026, 12, 1), [2027, 1]);
  assert.deepEqual(addMonths(2026, 1, -1), [2025, 12]);
});

test("expense groups: ISO weeks start on Monday, months on the 1st", () => {
  assert.equal(weekStart("2026-11-02"), "2026-11-02"); // Monday
  assert.equal(weekStart("2026-11-08"), "2026-11-02"); // Sunday
  assert.equal(weekStart("2026-12-01"), "2026-11-30"); // crosses a month
  assert.equal(weekStart("2027-01-01"), "2026-12-28"); // crosses a year
  const row = { expense_date: "2026-11-04", paid_by_id: 7 };
  assert.equal(groupKeyOf(row, "date"), "2026-11-04");
  assert.equal(groupKeyOf(row, "week"), "2026-11-02");
  assert.equal(groupKeyOf(row, "month"), "2026-11-01");
  assert.equal(groupKeyOf(row, "year"), "2026-01-01");
  assert.equal(groupKeyOf(row, "contributor"), "7");
  assert.equal(groupKeyOf({ expense_date: "2026-11-04", paid_by_id: null }, "contributor"), "");
});

test("expense groups: labels for headers and chart axes", () => {
  assert.equal(addDaysIso("2026-11-30", 6), "2026-12-06");
  assert.equal(addDaysIso("2026-12-28", 6), "2027-01-03");
  assert.equal(groupLabel("month", "2026-11-01"), "📅 November 2026");
  assert.equal(groupLabel("month", "2026-11-01", null, true), "Nov 2026");
  assert.equal(groupLabel("year", "2026-01-01"), "📆 2026");
  assert.equal(groupLabel("year", "2026-01-01", null, true), "2026");
  assert.equal(groupLabel("contributor", 7, "Papa"), "👤 Papa");
  assert.equal(groupLabel("contributor", "", null, true), "Unassigned");
  assert.match(groupLabel("week", "2026-11-30"), /^🗓 Week .+2026 – .+2026$/);
  assert.ok(groupLabel("week", "2026-11-30", null, true).includes("–"));
});
