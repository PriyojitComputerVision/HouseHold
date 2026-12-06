"""Expenses, notifications, budgets, recurring, receipts, analytics and reports."""

from __future__ import annotations

from datetime import date, timedelta

from app.core.timeutils import today


def _cat(api, name="Groceries"):
    return next(c["id"] for c in api.get("/api/v1/categories").json() if c["name"] == name)


def test_expense_crud_and_money_precision(client):
    admin = client.super_admin()
    cat = _cat(admin)
    r = admin.post("/api/v1/expenses", json={"description": "  Rice  bag ", "amount": "1234.56",
                                             "expense_date": today().isoformat(), "category_id": cat,
                                             "payment_method": "UPI", "tags": ["monthly", "Monthly", "staples"]})
    assert r.status_code == 201, r.text
    e = r.json()
    assert e["amount"] == "1234.56" and e["description"] == "Rice bag" and e["tags"] == ["monthly", "staples"]
    assert e["code"].startswith("EXP-")
    assert admin.get(f"/api/v1/expenses/{e['id']}").json()["amount"] == "1234.56"
    r = admin.patch(f"/api/v1/expenses/{e['id']}", json={"amount": "0.10", "description": "Rice"})
    assert r.json()["amount"] == "0.10"
    lst = admin.get("/api/v1/expenses", params={"search": "rice"}).json()
    assert lst["total"] == 1 and lst["total_amount"] == "0.10"
    assert admin.delete(f"/api/v1/expenses/{e['id']}").status_code == 200
    assert admin.get(f"/api/v1/expenses/{e['id']}").status_code == 404
    assert admin.get("/api/v1/expenses").json()["total"] == 0


def test_invalid_amounts_and_category_validation(client):
    admin = client.super_admin()
    cat = _cat(admin)
    base = {"description": "x", "expense_date": today().isoformat(), "category_id": cat}
    for amount in ("0", "-5", "abc", "1.234", "1000000000"):
        assert admin.post("/api/v1/expenses", json={**base, "amount": amount}).status_code == 422, amount
    assert admin.post("/api/v1/expenses", json={**base, "amount": "10", "category_id": 99999}).status_code == 422


def test_duplicate_warning_and_override(client):
    admin = client.super_admin()
    body = {"description": "Electricity bill", "amount": "1500.00", "expense_date": today().isoformat(),
            "category_id": _cat(admin, "Electricity")}
    assert admin.post("/api/v1/expenses", json=body).status_code == 201
    r = admin.post("/api/v1/expenses", json=body)
    assert r.status_code == 409 and r.json()["error"]["code"] == "DUPLICATE_WARNING"
    assert r.json()["error"]["details"][0]["amount"] == "1500.00"
    assert admin.post("/api/v1/expenses", json={**body, "allow_duplicate": True}).status_code == 201


def test_admins_notified_when_member_adds_expense(client):
    admin = client.super_admin()
    member = client.make_user(admin, "papa")
    member.post("/api/v1/expenses", json={"description": "Vegetables", "amount": "250.00",
                                          "expense_date": today().isoformat(), "category_id": _cat(member)})
    notes = admin.get("/api/v1/notifications").json()
    added = [n for n in notes["items"] if n["type"] == "expense.added"]
    assert added and "Vegetables" in added[0]["title"] and "₹250.00" in added[0]["title"]
    assert notes["unread"] >= 1
    assert admin.post("/api/v1/notifications/read", json={}).json()["unread"] == 0
    # The member who added it is not notified about their own expense.
    assert not [n for n in member.get("/api/v1/notifications").json()["items"] if n["type"] == "expense.added"]


def test_budgets_alerts_percent_adjust_and_carry_forward(client):
    admin = client.super_admin()
    t = today()
    assert admin.put("/api/v1/budgets", json={"year": t.year, "month": t.month, "amount": "1000.00"}).status_code == 200
    admin.post("/api/v1/expenses", json={"description": "Big shop", "amount": "900.00", "expense_date": t.isoformat(),
                                         "category_id": _cat(admin)})
    st = admin.get("/api/v1/budgets").json()["overall"]
    assert st["spent"] == "900.00" and st["remaining"] == "100.00" and st["utilization_pct"] == 90.0
    assert st["crossed_thresholds"] == [70, 85] and st["level"] == "danger"
    assert any(n["type"] == "budget.alert" for n in admin.get("/api/v1/notifications").json()["items"])
    # +10% / -50%
    admin.post("/api/v1/budgets/adjust", json={"year": t.year, "month": t.month, "percent": "10", "all_scopes": True})
    assert admin.get("/api/v1/budgets").json()["overall"]["budget"] == "1100.00"
    admin.post("/api/v1/budgets/adjust", json={"year": t.year, "month": t.month, "percent": "-50", "all_scopes": True})
    assert admin.get("/api/v1/budgets").json()["overall"]["budget"] == "550.00"
    # Budgets carry forward into future months automatically.
    ny, nm = (t.year + (t.month // 12), t.month % 12 + 1)
    nxt = admin.get("/api/v1/budgets", params={"year": ny, "month": nm}).json()["overall"]
    assert nxt["budget"] == "550.00" and nxt["inherited_from"]


def test_recurring_generation_has_no_duplicates(client):
    admin = client.super_admin()
    start = today() - timedelta(days=60)
    r = admin.post("/api/v1/recurring-expenses", json={"description": "Maid salary", "amount": "3000.00",
                                                        "category_id": _cat(admin, "Domestic help"),
                                                        "frequency": "MONTHLY", "start_date": start.isoformat()})
    assert r.status_code == 201, r.text
    first = admin.post("/api/v1/recurring-expenses/generate").json()["created"]
    assert first in (2, 3)
    assert admin.post("/api/v1/recurring-expenses/generate").json()["created"] == 0
    items = admin.get("/api/v1/expenses", params={"search": "Maid"}).json()
    assert items["total"] == first and all(i["is_recurring"] for i in items["items"])
    assert admin.get("/api/v1/recurring-expenses/upcoming").json()[0]["description"] == "Maid salary"


def test_receipts_private_validated_and_household_scoped(client):
    admin = client.super_admin()
    e = admin.post("/api/v1/expenses", json={"description": "Medicine", "amount": "300", "category_id":
                                             _cat(admin, "Healthcare"), "expense_date": today().isoformat()}).json()
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 100
    csrf = {"X-CSRF-Token": admin.client.cookies.get("hc_csrf")}
    r = admin.client.post(f"/api/v1/expenses/{e['id']}/receipts", files={"file": ("bill.png", png, "image/png")},
                          headers=csrf)
    assert r.status_code == 201, r.text
    rid = r.json()["id"]
    got = admin.get(f"/api/v1/receipts/{rid}")
    assert got.status_code == 200 and got.content == png and got.headers["cache-control"].startswith("private")
    fake = admin.client.post(f"/api/v1/expenses/{e['id']}/receipts", files={"file": ("x.pdf", b"MZ evil", "application/pdf")},
                             headers=csrf)
    assert fake.status_code == 422
    assert client.browser().get(f"/api/v1/receipts/{rid}").status_code == 401
    hh2 = admin.post("/api/v1/households", json={"name": "Other"}).json()["id"]
    outsider = client.make_user(admin, "outsider2", household_id=hh2)
    assert outsider.get(f"/api/v1/receipts/{rid}").status_code == 404


def test_monthly_view_totals_and_dashboard_math(client):
    admin = client.super_admin()
    t = today()
    d1 = date(t.year, t.month, 1)
    g, f = _cat(admin), _cat(admin, "Fuel")
    for desc, amt, cat in (("A", "100.50", g), ("B", "200.25", g), ("C", "300.00", f)):
        admin.post("/api/v1/expenses", json={"description": desc, "amount": amt, "expense_date": d1.isoformat(),
                                             "category_id": cat, "allow_duplicate": True})
    m = admin.get("/api/v1/analytics/monthly", params={"year": t.year, "month": t.month}).json()
    assert m["total"] == "600.75" and m["count"] == 3
    assert sum(float(w["amount"]) for w in m["weekly"]) == 600.75
    cats = {c["label"]: c for c in m["by_category"]}
    assert cats["Groceries"]["amount"] == "300.75" and cats["Groceries"]["pct"] == 50.1
    assert m["stats"]["average"] == "200.25" and m["stats"]["median"] == "200.25" and m["stats"]["max"] == "300.00"
    dash = admin.get("/api/v1/analytics/dashboard").json()
    assert dash["cards"]["month_total"] == "600.75" and dash["cards"]["transaction_count"] == 3
    assert dash["cards"]["top_category"]["name"] == "Groceries"
    filtered = admin.get("/api/v1/analytics/dashboard", params={"category_id": f}).json()
    assert filtered["selection"]["total"] == "300.00"


def test_reports_csv_xlsx_pdf_and_scope(client):
    admin = client.super_admin()
    member = client.make_user(admin, "reporter")
    t = today()
    admin.post("/api/v1/expenses", json={"description": "=cmd|' /C calc'!A0", "amount": "10", "category_id": _cat(admin),
                                         "expense_date": t.isoformat()})
    member.post("/api/v1/expenses", json={"description": "Mine", "amount": "20", "category_id": _cat(member),
                                          "expense_date": t.isoformat()})
    csv_r = admin.get("/api/v1/reports", params={"type": "monthly", "format": "csv", "scope": "household"})
    assert csv_r.status_code == 200 and "'=cmd" in csv_r.content.decode("utf-8-sig")  # formula injection neutralised
    x = admin.get("/api/v1/reports", params={"type": "annual", "format": "xlsx", "scope": "household"})
    assert x.status_code == 200 and x.content[:2] == b"PK"
    p = admin.get("/api/v1/reports", params={"type": "category", "format": "pdf", "scope": "household"})
    assert p.status_code == 200 and p.content[:5] == b"%PDF-"
    # Members get their own expenses; household-wide needs reports.manage.
    own = member.get("/api/v1/reports", params={"type": "monthly", "format": "json"}).json()
    assert [r[2] for r in own["rows"]] == ["Mine"]
    assert member.get("/api/v1/reports", params={"scope": "household"}).status_code == 403
    for typ in ("budget", "forecast", "member"):
        assert admin.get("/api/v1/reports", params={"type": typ, "format": "pdf", "scope": "household"}).status_code == 200


def test_bulk_import_csv(client):
    admin = client.super_admin()
    csv_text = ("date,description,amount,category,payment_method,paid_by\n"
                "01-11-2026,Milk,60,Groceries,UPI,superadmin\n"
                "2026-11-02,Petrol,1500.50,Fuel,CASH,\n"
                "2026-11-03,Bad,abc,Groceries,,\n"
                "2026-11-04,Unknown cat,10,Nope,,\n"
                "01-11-2026,Milk,60,Groceries,UPI,superadmin\n")
    r = admin.client.post("/api/v1/expenses/import", files={"file": ("x.csv", csv_text.encode(), "text/csv")},
                          headers={"X-CSRF-Token": admin.client.cookies.get("hc_csrf")})
    body = r.json()
    assert body["created"] == 2 and body["skipped_duplicates"] == 1 and len(body["errors"]) == 2
