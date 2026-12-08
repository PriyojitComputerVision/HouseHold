"""SQL injection safety: no SQL built from strings, and hostile input is treated as plain data."""

from __future__ import annotations

import ast
from pathlib import Path

from app.core.timeutils import today

BACKEND = Path(__file__).resolve().parents[1]
SCANNED = [BACKEND / "app", BACKEND / "migrations"]
# Functions whose first argument is raw SQL text.
RAW_SQL_CALLS = {"text", "literal_column", "exec_driver_sql", "execute"}


def _name(func: ast.expr) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _is_constant_string(node: ast.expr) -> bool:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return True
    # Implicit concatenation of literals ("a" "b") is already a Constant; allow "a" + "b" too.
    return isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add) and \
        _is_constant_string(node.left) and _is_constant_string(node.right)


def _is_dynamic_string(node: ast.expr) -> bool:
    """f-strings, %-formatting, .format() and concatenation with non-literals."""
    if isinstance(node, ast.JoinedStr):
        return True
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
        return not _is_constant_string(node)
    return isinstance(node, ast.Call) and _name(node.func) in {"format", "join"}


def test_no_sql_is_built_from_strings():
    offenders = []
    for root in SCANNED:
        for path in root.rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Call) and node.args and _name(node.func) in RAW_SQL_CALLS):
                    continue
                arg = node.args[0]
                name = _name(node.func)
                # text()/literal_column()/exec_driver_sql() must get a literal; execute() must not get a built string.
                bad = _is_dynamic_string(arg) if name == "execute" else not _is_constant_string(arg)
                if bad:
                    offenders.append(f"{path.relative_to(BACKEND)}:{node.lineno} {name}(...)")
    assert not offenders, f"Raw SQL built from strings (use bound parameters / SQLAlchemy expressions): {offenders}"


def test_escape_like_treats_wildcards_literally():
    from app.database.sql import contains_pattern, escape_like

    assert escape_like("50%_off\\") == "50\\%\\_off\\\\"
    assert contains_pattern("  a%b ") == "%a\\%b%"


def _cat(api):
    return api.get("/api/v1/categories").json()[0]["id"]


def test_injection_attempts_are_plain_data(client):
    admin = client.super_admin()
    cat = _cat(admin)
    hostile = "Milk'); DROP TABLE expenses; --"
    body = {"description": hostile, "amount": "10.00", "expense_date": today().isoformat(), "category_id": cat}
    r = admin.post("/api/v1/expenses", json=body)
    assert r.status_code == 201, r.text
    assert r.json()["description"] == hostile
    admin.post("/api/v1/expenses", json={**body, "description": "Bread", "amount": "20.00"})

    # Classic payloads in the search box match nothing (and break nothing).
    for payload in ("' OR '1'='1", "1; SELECT pg_sleep(5)--", "\" OR 1=1 --", "x' UNION SELECT password_hash FROM users--"):
        r = admin.get("/api/v1/expenses", params={"search": payload})
        assert r.status_code == 200 and r.json()["total"] == 0, payload
    # The stored text is found literally, and the table is still there.
    assert admin.get("/api/v1/expenses", params={"search": "DROP TABLE"}).json()["total"] == 1
    assert admin.get("/api/v1/expenses").json()["total"] == 2
    # LIKE wildcards are literal: "%" and "_" do not match everything.
    assert admin.get("/api/v1/expenses", params={"search": "%"}).json()["total"] == 0
    assert admin.get("/api/v1/expenses", params={"search": "_"}).json()["total"] == 0
    # Sort only accepts known column names.
    assert admin.get("/api/v1/expenses", params={"sort": "-amount"}).status_code == 200
    for sort in ("amount; DROP TABLE users", "(select 1)", "id desc"):
        assert admin.get("/api/v1/expenses", params={"sort": sort}).status_code == 422, sort
    # Typed path/query parameters reject SQL fragments before they reach a query.
    assert admin.get("/api/v1/expenses/1 OR 1=1").status_code == 422
    assert admin.get("/api/v1/expenses", params={"category_id": "1 OR 1=1"}).status_code == 422
    # Sign-in with an injection payload is just a failed login.
    anon = client.browser()
    r = anon.post("/api/v1/auth/login", json={"identifier": "superadmin' --", "password": "' OR '1'='1"})
    assert r.status_code == 401
