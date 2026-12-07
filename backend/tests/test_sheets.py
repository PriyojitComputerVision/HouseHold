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


def test_batched_sync_writes_only_changed_sheets(client):
    fake = FakeSheetsClient()
    admin = _setup(client, fake)
    cat = _cat(admin)
    t = today()
    old = date(t.year - 1, 3, 10)
    a = admin.post("/api/v1/expenses", json={"description": "Old bill", "amount": "100", "category_id": cat,
                                             "expense_date": old.isoformat()}).json()
    b = admin.post("/api/v1/expenses", json={"description": "New bill", "amount": "200", "category_id": cat,
                                             "expense_date": t.isoformat()}).json()
    client.call(process_sheets_jobs)
    # Several queued changes were handled by ONE batched sync: one clear and one write for the whole workbook.
    assert fake.calls.count("values_batch_update") == 1 and fake.calls.count("values_batch_clear") == 1
    old_tab, new_tab = month_label(old.year, old.month), month_label(t.year, t.month)
    assert fake.sheets[old_tab][1][0] == a["code"] and fake.sheets[new_tab][1][0] == b["code"]

    # Change only this month's expense: the old month's tab is not rewritten (checkpoint unchanged).
    fake.calls.clear()
    admin.patch(f"/api/v1/expenses/{b['id']}", json={"amount": "250"})
    client.call(process_sheets_jobs)
    updates = [c for c in fake.calls if c.startswith("update")]
    written = " ".join(updates)
    assert new_tab in written and "All Expenses" in written and old_tab not in written
    assert fake.sheets[new_tab][1][7] == 250.0
    # Row level: only the changed row of All Expenses (row 3, after the header and the older bill).
    assert [c for c in updates if "All Expenses" in c] == ["update 'All Expenses'!A3"]
    assert not [c for c in fake.calls if c.startswith("clear")]

    # Nothing changed: no writes at all.
    fake.calls.clear()
    assert client.call(nightly_full) == 1
    client.call(process_sheets_jobs)
    assert not [c for c in fake.calls if c.startswith(("update", "values_batch"))]


async def nightly_full():
    from app.workers.runner import nightly_sheets_sync

    return await nightly_sheets_sync()


def test_failed_changes_are_rewritten_later(client):
    from app.workers.runner import retry_failed_sheets

    class Flaky(FakeSheetsClient):
        down = True

        async def sheet_ids(self):
            if self.down:
                raise SheetsError("Google Sheets API error 429: Quota exceeded", retryable=False)
            return await super().sheet_ids()

    fake = Flaky()
    admin = _setup(client, fake)
    e = admin.post("/api/v1/expenses", json={"description": "Rewritten later", "amount": "75",
                                             "category_id": _cat(admin), "expense_date": today().isoformat()}).json()
    client.call(process_sheets_jobs)
    assert admin.get("/api/v1/google-sheets/status").json()["queue"].get("FAILED")
    fake.down = False
    assert client.call(retry_failed_sheets) >= 1  # hourly: failed jobs go back in the queue
    client.call(process_sheets_jobs)
    assert fake.sheets["All Expenses"][1][0] == e["code"]
    queue = admin.get("/api/v1/google-sheets/status").json()["queue"]
    assert not queue.get("FAILED") and queue.get("SUCCEEDED")
