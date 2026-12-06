"""Reports and exports (CSV, Excel .xlsx via openpyxl, PDF via ReportLab).

Access: everyone can export reports of *their own* expenses (paid by or entered by
them). Household-wide reports require the reports.manage permission (RBAC) and the
household ABAC policy.
"""

from __future__ import annotations

import asyncio
import csv
import io
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ValidationFailed
from app.core.timeutils import month_bounds, month_label, now_local, today
from app.models import Expense
from app.services import abac_service, budget_service, expense_service
from app.services.abac_service import Resource
from app.services.rbac_service import AuthContext

REPORT_TYPES = {"monthly", "annual", "category", "member", "budget", "forecast", "expenses"}
FORMATS = {"csv", "xlsx", "pdf", "json"}


@dataclass
class Report:
    title: str
    subtitle: str
    columns: list[str]
    rows: list[list]
    totals: list | None = None
    sections: list[dict] = field(default_factory=list)  # extra small tables: {"title", "columns", "rows"}
    money_columns: set[int] = field(default_factory=set)


def _m(v) -> Decimal:
    return Decimal(v or 0).quantize(Decimal("0.01"))


async def _expenses(db: AsyncSession, ctx: AuthContext, start: date, end: date, mine: bool) -> list[Expense]:
    stmt = select(Expense).where(Expense.household_id == ctx.household_id, Expense.deleted_at.is_(None),
                                 Expense.expense_date.between(start, end))
    if mine:
        stmt = stmt.where(or_(Expense.paid_by_id == ctx.user.id, Expense.created_by_id == ctx.user.id))
    return list((await db.scalars(stmt.order_by(Expense.expense_date, Expense.id))).unique())


def _expense_rows(items: list[Expense]) -> list[list]:
    return [[expense_service.expense_code(e), e.expense_date.isoformat(), e.description,
             e.category.name if e.category else "", e.subcategory.name if e.subcategory else "",
             e.paid_by.full_name if e.paid_by else "", e.payment_method.replace("_", " ").title(), _m(e.amount),
             e.created_by.full_name if e.created_by else ""] for e in items]


EXPENSE_COLUMNS = ["Expense ID", "Date", "Description", "Category", "Subcategory", "Paid By", "Payment Method",
                   "Amount (INR)", "Created By"]


def _group_section(title: str, items: list[Expense], key, label: str) -> dict:
    totals: dict[str, Decimal] = {}
    for e in items:
        k = key(e)
        totals[k] = totals.get(k, Decimal(0)) + e.amount
    whole = sum(totals.values(), Decimal(0))
    rows = [[k, _m(v), f"{(v / whole * 100):.1f}%" if whole else "-"] for k, v in sorted(totals.items(), key=lambda kv: -kv[1])]
    return {"title": title, "columns": [label, "Amount (INR)", "Share"], "rows": rows}


async def build(db: AsyncSession, ctx: AuthContext, report_type: str, *, year: int | None, month: int | None,
                scope: str) -> Report:
    if report_type not in REPORT_TYPES:
        raise ValidationFailed(f"Unknown report type. Choose one of: {', '.join(sorted(REPORT_TYPES))}.")
    mine = scope != "household"
    if not mine:
        abac_service.authorize(ctx, Resource(type="report", household_id=ctx.household_id), "household")
    t = today()
    year = year or t.year
    who = f"{ctx.user.full_name}'s expenses" if mine else "Whole household"

    if report_type in ("monthly", "expenses", "category", "member"):
        start, end = month_bounds(year, month or t.month)
        if report_type in ("category", "member") and not month:
            start, end = date(year, 1, 1), date(year, 12, 31)
        period = month_label(year, month or t.month) if (report_type in ("monthly", "expenses") or month) else str(year)
        items = await _expenses(db, ctx, start, end, mine)
        rows = _expense_rows(items)
        total = sum((e.amount for e in items), Decimal(0))
        rep = Report(title=f"{report_type.capitalize()} report – {period}", subtitle=who, columns=EXPENSE_COLUMNS,
                     rows=rows, totals=["", "", "TOTAL", "", "", "", "", _m(total), ""], money_columns={7})
        if report_type == "category":
            sec = _group_section("Spending by category", items, lambda e: e.category.name if e.category else "?", "Category")
            rep.columns, rep.rows, rep.totals, rep.money_columns = sec["columns"], sec["rows"], ["TOTAL", _m(total), "100%"], {1}
            rep.sections = []
        elif report_type == "member":
            sec = _group_section("Spending by member", items, lambda e: e.paid_by.full_name if e.paid_by else "Unassigned",
                                 "Paid by")
            rep.columns, rep.rows, rep.totals, rep.money_columns = sec["columns"], sec["rows"], ["TOTAL", _m(total), "100%"], {1}
        else:
            rep.sections = [
                _group_section("By category", items, lambda e: e.category.name if e.category else "?", "Category"),
                _group_section("By member", items, lambda e: e.paid_by.full_name if e.paid_by else "Unassigned", "Paid by"),
                _group_section("By payment method", items, lambda e: e.payment_method.replace("_", " ").title(), "Method"),
            ]
        return rep

    if report_type == "annual":
        items = await _expenses(db, ctx, date(year, 1, 1), date(year, 12, 31), mine)
        by_month = {m: Decimal(0) for m in range(1, 13)}
        for e in items:
            by_month[e.expense_date.month] += e.amount
        total = sum(by_month.values(), Decimal(0))
        rows = [[month_label(year, m), _m(v), f"{(v / total * 100):.1f}%" if total else "-"] for m, v in by_month.items()]
        rep = Report(title=f"Annual report – {year}", subtitle=who, columns=["Month", "Amount (INR)", "Share"], rows=rows,
                     totals=["TOTAL", _m(total), "100%"], money_columns={1})
        rep.sections = [_group_section("By category", items, lambda e: e.category.name if e.category else "?", "Category")]
        return rep

    if report_type == "budget":
        abac_service.authorize(ctx, Resource(type="budget", household_id=ctx.household_id), "view")
        st = await budget_service.status(db, ctx.household_id, year, month or t.month)
        rows = []
        for e in [st["overall"], *st["categories"]]:
            rows.append([e["name"], _m(e["budget"]) if e["budget"] is not None else "-", _m(e["spent"]),
                         _m(e["remaining"]) if e["remaining"] is not None else "-",
                         f"{e['utilization_pct']}%" if e["utilization_pct"] is not None else "-", e["level"]])
        return Report(title=f"Budget report – {st['label']}", subtitle="Whole household (budgets are shared)",
                      columns=["Scope", "Budget (INR)", "Spent (INR)", "Remaining (INR)", "Utilisation", "Status"],
                      rows=rows, money_columns={1, 2, 3})

    # forecast
    abac_service.authorize(ctx, Resource(type="prediction", household_id=ctx.household_id), "view")
    from app.ml import inference

    fc = await inference.forecast(db, ctx.household_id, persist=False)
    s = fc["summary"]
    rows = [[i["category"], _m(i["actual_so_far"]), _m(i["expected_month_end"]),
             _m(i["next_month_forecast"]) if i["next_month_forecast"] is not None else "-", i.get("risk_level") or "-"]
            for i in fc["categories"]]
    return Report(title=f"ML forecast report – {s['next_month']}", subtitle=fc["source_label"],
                  columns=["Category", f"Actual so far ({s['current_month']})", "Expected month-end",
                           f"Forecast {s['next_month']}", "Budget risk"],
                  rows=rows, totals=["TOTAL", _m(s["actual_so_far"]), _m(s["expected_month_end"]),
                                     _m(s["next_month_forecast"]), s.get("budget_risk_level") or "-"],
                  money_columns={1, 2, 3},
                  sections=[{"title": "Note", "columns": ["Disclaimer"], "rows": [[fc["disclaimer"]]]}])


# ------------------------------------------------------------------ renderers
def to_csv(rep: Report) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([rep.title])
    w.writerow([rep.subtitle, f"Generated {now_local():%d %b %Y %H:%M} IST"])
    w.writerow([])
    w.writerow(rep.columns)
    for r in rep.rows:
        w.writerow([_csv_safe(c) for c in r])
    if rep.totals:
        w.writerow(rep.totals)
    for sec in rep.sections:
        w.writerow([])
        w.writerow([sec["title"]])
        w.writerow(sec["columns"])
        for r in sec["rows"]:
            w.writerow([_csv_safe(c) for c in r])
    return ("﻿" + buf.getvalue()).encode("utf-8")  # BOM so Excel opens UTF-8 (₹) correctly


def _csv_safe(v):
    """Prevent CSV/formula injection when opened in Excel/Sheets."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


def to_xlsx(rep: Report) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Report"
    ws.append([rep.title])
    ws["A1"].font = Font(bold=True, size=14)
    ws.append([rep.subtitle, f"Generated {now_local():%d %b %Y %H:%M} IST"])
    ws.append([])
    header_row = ws.max_row + 1
    ws.append(rep.columns)
    for cell in ws[header_row]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F4E79")
        cell.alignment = Alignment(horizontal="center")
    first = ws.max_row + 1
    for r in rep.rows:
        ws.append([float(c) if isinstance(c, Decimal) else _csv_safe(c) for c in r])
    last = ws.max_row
    if rep.totals:
        totals = []
        for i, c in enumerate(rep.totals):
            if i in rep.money_columns and rep.rows:
                col = get_column_letter(i + 1)
                totals.append(f"=SUM({col}{first}:{col}{last})")  # live auto-sum in Excel
            else:
                totals.append(float(c) if isinstance(c, Decimal) else c)
        ws.append(totals)
        for cell in ws[ws.max_row]:
            cell.font = Font(bold=True)
    for i in rep.money_columns:
        for row in ws.iter_rows(min_row=first, max_row=ws.max_row, min_col=i + 1, max_col=i + 1):
            for cell in row:
                cell.number_format = '"₹"#,##0.00'
    for sec in rep.sections:
        ws.append([])
        ws.append([sec["title"]])
        ws[ws.max_row][0].font = Font(bold=True)
        ws.append(sec["columns"])
        for r in sec["rows"]:
            ws.append([float(c) if isinstance(c, Decimal) else _csv_safe(c) for c in r])
    for idx in range(1, len(rep.columns) + 2):
        ws.column_dimensions[get_column_letter(idx)].width = 18
    ws.column_dimensions["C"].width = 32
    ws.freeze_panes = ws.cell(row=header_row + 1, column=1)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def to_pdf(rep: Report) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    def fmt(v, money):
        if isinstance(v, Decimal):
            return f"Rs. {v:,.2f}" if money else f"{v:,.2f}"  # built-in fonts lack the ₹ glyph
        return str(v) if v is not None else ""

    buf = io.BytesIO()
    wide = len(rep.columns) > 5
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4) if wide else A4, leftMargin=12 * mm, rightMargin=12 * mm,
                            topMargin=12 * mm, bottomMargin=12 * mm, title=rep.title)
    styles = getSampleStyleSheet()
    cell = styles["BodyText"]
    cell.fontSize = 8
    story = [Paragraph(rep.title.replace("–", "-"), styles["Title"]),
             Paragraph(f"{rep.subtitle} · Generated {now_local():%d %b %Y %H:%M} IST", styles["Normal"]), Spacer(1, 6 * mm)]

    def table(columns, rows, totals=None, money=frozenset()):
        data = [columns] + [[Paragraph(fmt(c, i in money), cell) for i, c in enumerate(r)] for r in rows]
        if totals:
            data.append([fmt(c, i in money) for i, c in enumerate(totals)])
        t = Table(data, repeatRows=1)
        style = [("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F4E79")), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                 ("FONTSIZE", (0, 0), (-1, -1), 8), ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
                 ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F2F6FA")]),
                 ("VALIGN", (0, 0), (-1, -1), "TOP")]
        if totals:
            style += [("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"), ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#E2EAF2"))]
        t.setStyle(TableStyle(style))
        return t

    story.append(table(rep.columns, rep.rows or [["No data for this period"] + [""] * (len(rep.columns) - 1)],
                       rep.totals, rep.money_columns))
    for sec in rep.sections:
        story += [Spacer(1, 6 * mm), Paragraph(sec["title"], styles["Heading3"]),
                  table(sec["columns"], sec["rows"] or [["-"] * len(sec["columns"])], None,
                        {1} if len(sec["columns"]) > 1 else set())]
    doc.build(story)
    return buf.getvalue()


async def render(rep: Report, fmt: str) -> tuple[bytes, str, str]:
    if fmt not in FORMATS:
        raise ValidationFailed("Format must be csv, xlsx, pdf or json.")
    slug = "".join(c if c.isalnum() else "-" for c in rep.title.lower()).strip("-")[:60]
    if fmt == "csv":
        return to_csv(rep), "text/csv; charset=utf-8", f"{slug}.csv"
    if fmt == "xlsx":
        return (await asyncio.to_thread(to_xlsx, rep),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", f"{slug}.xlsx")
    if fmt == "pdf":
        return await asyncio.to_thread(to_pdf, rep), "application/pdf", f"{slug}.pdf"
    raise ValidationFailed("Unsupported format")

