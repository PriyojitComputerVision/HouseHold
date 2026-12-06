"""Investments: valuation maths, XIRR, model selection with backtests and 95% intervals,
API CRUD, encryption of policy numbers, and record-level ABAC."""

from __future__ import annotations

import math
from datetime import date, timedelta

import numpy as np

from app.core.timeutils import today
from app.ml import investment_forecast as fc


# ------------------------------------------------------------------ pure maths
def test_fixed_deposit_compound_interest_matches_formula():
    start = date(2024, 1, 1)
    t = date(2026, 1, 1)
    h = fc.Holding(id=1, name="FD", type="FD", start_date=start, rate=7.0, compounding="QUARTERLY",
                   flows=[(start, "CONTRIBUTION", 100000.0)])
    value, basis = fc.current_value(h, t)
    expected = 100000 * (1 + 0.07 / 4) ** 8
    assert abs(value - expected) < 1.0 and "7.00%" in basis


def test_xirr_simple_and_degenerate():
    flows = [(date(2025, 1, 1), -1000.0), (date(2026, 1, 1), 1100.0)]
    assert abs(fc.xirr(flows) - 10.0) < 0.1
    assert fc.xirr([(date(2025, 1, 1), -1000.0)]) is None


def test_future_contributions_stop_at_maturity():
    t = date(2026, 12, 6)
    h = fc.Holding(id=1, name="PPF", type="PPF", start_date=date(2020, 4, 5), maturity_date=date(2027, 4, 5),
                   rate=7.1, contribution=12500, contribution_frequency="MONTHLY")
    c = fc.future_contributions(h, t, 24)
    assert c.sum() == 12500 * 4  # Jan..Apr 2027 only


def test_contracted_rate_has_single_path_and_administered_has_band():
    t = today()
    fd = fc.Holding(id=1, name="FD", type="FD", start_date=t - timedelta(days=30), rate=7.0,
                    flows=[(t - timedelta(days=30), "CONTRIBUTION", 50000.0)])
    ppf = fc.Holding(id=2, name="PPF", type="PPF", start_date=t - timedelta(days=30), rate=7.1,
                     flows=[(t - timedelta(days=30), "CONTRIBUTION", 50000.0)])
    out = fc.forecast_portfolio([fd, ppf], t, years=5)
    fd_p = out["holdings"][0]["projection"][-1]
    ppf_p = out["holdings"][1]["projection"][-1]
    assert abs(fd_p["p2_5"] - fd_p["p97_5"]) < 0.01            # contracted: no band
    assert ppf_p["p2_5"] < ppf_p["p50"] < ppf_p["p97_5"]        # ±1 point rate band
    assert out["interval_level"] == 0.95


def _market_history(drift_month: float, months: int = 36, seed: int = 3):
    rng = np.random.default_rng(seed)
    t = today()
    start = fc.add_months(t, -months)
    v = 100000.0
    vals = [(start, v)]
    for k in range(1, months + 1):
        v *= math.exp(drift_month + 0.03 * rng.standard_normal())
        vals.append((fc.add_months(start, k), v))
    return fc.Holding(id=9, name="Index fund", type="MUTUAL_FUND", start_date=start,
                      flows=[(start, "CONTRIBUTION", 100000.0)], valuations=vals)


def test_market_model_backtests_against_baseline_with_ci_and_coverage():
    h = _market_history(0.012)  # ~15% a year
    plan = fc.plan_for(h, today())
    bt = plan.details["backtest"]
    assert bt and bt["periods"] >= 30
    assert bt["model_mae_ci95"][0] <= bt["model_mae"] <= bt["model_mae_ci95"][1]
    assert 70 <= bt["interval_coverage_95"] <= 100
    assert plan.method.startswith("Learned drift") == (bt["winner"] == "learned_drift")
    out = fc.forecast_portfolio([h], today(), years=3)
    p = out["holdings"][0]["projection"][-1]
    assert p["p2_5"] < p["p50"] < p["p97_5"]


def test_no_history_uses_labelled_assumption():
    t = today()
    h = fc.Holding(id=1, name="Shares", type="SHARES", start_date=t, flows=[(t, "CONTRIBUTION", 10000.0)])
    plan = fc.plan_for(h, t)
    assert "long-run assumption" in plan.note and plan.details["weight_on_your_data"] == 0.0


# ------------------------------------------------------------------ API
def _body(**kw):
    t = today()
    base = {"name": "LIC Jeevan Anand", "type": "LIC", "start_date": (t - timedelta(days=400)).isoformat(),
            "maturity_date": (t + timedelta(days=3650)).isoformat(), "reference": "POL-123456789",
            "contribution_amount": "25000.00", "contribution_frequency": "YEARLY", "opening_amount": "25000.00",
            "sum_assured": "500000.00"}
    base.update(kw)
    return base


def test_investment_crud_portfolio_forecast_and_encryption(client):
    admin = client.super_admin()
    r = admin.post("/api/v1/investments", json=_body())
    assert r.status_code == 201, r.text
    inv = r.json()
    assert inv["reference"] == "POL-123456789" and inv["summary"]["contributed"] == 25000.0
    # Stored encrypted, never in plain text.
    async def raw():
        from sqlalchemy import text

        from app.database.session import SessionLocal
        async with SessionLocal() as db:
            return await db.scalar(text("SELECT reference_ciphertext FROM investments WHERE id = :i"), {"i": inv["id"]})
    stored = client.call(raw)
    assert stored.startswith("v1:") and "123456789" not in stored

    t = today()
    for typ, name in (("PPF", "PPF"), ("NPS", "NPS Tier 1"), ("MUTUAL_FUND", "Nifty index SIP"),
                      ("SHARES", "Shares"), ("BONDS", "RBI bond")):
        body = {"name": name, "type": typ, "start_date": (t - timedelta(days=200)).isoformat(),
                "opening_amount": "10000.00"}
        if typ in ("PPF", "BONDS"):
            body["interest_rate"] = "7.1" if typ == "PPF" else "8.05"
        assert admin.post("/api/v1/investments", json=body).status_code == 201
    mf = next(i for i in admin.get("/api/v1/investments").json() if i["type"] == "MUTUAL_FUND")
    assert admin.put(f"/api/v1/investments/{mf['id']}/valuations",
                     json={"as_of": t.isoformat(), "value": "11500.00"}).status_code == 200
    r = admin.post(f"/api/v1/investments/{mf['id']}/transactions",
                   json={"txn_date": t.isoformat(), "kind": "CONTRIBUTION", "amount": "5000.00"})
    assert r.status_code == 201 and r.json()["summary"]["contributed"] == 15000.0
    assert admin.post(f"/api/v1/investments/{mf['id']}/transactions",
                      json={"txn_date": (t + timedelta(days=5)).isoformat(), "kind": "CONTRIBUTION", "amount": "1"}).status_code == 422

    pf = admin.get("/api/v1/investments/portfolio").json()
    assert pf["count"] == 6 and pf["current_value"] > 0 and {b["type"] for b in pf["by_type"]} >= {"LIC", "PPF", "NPS"}
    assert any(u["kind"] == "contribution" or u["kind"] == "maturity" for u in pf["upcoming"]) or pf["upcoming"] == []
    f = admin.get("/api/v1/investments/forecast", params={"years": 5}).json()
    assert f["interval_level"] == 0.95 and len(f["portfolio"]) == 6
    last = f["portfolio"][-1]
    assert last["p2_5"] <= last["p50"] <= last["p97_5"]
    assert {h["method"] for h in f["holdings"]}  # each holding explains its method

    assert admin.delete(f"/api/v1/investments/{inv['id']}").status_code == 200
    assert admin.get(f"/api/v1/investments/{inv['id']}").status_code == 404


def test_investment_record_level_abac(client):
    admin = client.super_admin()
    alice = client.make_user(admin, "inv_alice")
    bob = client.make_user(admin, "inv_bob")
    inv = alice.post("/api/v1/investments", json=_body(name="Alice PPF", type="PPF", interest_rate="7.1")).json()
    assert inv["can_edit"] is True
    # Same household can see, but only the owner (or investments.manage) can change it.
    assert bob.get(f"/api/v1/investments/{inv['id']}").json()["can_edit"] is False
    assert bob.patch(f"/api/v1/investments/{inv['id']}", json={"name": "x"}).status_code == 403
    assert bob.put(f"/api/v1/investments/{inv['id']}/valuations", json={"as_of": today().isoformat(), "value": "1"}).status_code == 403
    assert admin.patch(f"/api/v1/investments/{inv['id']}", json={"notes": "checked"}).status_code == 200
    # Another household cannot even see it.
    hh2 = admin.post("/api/v1/households", json={"name": "Elsewhere"}).json()["id"]
    outsider = client.make_user(admin, "inv_out", household_id=hh2)
    assert outsider.get(f"/api/v1/investments/{inv['id']}").status_code == 404
    assert outsider.get("/api/v1/investments").json() == []
    # Admins are notified when an investment is added.
    assert any(n["type"] == "investment.added" for n in admin.get("/api/v1/notifications").json()["items"])


def test_unknown_rate_uses_typical_rate_as_labelled_assumption():
    t = today()
    lic = fc.Holding(id=1, name="LIC", type="LIC", start_date=t - timedelta(days=400),
                     flows=[(t - timedelta(days=400), "CONTRIBUTION", 20000.0)])
    ppf = fc.Holding(id=2, name="PPF", type="PPF", start_date=t - timedelta(days=400),
                     flows=[(t - timedelta(days=400), "CONTRIBUTION", 50000.0)])
    for h, rate in ((lic, 5.0), (ppf, 7.1)):
        assert fc.rate_assumed(h) and fc.effective_rate(h) == rate
        plan = fc.plan_for(h, t)
        assert "assumed" in plan.method.lower() and plan.rate_lo < plan.g_m < plan.rate_hi
        assert "assumed" in fc.current_value(h, t)[1]
    # A known rate or a maturity amount means nothing is assumed.
    assert not fc.rate_assumed(fc.Holding(id=3, name="FD", type="FD", start_date=t, rate=7.5))
    assert not fc.rate_assumed(fc.Holding(id=4, name="LIC", type="LIC", start_date=t, maturity_date=t + timedelta(days=3650),
                                          expected_maturity_value=500000.0))


def test_past_payments_without_typing_each_one(client):
    from app.services.investment_service import past_schedule

    admin = client.super_admin()
    t = today()
    start = fc.add_months(t, -12)
    assert len(past_schedule(start, "MONTHLY", t, None)) == 13
    assert len(past_schedule(start, "QUARTERLY", t, None)) == 5
    assert len(past_schedule(start, "YEARLY", t, None)) == 2
    base = {"type": "MUTUAL_FUND", "start_date": start.isoformat(), "contribution_amount": "5000",
            "contribution_frequency": "MONTHLY"}
    # 1) Total so far, spread over the 13 monthly payment dates; the sum is exact.
    r = admin.post("/api/v1/investments", json={**base, "name": "SIP A", "invested_so_far": "64999.99"})
    assert r.status_code == 201, r.text
    s = r.json()["summary"]
    assert s["contributed"] == 64999.99
    # 2) Regular payment filled in for every past due date.
    r = admin.post("/api/v1/investments", json={**base, "name": "SIP B", "paid_regularly_since_start": True})
    assert r.status_code == 201 and r.json()["summary"]["contributed"] == 65000.0
    # 3) Yearly LIC premium, rate unknown: still works, with the assumption explained.
    r = admin.post("/api/v1/investments", json={"name": "LIC Jeevan", "type": "LIC", "start_date": fc.add_months(t, -36).isoformat(),
                                                "contribution_amount": "24000", "contribution_frequency": "YEARLY",
                                                "paid_regularly_since_start": True})
    assert r.status_code == 201 and r.json()["summary"]["contributed"] == 96000.0
    # Both a total and regular payments would double count.
    r = admin.post("/api/v1/investments", json={**base, "name": "Bad", "invested_so_far": "1000",
                                                "paid_regularly_since_start": True})
    assert r.status_code == 422
    r = admin.post("/api/v1/investments", json={"name": "Bad2", "type": "PPF", "start_date": start.isoformat(),
                                                "paid_regularly_since_start": True})
    assert r.status_code == 422


def test_forecast_until_age_needs_date_of_birth(client):
    admin = client.super_admin()
    t = today()
    admin.post("/api/v1/investments", json={"name": "PPF", "type": "PPF", "start_date": t.isoformat(), "opening_amount": "100000"})
    r = admin.get("/api/v1/investments/forecast", params={"until_age": 60})
    assert r.status_code == 422 and r.json()["error"]["code"] == "DATE_OF_BIRTH_MISSING"
    dob = date(t.year - 35, 1, 1) if (t.month, t.day) != (1, 1) else date(t.year - 35, 1, 2)
    admin.patch("/api/v1/auth/me", json={"date_of_birth": dob.isoformat()})
    f = admin.get("/api/v1/investments/forecast", params={"until_age": 60}).json()
    assert f["age"]["until_age"] == 60 and f["age"]["current_age"] in (34, 35)
    assert f["years"] == f["age"]["years"] and 24 <= f["years"] <= 26
    assert admin.get("/api/v1/investments/forecast", params={"until_age": 20}).status_code == 422


def test_fix_a_wrong_start_date_and_correct_or_clear_entries(client):
    admin = client.super_admin()
    t = today()
    r = admin.post("/api/v1/investments", json={"name": "LIC", "type": "LIC", "start_date": fc.add_months(t, -24).isoformat(),
                                                "contribution_amount": "24000", "contribution_frequency": "YEARLY",
                                                "paid_regularly_since_start": True})
    inv = r.json()
    assert inv["summary"]["contributed"] == 72000.0
    url = f"/api/v1/investments/{inv['id']}"
    # A plain edit keeps the payments; "redo" works them out again from the corrected start date.
    new_start = fc.add_months(t, -36).isoformat()
    assert admin.patch(url, json={"start_date": new_start}).json()["summary"]["contributed"] == 72000.0
    r = admin.patch(url, json={"start_date": new_start, "rebuild_history": True, "paid_regularly_since_start": True})
    assert r.status_code == 200 and r.json()["summary"]["contributed"] == 96000.0
    assert min(x["date"] for x in r.json()["transactions"]) == new_start
    r = admin.patch(url, json={"rebuild_history": True, "invested_so_far": "50000"})
    assert r.json()["summary"]["contributed"] == 50000.0
    # One entry corrected: date and amount. Dates before the start or in the future are refused.
    tx = admin.get(url).json()["transactions"][0]
    r = admin.patch(f"/api/v1/investments/transactions/{tx['id']}", json={"txn_date": new_start, "amount": "1000"})
    assert r.status_code == 200 and any(x["id"] == tx["id"] and x["date"] == new_start for x in r.json()["transactions"])
    early = fc.add_months(t, -48).isoformat()
    assert admin.patch(f"/api/v1/investments/transactions/{tx['id']}", json={"txn_date": early}).status_code == 422
    # Others in the household cannot change it.
    member = client.make_user(admin, "invmember")
    assert member.patch(f"/api/v1/investments/transactions/{tx['id']}", json={"amount": "1"}).status_code == 403
    assert member.delete(f"{url}/transactions").status_code == 403
    # Clear every entry; the investment stays.
    r = admin.delete(f"{url}/transactions")
    assert r.status_code == 200 and r.json()["removed"] == 4
    assert admin.get(url).json()["transactions"] == []


def test_admin_assumptions_and_inflation_adjusted_forecast(client):
    admin = client.super_admin()
    member = client.make_user(admin, "assumember")
    t = today()
    r = admin.post("/api/v1/investments", json={"name": "NPS", "type": "NPS", "start_date": fc.add_months(t, -12).isoformat(),
                                                "opening_amount": "100000"})
    assert r.status_code == 201, r.text
    # Only admins see or change the assumptions; estimates are given for NPS and mutual funds.
    assert member.get("/api/v1/investments/assumptions").status_code == 403
    assert member.put("/api/v1/investments/assumptions", json={"inflation_pct": "3"}).status_code == 403
    a = admin.get("/api/v1/investments/assumptions").json()
    rates = {x["type"]: x for x in a["rates"]}
    assert a["inflation_pct"] == 6.0 and rates["NPS"]["default_pct"] > 0 and rates["MUTUAL_FUND"]["default_pct"] > 0
    before = admin.get("/api/v1/investments/forecast", params={"years": 10}).json()
    a = admin.put("/api/v1/investments/assumptions", json={"inflation_pct": "5", "rates": {"NPS": "12"}}).json()
    assert a["inflation_pct"] == 5.0 and {x["type"]: x for x in a["rates"]}["NPS"]["pct"] == 12.0
    after = admin.get("/api/v1/investments/forecast", params={"years": 10}).json()
    assert after["portfolio"][-1]["p50"] > before["portfolio"][-1]["p50"]  # higher expected return
    last = after["portfolio"][-1]
    assert after["inflation"]["pct"] == 5.0
    assert abs(last["p50_real"] - last["p50"] / 1.05 ** 10) < 1
    # Members get the plain forecast without the inflation-adjusted figures.
    m = member.get("/api/v1/investments/forecast", params={"years": 10}).json()
    assert m["inflation"] is None and "p50_real" not in m["portfolio"][-1]
    assert admin.put("/api/v1/investments/assumptions", json={"inflation_pct": "99"}).status_code == 422
    a = admin.put("/api/v1/investments/assumptions", json={"reset_inflation": True, "rates": {"NPS": None}}).json()
    assert a["inflation_pct"] == 6.0 and not {x["type"]: x for x in a["rates"]}["NPS"]["custom"]
