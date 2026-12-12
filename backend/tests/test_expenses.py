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



def test_recurring_first_date_can_be_corrected_keep_or_redo(client):
    from app.ml.investment_forecast import add_months

    admin = client.super_admin()
    t = today()
    wrong = add_months(t, -3)
    r = admin.post("/api/v1/recurring-expenses", json={"description": "Car Loan", "amount": "10331.00",
                                                        "category_id": _cat(admin, "Rent and EMI"), "frequency": "MONTHLY",
                                                        "start_date": wrong.isoformat()}).json()
    admin.post("/api/v1/recurring-expenses/generate")

    def added():
        return sorted(i["expense_date"] for i in admin.get("/api/v1/expenses", params={"search": "Car Loan", "page_size": 100}).json()["items"])

    assert len(added()) == 4
    url = f"/api/v1/recurring-expenses/{r['id']}"
    # Keep: earlier expenses stay; the next due date follows the new first date.
    right = add_months(t, -6)
    out = admin.patch(url, json={"start_date": right.isoformat()}).json()
    assert out["start_date"] == right.isoformat() and out["next_due_date"] > t.isoformat() and len(added()) == 4
    # Redo: the added expenses are taken back and added again from the corrected first date.
    out = admin.patch(url, json={"start_date": right.isoformat(), "redo_added_expenses": True})
    assert out.status_code == 200, out.text
    got = added()
    assert len(got) == 7 and got[0] == right.isoformat()
    assert admin.patch(url, json={"end_date": add_months(right, -1).isoformat()}).status_code == 422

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


def test_recurring_new_amount_from_a_date_and_year_by_year(client):
    from datetime import date

    admin = client.super_admin()
    member = client.make_user(admin, "recmember")
    t = today()
    start = date(t.year - 2, 1, 5)
    rule = admin.post("/api/v1/recurring-expenses", json={"description": "Rent", "amount": "10000.00",
                                                           "category_id": _cat(admin, "Rent and EMI"),
                                                           "frequency": "MONTHLY", "start_date": start.isoformat()}).json()
    admin.post("/api/v1/recurring-expenses/generate")
    url = f"/api/v1/recurring-expenses/{rule['id']}"
    raise_on = date(t.year - 1, 1, 1)
    # Members cannot change amounts; the change cannot start before the first date.
    assert member.post(f"{url}/amount-changes", json={"effective_from": raise_on.isoformat(), "amount": "1"}).status_code == 403
    assert admin.post(f"{url}/amount-changes", json={"effective_from": "2000-01-01", "amount": "1"}).status_code == 422
    r = admin.post(f"{url}/amount-changes", json={"effective_from": raise_on.isoformat(), "amount": "11000",
                                                  "update_added": True})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["amount"] == "11000.00"
    hist = out["amount_history"]
    assert [x["amount"] for x in hist] == ["10000.00", "11000.00"]
    assert hist[0]["until"] == date.fromordinal(raise_on.toordinal() - 1).isoformat()
    assert hist[1]["change_pct"] == 10.0 and hist[1]["until"] is None
    assert out["overall"]["change_pct"] == 10.0 and out["overall"]["payments"] >= 24
    # Expenses already added on or after the date now carry the new amount; earlier ones keep the old one.
    items = admin.get("/api/v1/expenses", params={"search": "Rent", "page_size": 100}).json()["items"]
    assert {i["amount"] for i in items if i["expense_date"] >= raise_on.isoformat()} == {"11000.00"}
    assert {i["amount"] for i in items if i["expense_date"] < raise_on.isoformat()} == {"10000.00"}
    # Year by year: 12 x 10,000 then 12 x 11,000 (+10%); admins also get the change after inflation.
    y = admin.get("/api/v1/recurring-expenses/yearly").json()
    years = {x["year"]: x for x in y["years"]}
    assert years[t.year - 2]["total"] == "120000.00" and years[t.year - 1]["total"] == "132000.00"
    assert years[t.year - 1]["change_pct"] == 10.0 and years[t.year - 1]["real_change_pct"] is not None
    assert y["overall"]["change_pct"] == 10.0
    assert member.get("/api/v1/recurring-expenses/yearly").json()["inflation_pct"] is None
    # Removing the change goes back to one amount.
    r = admin.delete(f"{url}/amount-changes/{raise_on.isoformat()}")
    assert r.status_code == 200 and len(r.json()["amount_history"]) == 1


def test_bank_transfer_method_and_report_file_name(client):
    import re

    admin = client.super_admin()
    r = admin.post("/api/v1/expenses", json={"description": "School fee via NEFT", "amount": "15000",
                                             "category_id": _cat(admin, "Education"), "payment_method": "BANK_TRANSFER",
                                             "expense_date": today().isoformat()})
    assert r.status_code == 201 and r.json()["payment_method"] == "BANK_TRANSFER"
    rep = admin.get("/api/v1/reports", params={"type": "monthly", "format": "json", "scope": "household"}).json()
    assert "Bank Transfer" in str(rep)
    # Downloads are named <report>_<Month>_<DD-MM-YYYY>_<hh-mmAM/PM>_IST.<ext>
    p = admin.get("/api/v1/reports", params={"type": "monthly", "format": "pdf", "scope": "household"})
    name = p.headers["content-disposition"].split("''", 1)[1]
    assert re.fullmatch(r"[a-z0-9-]+_[A-Z][a-z]+_\d{2}-\d{2}-\d{4}_\d{2}-\d{2}(AM|PM)_IST\.pdf", name), name


def test_group_by_date_week_month_year_and_contributor(client):
    admin = client.super_admin()
    papa = client.make_user(admin, "papa")
    papa_id = papa.get("/api/v1/auth/me").json()["id"]
    cat = _cat(admin)
    # Mon 2 Nov, Wed 4 Nov (same week), Sun 8 Nov (same week), Mon 9 Nov (next week), 1 Dec (next month).
    entries = [("2026-11-02", "100.00", None), ("2026-11-04", "20.50", papa_id), ("2026-11-08", "5.00", None),
               ("2026-11-09", "7.25", papa_id), ("2026-12-01", "1.00", None), ("2026-11-04", "3.00", None)]
    for i, (d, amount, payer) in enumerate(entries):
        body = {"description": f"Item {i}", "amount": amount, "expense_date": d, "category_id": cat}
        if payer:
            body["paid_by_id"] = payer
        assert admin.post("/api/v1/expenses", json=body).status_code == 201

    def grouped(group_by, **extra):
        r = admin.get("/api/v1/expenses", params={"group_by": group_by, "page_size": 2, **extra})
        assert r.status_code == 200, r.text
        return r.json()

    month = grouped("month")
    assert [(g["key"], g["count"], g["amount"]) for g in month["groups"]] == [
        ("2026-12-01", 1, "1.00"), ("2026-11-01", 5, "135.75")]
    year = grouped("year")
    assert [(g["key"], g["count"], g["amount"]) for g in year["groups"]] == [("2026-01-01", 6, "136.75")]
    week = grouped("week", sort="expense_date")
    assert [(g["key"], g["count"], g["amount"]) for g in week["groups"]] == [
        ("2026-11-02", 4, "128.50"), ("2026-11-09", 1, "7.25"), ("2026-11-30", 1, "1.00")]
    day = grouped("date", sort="-amount")
    assert [(g["key"], g["amount"]) for g in day["groups"]][:2] == [("2026-12-01", "1.00"), ("2026-11-09", "7.25")]
    # Rows follow the group order, sorted inside each group; totals cover every page, not just this one.
    assert [i["expense_date"] for i in day["items"]] == ["2026-12-01", "2026-11-09"]
    page2 = grouped("date", sort="-amount", page=2)["items"]
    assert [(i["expense_date"], i["amount"]) for i in page2] == [("2026-11-08", "5.00"), ("2026-11-04", "20.50")]

    people = grouped("contributor", page_size=10)
    admin_id = admin.get("/api/v1/auth/me").json()["id"]
    by_key = {g["key"]: (g["count"], g["amount"]) for g in people["groups"]}
    assert by_key == {papa_id: (2, "27.75"), admin_id: (4, "109.00")}
    names = [g["label"] for g in people["groups"]]
    assert "Papa User" in names and names == sorted(names, key=str.lower)
    # Every row of a contributor comes together, in the same order as the groups.
    order = [g["key"] for g in people["groups"]]
    assert [i["paid_by_id"] for i in people["items"]] == sorted((i["paid_by_id"] for i in people["items"]), key=order.index)

    assert "groups" not in admin.get("/api/v1/expenses").json()
    assert admin.get("/api/v1/expenses", params={"group_by": "category; drop table"}).status_code == 422
