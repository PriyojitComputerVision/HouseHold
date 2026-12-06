// Front-end unit tests (Node built-in runner, no dependencies): cd frontend && npm test
import assert from "node:assert/strict";
import test from "node:test";

import { evaluate, isExpression } from "../js/calc.js";
import { addMonths, signedPct, sumMoney, toNum } from "../js/ui.js";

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
