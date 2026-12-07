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
from app.models import Category, Expense
from app.services import abac_service, budget_service, expense_service
from app.services.abac_service import Resource
from app.services.rbac_service import AuthContext

STATUS_WORDS = {"ok": "On track", "warning": "Keep an eye", "danger": "Near the limit", "over": "Over budget"}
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
    highlights: list[tuple[str, str]] = field(default_factory=list)  # summary cards: (label, value)
    chart: dict | None = None  # {"title", "labels", "values", "horizontal"}: drawn in the PDF
    category_colors: dict[str, str] = field(default_factory=dict)  # category name -> "#RRGGBB" (app colours)


def _rs(v) -> str:
    """Money for PDFs: the built-in PDF fonts have no ₹ glyph, so "Rs." is used."""
    return f"Rs. {_m(v):,.2f}"


def _expense_highlights(items: list[Expense], start: date, end: date) -> list[tuple[str, str]]:
    total = sum((e.amount for e in items), Decimal(0))
    if not items:
        return [("Total spent", _rs(0)), ("Entries", "0")]
    days = max(1, (min(end, today()) - start).days + 1)  # days so far in the period (whole period if past)
    biggest = max(items, key=lambda e: e.amount)
    return [("Total spent", _rs(total)), ("Entries", str(len(items))),
            ("Average per day", _rs(total / days)),
            ("Biggest expense", f"{_rs(biggest.amount)}  ({biggest.description[:22]})")]


def _chart_from(rows: list[list], title: str, horizontal: bool = True, limit: int = 8) -> dict | None:
    pairs = [(str(r[0]), float(r[1])) for r in rows if isinstance(r[1], Decimal) and r[1] > 0]
    if not pairs:
        return None
    if len(pairs) > limit:
        pairs = pairs[: limit - 1] + [("Others", sum(v for _, v in pairs[limit - 1:]))]
    return {"title": title, "labels": [p[0] for p in pairs], "values": [p[1] for p in pairs], "horizontal": horizontal}


def method_label(code: str) -> str:
    return "UPI" if code == "UPI" else code.replace("_", " ").title()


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
             e.paid_by.full_name if e.paid_by else "", method_label(e.payment_method), _m(e.amount),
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
    rep = await _build(db, ctx, report_type, year=year, month=month, scope=scope)
    # Each category's own colour from the app, used to colour rows in Excel and cells in the PDF.
    cats = await db.scalars(select(Category).where(Category.household_id == ctx.household_id))
    rep.category_colors = {c.name: c.color for c in cats if c.color and len(c.color.lstrip("#")) == 6}
    return rep


def tint(hex_color: str, white: float) -> str:
    """Lighten "#RRGGBB" towards white (0 = unchanged, 1 = white); returns "RRGGBB"."""
    h = hex_color.lstrip("#")
    rgb = [int(h[i:i + 2], 16) for i in (0, 2, 4)]
    return "".join(f"{round(c + (255 - c) * white):02X}" for c in rgb)


async def _build(db: AsyncSession, ctx: AuthContext, report_type: str, *, year: int | None, month: int | None,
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
                _group_section("By payment method", items, lambda e: method_label(e.payment_method), "Method"),
            ]
        rep.highlights = _expense_highlights(items, start, end)
        by = rep.rows if report_type in ("category", "member") else rep.sections[0]["rows"]
        rep.chart = _chart_from(by, "Who paid" if report_type == "member" else "Where the money went")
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
        active = [v for v in by_month.values() if v > 0]
        top = max(by_month.items(), key=lambda kv: kv[1])
        rep.highlights = [("Total spent", _rs(total)), ("Entries", str(len(items))),
                          ("Average per month", _rs(total / len(active)) if active else _rs(0)),
                          ("Highest month", f"{month_label(year, top[0])[:3]}: {_rs(top[1])}" if top[1] else "-")]
        rep.chart = {"title": "Month by month", "labels": [month_label(year, m)[:3] for m in by_month],
                     "values": [float(v) for v in by_month.values()], "horizontal": False} if total else None
        return rep

    if report_type == "budget":
        abac_service.authorize(ctx, Resource(type="budget", household_id=ctx.household_id), "view")
        st = await budget_service.status(db, ctx.household_id, year, month or t.month)
        rows = []
        for e in [st["overall"], *st["categories"]]:
            rows.append([e["name"], _m(e["budget"]) if e["budget"] is not None else "-", _m(e["spent"]),
                         _m(e["remaining"]) if e["remaining"] is not None else "-",
                         f"{e['utilization_pct']}%" if e["utilization_pct"] is not None else "-",
                         STATUS_WORDS.get(e["level"], e["level"])])
        o = st["overall"]
        rep = Report(title=f"Budget report – {st['label']}", subtitle="Whole household (budgets are shared)",
                     columns=["Scope", "Budget (INR)", "Spent (INR)", "Remaining (INR)", "Utilisation", "Status"],
                     rows=rows, money_columns={1, 2, 3})
        rep.highlights = [("Budget", _rs(o["budget"]) if o["budget"] is not None else "Not set"),
                          ("Spent", _rs(o["spent"])),
                          ("Left", _rs(o["remaining"]) if o["remaining"] is not None else "-"),
                          ("At this pace by month end", _rs(o["run_rate_projection"]) if o.get("run_rate_projection") else "-")]
        rep.chart = _chart_from([[e["name"], _m(e["spent"])] for e in st["categories"]], "Spent by category")
        return rep

    # forecast
    abac_service.authorize(ctx, Resource(type="prediction", household_id=ctx.household_id), "view")
    from app.ml import inference

    fc = await inference.forecast(db, ctx.household_id, persist=False)
    s = fc["summary"]
    rows = [[i["category"], _m(i["actual_so_far"]), _m(i["expected_month_end"]),
             _m(i["next_month_forecast"]) if i["next_month_forecast"] is not None else "-", i.get("risk_level") or "-"]
            for i in fc["categories"]]
    rep = Report(title=f"ML forecast report – {s['next_month']}", subtitle=fc["source_label"],
                 columns=["Category", f"Actual so far ({s['current_month']})", "Expected month-end",
                          f"Forecast {s['next_month']}", "Budget risk"],
                 rows=rows, totals=["TOTAL", _m(s["actual_so_far"]), _m(s["expected_month_end"]),
                                    _m(s["next_month_forecast"]), s.get("budget_risk_level") or "-"],
                 money_columns={1, 2, 3},
                 sections=[{"title": "Note", "columns": ["Disclaimer"], "rows": [[fc["disclaimer"]]]}])
    rep.highlights = [(f"Spent so far ({s['current_month']})", _rs(s["actual_so_far"])),
                      ("Expected by month end", _rs(s["expected_month_end"])),
                      (f"Forecast for {s['next_month']}", _rs(s["next_month_forecast"]))]
    rep.chart = _chart_from([[r[0], r[3]] for r in rows], f"Forecast for {s['next_month']} by category")
    return rep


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
    """Excel report: bordered tables, live =SUM() totals, filters on the main table, frozen header,
    rupee formats, fitted columns and print settings. No macros: everything uses built-in Excel features."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.table import Table, TableStyleInfo

    tables = 0

    def add_table(ws, top: int, bottom: int, ncols: int) -> None:
        """Make the range a real Excel Table: filter and sort buttons on every heading."""
        nonlocal tables
        if bottom <= top:
            return
        tables += 1
        t = Table(displayName=f"Table{tables}", ref=f"A{top}:{get_column_letter(ncols)}{bottom}")
        t.tableStyleInfo = TableStyleInfo(name="TableStyleLight1", showRowStripes=False)
        ws.add_table(t)

    def color_categories(ws, top: int, bottom: int, ncols: int, columns: list) -> None:
        """Soft tint of the category's own colour on the row, a stronger one on the Category cell."""
        if "Category" not in columns or not rep.category_colors:
            return
        cidx = columns.index("Category") + 1
        for r in range(top + 1, bottom + 1):
            color = rep.category_colors.get(str(ws.cell(row=r, column=cidx).value or ""))
            if not color:
                continue
            for col in range(1, ncols + 1):
                ws.cell(row=r, column=col).fill = PatternFill("solid", fgColor=tint(color, 0.88))
            cat = ws.cell(row=r, column=cidx)
            cat.fill = PatternFill("solid", fgColor=tint(color, 0.55))
            cat.font = Font(bold=True, color="22343C")

    line = Side(style="thin", color="B7C9C7")
    box = Border(left=line, right=line, top=line, bottom=line)
    head_fill = PatternFill("solid", fgColor="2F6F73")
    sub_fill = PatternFill("solid", fgColor="5E9C8F")
    stripe = PatternFill("solid", fgColor="F7FAFA")
    total_fill = PatternFill("solid", fgColor="E3EFEE")
    rupee = '"₹"#,##0.00'

    def value(c):
        return float(c) if isinstance(c, Decimal) else _csv_safe(c)

    def style_table(ws, top: int, bottom: int, ncols: int, fill, money: set[int], *, total: bool) -> None:
        for r in range(top, bottom + 1):
            for col in range(1, ncols + 1):
                cell = ws.cell(row=r, column=col)
                cell.border = box
                if r == top:
                    cell.font = Font(bold=True, color="FFFFFF")
                    cell.fill = fill
                    cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
                    continue
                if col - 1 in money:
                    cell.number_format = rupee
                if total and r == bottom:
                    cell.font = Font(bold=True)
                    cell.fill = total_fill
                elif (r - top) % 2 == 0:
                    cell.fill = stripe

    wb = Workbook()
    ws = wb.active
    ws.title = "Report"
    ws.append([rep.title])
    ws["A1"].font = Font(bold=True, size=14, color="22343C")
    ws.append([rep.subtitle, f"Generated {now_local():%d %b %Y %H:%M} IST"])
    ws["A2"].font = ws["B2"].font = Font(color="6B7C83")
    ws.append([])
    ws.append(rep.columns)
    header_row = ws.max_row  # read after writing: openpyxl does not count an empty appended row
    first = header_row + 1
    for r in rep.rows:
        ws.append([value(c) for c in r])
    last = ws.max_row
    if rep.totals:
        totals = []
        for i, c in enumerate(rep.totals):
            if i in rep.money_columns and rep.rows:
                col = get_column_letter(i + 1)
                totals.append(f"=SUM({col}{first}:{col}{last})")  # live auto-sum in Excel
            else:
                totals.append(value(c))
        ws.append(totals)
    ncols = len(rep.columns)
    style_table(ws, header_row, ws.max_row, ncols, head_fill, rep.money_columns, total=bool(rep.totals))
    color_categories(ws, header_row, last, ncols, rep.columns)
    add_table(ws, header_row, last, ncols)  # the live =SUM() totals row stays just below the table

    for sec in rep.sections:
        ws.append([])
        ws.append([sec["title"]])
        ws.cell(row=ws.max_row, column=1).font = Font(bold=True, size=12, color="245659")
        top = ws.max_row + 1
        ws.append(sec["columns"])
        money = {i for r in sec["rows"] for i, c in enumerate(r) if isinstance(c, Decimal)}
        for r in sec["rows"]:
            ws.append([value(c) for c in r])
        style_table(ws, top, ws.max_row, len(sec["columns"]), sub_fill, money, total=False)
        color_categories(ws, top, ws.max_row, len(sec["columns"]), sec["columns"])
        add_table(ws, top, ws.max_row, len(sec["columns"]))

    # Column widths that fit the content (within sensible limits).
    widths: dict[int, int] = {}
    for row in ws.iter_rows(min_row=header_row):
        for cell in row:
            if cell.value is None:
                continue
            text = f"₹{cell.value:,.2f}" if isinstance(cell.value, float) else str(cell.value)
            widths[cell.column] = max(widths.get(cell.column, 0), len(text))
    for col, w in widths.items():
        ws.column_dimensions[get_column_letter(col)].width = min(max(w + 3, 10), 50)
    ws.freeze_panes = ws.cell(row=header_row + 1, column=1)

    # Printing from Excel: landscape, fit to the page width, headings repeated on every page.
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_title_rows = f"{header_row}:{header_row}"
    ws.print_options.horizontalCentered = True
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


# Calm palette shared by the PDF and Excel reports: deep teal, soft sage tints, warm grey text.
PALETTE = {
    "ink": "#22343C", "muted": "#6B7C83", "brand": "#2F6F73", "brand_dark": "#245659", "tint": "#EEF5F4",
    "row": "#F7FAFA", "line": "#DCE6E5", "total": "#E3EFEE",
    "chart": ["#2F6F73", "#5E9C8F", "#8DBFA8", "#C9A66B", "#D98C6A", "#8C7AA9", "#6C93B8", "#B5B9BC"],
}


def _ascii(text: str) -> str:
    """The built-in PDF fonts cover Latin-1 only: map common typography, drop anything else (e.g. emoji)."""
    text = str(text).replace("–", "-").replace("—", "-").replace("₹", "Rs.").replace("’", "'")
    return text.encode("latin-1", "ignore").decode("latin-1")


def to_pdf(rep: Report) -> bytes:
    from html import escape

    from reportlab.graphics.charts.barcharts import HorizontalBarChart, VerticalBarChart
    from reportlab.graphics.shapes import Drawing, String
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_RIGHT
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfbase.pdfmetrics import stringWidth
    from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    c = {k: colors.HexColor(v) for k, v in PALETTE.items() if isinstance(v, str)}
    series = [colors.HexColor(v) for v in PALETTE["chart"]]
    wide = len(rep.columns) > 5
    page = landscape(A4) if wide else A4
    margin = 14 * mm
    width = page[0] - 2 * margin - 12  # frame padding is 6pt each side
    generated = f"Generated {now_local():%d %b %Y, %I:%M %p} IST"

    base = ParagraphStyle("base", fontName="Helvetica", fontSize=9, leading=12, textColor=c["ink"])
    st = {
        "title": ParagraphStyle("title", parent=base, fontName="Helvetica-Bold", fontSize=20, leading=24),
        "sub": ParagraphStyle("sub", parent=base, fontSize=10, textColor=c["muted"]),
        "h2": ParagraphStyle("h2", parent=base, fontName="Helvetica-Bold", fontSize=12, leading=16,
                             textColor=c["brand_dark"], spaceBefore=4, spaceAfter=4),
        "cell": base,
        "num": ParagraphStyle("num", parent=base, alignment=TA_RIGHT),
        "head": ParagraphStyle("head", parent=base, fontName="Helvetica-Bold", textColor=colors.white),
        "headnum": ParagraphStyle("headnum", parent=base, fontName="Helvetica-Bold", textColor=colors.white,
                                  alignment=TA_RIGHT),
        "kpi_label": ParagraphStyle("kl", parent=base, fontSize=8.5, textColor=c["muted"]),
        "kpi_value": ParagraphStyle("kv", parent=base, fontName="Helvetica-Bold", fontSize=13, leading=16),
    }

    def fmt(v, money: bool) -> str:
        if isinstance(v, Decimal):
            return f"Rs. {v:,.2f}" if money else f"{v:,.2f}"
        return _ascii(v) if v is not None else ""

    def p(text, style) -> Paragraph:
        return Paragraph(escape(_ascii(text), quote=False), style)

    def is_num(v) -> bool:
        return isinstance(v, Decimal) or (isinstance(v, str) and v.endswith("%"))

    def col_widths(columns, rows, money, numeric) -> list[float]:
        nat = []
        for i, name in enumerate(columns):
            sample = [fmt(r[i], i in money) for r in rows[:200]] + [name]
            nat.append(min(max(stringWidth(s, "Helvetica-Bold", 9) for s in sample) + 16, 230))
        text = [i for i in range(len(columns)) if i not in numeric] or list(range(len(columns)))
        spare = width - sum(nat)
        if spare > 0:  # widen only the text columns
            share = sum(nat[i] for i in text)
            return [w + (spare * w / share if i in text else 0) for i, w in enumerate(nat)]
        scale = width / sum(nat)  # too wide: shrink everything, text wraps
        return [w * scale for w in nat]

    def table(columns, rows, totals=None, money=frozenset()):
        numeric = {i for i in range(len(columns))
                   if i in money or (rows and all(is_num(r[i]) for r in rows if r[i] not in ("", "-"))
                                     and any(is_num(r[i]) for r in rows))}
        data = [[p(h, st["headnum"] if i in numeric else st["head"]) for i, h in enumerate(columns)]]
        data += [[p(fmt(v, i in money), st["num"] if i in numeric else st["cell"]) for i, v in enumerate(r)] for r in rows]
        if totals:
            bold_num = ParagraphStyle("tn", parent=st["num"], fontName="Helvetica-Bold")
            bold = ParagraphStyle("tb", parent=st["cell"], fontName="Helvetica-Bold")
            data.append([p(fmt(v, i in money), bold_num if i in numeric else bold) for i, v in enumerate(totals)])
        t = Table(data, colWidths=col_widths(columns, rows, money, numeric), repeatRows=1, splitByRow=True)
        style = [
            ("BACKGROUND", (0, 0), (-1, 0), c["brand"]),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, c["row"]]),
            ("LINEBELOW", (0, 1), (-1, -1), 0.4, c["line"]),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("LEFTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ]
        if "Category" in columns and rep.category_colors:
            # Category-wise colour: the Category cell gets a soft tint of that category's own app colour.
            ci = columns.index("Category")
            for ri, r in enumerate(rows, start=1):
                hexc = rep.category_colors.get(str(r[ci]))
                if hexc:
                    style.append(("BACKGROUND", (ci, ri), (ci, ri), colors.HexColor("#" + tint(hexc, 0.7))))
        if totals:
            style += [("BACKGROUND", (0, -1), (-1, -1), c["total"]), ("LINEABOVE", (0, -1), (-1, -1), 0.8, c["brand"])]
        t.setStyle(TableStyle(style))
        return t

    def kpi_cards():
        cards = rep.highlights[:4]
        if not cards:
            return None
        cell_w = width / len(cards)
        fit = cell_w - 22

        def value_style(value):
            size = 13
            while size > 9 and stringWidth(_ascii(value), "Helvetica-Bold", size) > fit:
                size -= 0.5
            return ParagraphStyle("kv2", parent=st["kpi_value"], fontSize=size, leading=size + 3)

        row = [[p(label, st["kpi_label"]), Spacer(1, 2), p(value, value_style(value))] for label, value in cards]
        t = Table([row], colWidths=[cell_w] * len(cards))
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), c["tint"]),
            ("LINEAFTER", (0, 0), (-2, -1), 3, colors.white),  # white gutters between the cards
            ("LINEBEFORE", (0, 0), (0, -1), 3, c["brand"]),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 8), ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
            ("LEFTPADDING", (0, 0), (-1, -1), 10),
        ]))
        return t

    def chart():
        ch = rep.chart
        if not ch or not ch["values"]:
            return None
        labels = [_ascii(x)[:24] for x in ch["labels"]]
        n = len(labels)
        if ch.get("horizontal", True):
            h = max(70, 22 * n + 20)
            d = Drawing(width, h)
            bc = HorizontalBarChart()
            bc.x, bc.y, bc.width, bc.height = 120, 10, width - 200, h - 20
            bc.data = [list(reversed(ch["values"]))]
            bc.categoryAxis.categoryNames = list(reversed(labels))
            bc.barLabelFormat = lambda v: f"Rs. {v:,.0f}"
            bc.barLabels.nudge = 26
            bc.barLabels.fontSize = 8
            bc.barLabels.fillColor = c["ink"]
        else:
            h = 170
            d = Drawing(width, h)
            bc = VerticalBarChart()
            bc.x, bc.y, bc.width, bc.height = 55, 22, width - 70, h - 40
            bc.data = [ch["values"]]
            bc.categoryAxis.categoryNames = labels
            bc.valueAxis.labelTextFormat = lambda v: f"{v:,.0f}"
        bc.barSpacing = 3
        bc.bars.strokeColor = None
        if ch.get("horizontal", True):
            for i in range(n):  # one soft colour per category
                bc.bars[(0, i)].fillColor = series[(n - 1 - i) % len(series)]
        else:  # time series: one calm colour, the highest bar picked out
            top = max(range(n), key=lambda i: ch["values"][i])
            for i in range(n):
                bc.bars[(0, i)].fillColor = c["brand"] if i == top else colors.HexColor("#9CC5BC")
        bc.valueAxis.valueMin = 0
        bc.valueAxis.visible = not ch.get("horizontal", True)
        bc.valueAxis.strokeColor = c["line"]
        bc.valueAxis.labels.fontSize = 7.5
        bc.valueAxis.labels.fillColor = c["muted"]
        bc.valueAxis.visibleGrid = not ch.get("horizontal", True)
        bc.valueAxis.gridStrokeColor = c["line"]
        bc.categoryAxis.strokeColor = c["line"]
        bc.categoryAxis.labels.fontSize = 8.5
        bc.categoryAxis.labels.fillColor = c["ink"]
        d.add(bc)
        d.add(String(0, h - 2, "", fontSize=1))  # keeps the drawing's top margin
        return KeepTogether([p(ch["title"], st["h2"]), d])

    def decorate(canvas, doc):
        # Soft header band with the app name and a quiet footer with page numbers on every page.
        canvas.saveState()
        w, h = page
        canvas.setFillColor(c["brand"])
        canvas.rect(0, h - 9 * mm, w, 9 * mm, stroke=0, fill=1)
        canvas.setFillColor(colors.white)
        canvas.setFont("Helvetica-Bold", 9.5)
        canvas.drawString(margin, h - 6 * mm, "Household Expenses")
        canvas.setFont("Helvetica", 8.5)
        canvas.drawRightString(w - margin, h - 6 * mm, generated)
        canvas.setStrokeColor(c["line"])
        canvas.setLineWidth(0.5)
        canvas.line(margin, 11 * mm, w - margin, 11 * mm)
        canvas.setFillColor(c["muted"])
        canvas.setFont("Helvetica", 8)
        canvas.drawString(margin, 7 * mm, _ascii(f"{rep.title}  |  {rep.subtitle}")[:110])
        canvas.drawRightString(w - margin, 7 * mm, f"Page {doc.page}")
        canvas.restoreState()

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=page, leftMargin=margin, rightMargin=margin, topMargin=16 * mm,
                            bottomMargin=16 * mm, title=_ascii(rep.title), author="Household Expenses")
    story = [p(rep.title, st["title"]), Spacer(1, 3), p(rep.subtitle, st["sub"]), Spacer(1, 7 * mm)]
    if (k := kpi_cards()) is not None:
        story += [k, Spacer(1, 7 * mm)]
    if (g := chart()) is not None:
        story += [g, Spacer(1, 6 * mm)]
    detail = "Details" if rep.sections or rep.chart else ""
    if detail:
        story.append(p(detail, st["h2"]))
    rows = rep.rows or [["No entries for this period"] + [""] * (len(rep.columns) - 1)]
    story.append(table(rep.columns, rows, rep.totals if rep.rows else None, rep.money_columns))
    for sec in rep.sections:
        money = {1} if len(sec["columns"]) > 1 and "Amount" in sec["columns"][1] else set()
        body = sec["rows"] or [["-"] * len(sec["columns"])]
        story += [Spacer(1, 6 * mm), KeepTogether([p(sec["title"], st["h2"]), table(sec["columns"], body, None, money)])]
    doc.build(story, onFirstPage=decorate, onLaterPages=decorate)
    return buf.getvalue()


def download_name(title: str, at=None) -> str:
    """File name for a download: <report>_<Month>_<DD-MM-YYYY>_<hh-mmAM>_IST (no characters Windows rejects),
    e.g. monthly-report_December_07-12-2026_02-48PM_IST."""
    at = at or now_local()
    slug = "-".join("".join(c if c.isalnum() else " " for c in title.lower()).split())[:60] or "report"
    return f"{slug}_{at:%B}_{at:%d-%m-%Y}_{at:%I-%M%p}_IST"


async def render(rep: Report, fmt: str) -> tuple[bytes, str, str]:
    if fmt not in FORMATS:
        raise ValidationFailed("Format must be csv, xlsx, pdf or json.")
    name = download_name(rep.title)
    if fmt == "csv":
        return to_csv(rep), "text/csv; charset=utf-8", f"{name}.csv"
    if fmt == "xlsx":
        return (await asyncio.to_thread(to_xlsx, rep),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", f"{name}.xlsx")
    if fmt == "pdf":
        return await asyncio.to_thread(to_pdf, rep), "application/pdf", f"{name}.pdf"
    raise ValidationFailed("Unsupported format")

