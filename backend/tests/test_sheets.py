"""Google Sheets sync with an in-memory fake API: monthly tabs, the single
All Expenses sheet, deletes, month changes, retries; DB saves never depend on Sheets."""

from __future__ import annotations

from datetime import date

from app.core.timeutils import month_label, today
from app.integrations.google_sheets import client as sheets_client
from app.integrations.google_sheets.client import FakeSheetsClient, SheetsError
from app.workers.runner import process_sheets_jobs


def _cat(api):
    return api.get("/api/v1/categories").json()[0]["id"]


def _setup(client, fake):
    sheets_client.set_client_factory(lambda _id: fake)
    admin = client.super_admin()
    r = admin.put("/api/v1/google-sheets/config", json={
        "enabled": True, "spreadsheet_id": "https://docs.google.com/spreadsheets/d/abc_DEF-123/edit",
        "auto_sync": True, "all_in_one_sheet": True, "monthly_sheets": True})
    assert r.status_code == 200 and r.json()["spreadsheet_id"] == "abc_DEF-123"
    return admin


def test_sync_insert_update_move_delete_and_all_expenses_sheet(client):
    fake = FakeSheetsClient()
    admin = _setup(client, fake)
    t = today()
    e = admin.post("/api/v1/expenses", json={"description": "Gas cylinder", "amount": "1100.00",
                                             "expense_date": t.isoformat(), "category_id": _cat(admin)}).json()
    client.call(process_sheets_jobs)
    month = month_label(t.year, t.month)
    assert fake.sheets["All Expenses"][1][0] == e["code"]
    assert fake.sheets[month][1][2] == "Gas cylinder"
    assert fake.sheets["All Expenses"][0][10] == "Total (auto-sum)" and fake.sheets["All Expenses"][0][11] == "=SUM(H2:H)"
    assert {"Dashboard", "Categories", "Annual Summary"} <= set(fake.sheets)

    # Update + move to an older month: removed from the old tab, added to the new one.
    old = date(t.year - 1, 6, 15)
    admin.patch(f"/api/v1/expenses/{e['id']}", json={"amount": "1200.00", "expense_date": old.isoformat()})
    client.call(process_sheets_jobs)
    assert all(r[:1] != [e["code"]] for r in fake.sheets[month][1:])
    assert fake.sheets[month_label(old.year, old.month)][1][7] == 1200.0
    rows = [r for r in fake.sheets["All Expenses"][1:] if r and r[0] == e["code"]]
    assert len(rows) == 1 and rows[0][7] == 1200.0  # no duplicates

    admin.delete(f"/api/v1/expenses/{e['id']}")
    client.call(process_sheets_jobs)
    assert not [r for r in fake.sheets["All Expenses"][1:] if r and r[0] == e["code"]]


def test_dump_everything_rewrites_single_sheet_sorted(client):
    fake = FakeSheetsClient()
    admin = _setup(client, fake)
    cat = _cat(admin)
    for d in ("2026-03-05", "2025-12-01", "2026-01-20"):
        admin.post("/api/v1/expenses", json={"description": f"Item {d}", "amount": "10", "expense_date": d,
                                             "category_id": cat})
    fake.sheets["All Expenses"] = [["garbage"]]  # someone edited the sheet by hand
    r = admin.post("/api/v1/google-sheets/sync")
    assert r.status_code == 202
    client.call(process_sheets_jobs)
    data = fake.sheets["All Expenses"]
    assert data[0][0] == "Expense ID" and [row[1] for row in data[1:4]] == ["2025-12-01", "2026-01-20", "2026-03-05"]
    status = admin.get("/api/v1/google-sheets/status").json()
    assert status["last_success_at"] and status["queue"].get("SUCCEEDED")


def test_sheets_outage_never_blocks_saving_and_retries(client):
    class Broken(FakeSheetsClient):
        async def sheet_ids(self):
            raise SheetsError("Google unavailable", retryable=True)

    broken = Broken()
    admin = _setup(client, broken)
    r = admin.post("/api/v1/expenses", json={"description": "Still saved", "amount": "50",
                                             "expense_date": today().isoformat(), "category_id": _cat(admin)})
    assert r.status_code == 201
    client.call(process_sheets_jobs)
    st = admin.get("/api/v1/google-sheets/status").json()
    assert "Google unavailable" in st["last_error"]
    job = st["recent_jobs"][0]
    assert job["status"] == "QUEUED" and job["attempts"] == 1  # scheduled for retry with backoff
    assert admin.get("/api/v1/expenses").json()["total"] == 1


def test_nightly_full_sync_once_per_ist_day(client):
    from app.workers.runner import nightly_sheets_sync

    fake = FakeSheetsClient()
    admin = _setup(client, fake)
    admin.post("/api/v1/expenses", json={"description": "Milk", "amount": "60", "category_id": _cat(admin),
                                         "expense_date": today().isoformat()})
    client.call(process_sheets_jobs)
    assert client.call(nightly_sheets_sync) == 1
    assert client.call(nightly_sheets_sync) == 0  # only once a day
    client.call(process_sheets_jobs)
    status = admin.get("/api/v1/google-sheets/status").json()
    assert status["enabled"]
