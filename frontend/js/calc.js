// Safe calculator for amount fields: "120+45.5*2", "(500-50)/3", "1,250 + 18%".
// A tiny recursive-descent parser — no eval(), no Function().
//   18%  on its own = 0.18 ;  a + b%  = a + a*b/100 ;  a - b% = a - a*b/100 (like a shop calculator)

export function evaluate(input) {
  const src = String(input || "").replace(/[,\s₹]/g, "").replace(/×/g, "*").replace(/÷/g, "/");
  if (!src) return null;
  if (!/^[0-9+\-*/().%]+$/.test(src) || src.length > 120) return null;
  let i = 0;
  const peek = () => src[i];
  const eat = (c) => (src[i] === c ? (i++, true) : false);

  function number() {
    const start = i;
    while (i < src.length && /[0-9.]/.test(src[i])) i++;
    const s = src.slice(start, i);
    if (!s || (s.match(/\./g) || []).length > 1) throw new Error("bad number");
    return parseFloat(s);
  }
  function factor() {
    if (eat("+")) return factor();
    if (eat("-")) return -factor();
    let v;
    if (eat("(")) {
      v = expr();
      if (!eat(")")) throw new Error("missing )");
    } else v = number();
    if (eat("%")) v = { pct: v };
    return v;
  }
  const val = (x) => (typeof x === "object" ? x.pct / 100 : x);
  function term() {
    let v = val(factor());
    for (;;) {
      if (eat("*")) v *= val(factor());
      else if (eat("/")) {
        const d = val(factor());
        if (d === 0) throw new Error("divide by zero");
        v /= d;
      } else return v;
    }
  }
  function expr() {
    let v = term();
    for (;;) {
      const op = peek();
      if (op !== "+" && op !== "-") return v;
      i++;
      const save = i;
      const f = factor();
      if (typeof f === "object" && (peek() === undefined || peek() === ")" || peek() === "+" || peek() === "-")) {
        v = op === "+" ? v + (v * f.pct) / 100 : v - (v * f.pct) / 100;
      } else {
        i = save;
        const t = term();
        v = op === "+" ? v + t : v - t;
      }
    }
  }
  try {
    const out = expr();
    if (i !== src.length || !Number.isFinite(out)) return null;
    return Math.round(out * 100) / 100;
  } catch {
    return null;
  }
}

export function isExpression(input) {
  return /[+\-*/%()]/.test(String(input || "").replace(/^\s*-/, ""));
}
