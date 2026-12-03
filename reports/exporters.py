"""
Branded PDF (ReportLab) and Excel `.xlsx` (OpenPyXL) Exporters for G-10 Reports.

Every report uses exact `Decimal` values in calculations; formatted as `Ksh #,##0.00`
for PDF tables and native numeric currency cells (`#,##0.00`) in Excel workbooks.
"""

from datetime import date, datetime
from decimal import Decimal
from io import BytesIO
import os
from pathlib import Path
from typing import Any

from django.conf import settings
from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, LETTER, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


G10_PRIMARY_HEX = "0B1F4D"
G10_ACCENT_HEX = "EFF6FF"
G10_BORDER_HEX = "CBD5E1"
G10_PRIMARY_RL = colors.HexColor(f"#{G10_PRIMARY_HEX}")
G10_ACCENT_RL = colors.HexColor(f"#{G10_ACCENT_HEX}")
G10_BORDER_RL = colors.HexColor(f"#{G10_BORDER_HEX}")


def _safe_sys_settings():
    try:
        from core.system_settings_services import get_system_settings

        return get_system_settings()
    except Exception:
        return None


def _get_pdf_logo(size_mm: float = 13.0, sys_cfg=None):
    if sys_cfg is not None:
        field_file = getattr(sys_cfg, "logo", None)
        if field_file and getattr(field_file, "name", ""):
            try:
                path = field_file.path
                if path and os.path.exists(path):
                    return Image(path, width=size_mm * mm, height=size_mm * mm, kind="proportional")
            except Exception:
                pass
    logo_path = Path(settings.BASE_DIR) / "static" / "img" / "g10-logo-192.png"
    if logo_path.exists():
        return Image(str(logo_path), width=size_mm * mm, height=size_mm * mm)
    return ""


def _fmt_pdf_cell(val: Any, currency_symbol: str | None = None) -> str:
    sym = currency_symbol or settings.CURRENCY_SYMBOL
    if val is None or val == "":
        return "—"
    if isinstance(val, Decimal):
        return f"{sym} {val:,.2f}"
    if isinstance(val, datetime):
        return val.strftime("%d %b %Y %H:%M")
    if isinstance(val, date):
        return val.strftime("%d %b %Y")
    return str(val)


def render_report_pdf(
    *,
    title: str,
    subtitle: str,
    summary_items: list[tuple[str, Any]] | None = None,
    sections: list[dict] | None = None,
    landscape_mode: bool = True,
) -> bytes:
    """
    Generate a clean, branded ReportLab PDF document using live System Settings.

    Each item in `sections` is:
    `{"heading": str, "headers": list[str], "rows": list[list[Any]], "money_cols": set[int]}`
    """
    sys_cfg = _safe_sys_settings()
    group_name = sys_cfg.group_name if sys_cfg and sys_cfg.group_name else settings.GROUP_NAME
    group_location = sys_cfg.location_display if sys_cfg and sys_cfg.location_display else settings.GROUP_LOCATION
    postal_address = sys_cfg.postal_address if sys_cfg and sys_cfg.postal_address else ""
    currency_sym = sys_cfg.currency_symbol if sys_cfg and sys_cfg.currency_symbol else settings.CURRENCY_SYMBOL
    primary_hex = (sys_cfg.primary_color if sys_cfg and sys_cfg.primary_color else "#0B1F4D")
    secondary_hex = (sys_cfg.secondary_color if sys_cfg and sys_cfg.secondary_color else "#2563EB")
    footer_text = sys_cfg.report_footer_text if sys_cfg and sys_cfg.report_footer_text else f"{group_name} — {group_location}"
    primary_rl = colors.HexColor(primary_hex)
    secondary_rl = colors.HexColor(secondary_hex)

    base_size = LETTER if (sys_cfg and sys_cfg.default_paper_size == "LETTER") else A4
    buf = BytesIO()
    page_size = landscape(base_size) if landscape_mode else base_size
    doc = SimpleDocTemplate(
        buf,
        pagesize=page_size,
        leftMargin=14 * mm,
        rightMargin=14 * mm,
        topMargin=14 * mm,
        bottomMargin=14 * mm,
        title=f"{group_name} — {title}",
        author=group_name,
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "G10Title",
        parent=styles["Heading1"],
        fontSize=15,
        textColor=colors.white,
        leading=18,
        spaceAfter=2,
    )
    sub_style = ParagraphStyle(
        "G10Sub",
        parent=styles["Normal"],
        fontSize=9,
        textColor=colors.HexColor("#DBEAFE"),
        leading=12,
    )
    sec_style = ParagraphStyle(
        "G10Section",
        parent=styles["Heading2"],
        fontSize=11,
        textColor=primary_rl,
        spaceBefore=8,
        spaceAfter=4,
    )
    cell_style = ParagraphStyle(
        "G10Cell",
        parent=styles["Normal"],
        fontSize=8,
        leading=10,
    )
    hdr_style = ParagraphStyle(
        "G10Hdr",
        parent=styles["Normal"],
        fontSize=8,
        leading=10,
        textColor=colors.white,
        fontName="Helvetica-Bold",
    )

    elements: list[Any] = []
    usable_w = page_size[0] - 28 * mm

    # Optional uploaded full-width PDF letterhead banner
    if sys_cfg is not None:
        lh = getattr(sys_cfg, "pdf_letterhead", None)
        if lh and getattr(lh, "name", ""):
            try:
                if lh.path and os.path.exists(lh.path):
                    elements.append(Image(lh.path, width=usable_w, height=24 * mm, kind="proportional"))
                    elements.append(Spacer(1, 3 * mm))
            except Exception:
                pass

    # Branded Header Banner with Live Organization Logo & Colors
    logo_img = _get_pdf_logo(13.0, sys_cfg=sys_cfg)
    loc_line = f"{group_location}" + (f" &bull; {postal_address}" if postal_address else "")
    if logo_img:
        banner = Table(
            [
                [
                    logo_img,
                    Paragraph(
                        f"{group_name} — {title}<br/>"
                        f"<font size='8.5' color='#DBEAFE'>{loc_line} &bull; {subtitle} &bull; Generated {timezone.localtime(timezone.now()).strftime('%d %b %Y %H:%M')}</font>",
                        title_style,
                    ),
                ]
            ],
            colWidths=[18 * mm, usable_w - 18 * mm],
        )
    else:
        banner = Table(
            [
                [Paragraph(f"{group_name} — {title}", title_style)],
                [
                    Paragraph(
                        f"{loc_line} &bull; {subtitle} &bull; Generated {timezone.localtime(timezone.now()).strftime('%d %b %Y %H:%M')}",
                        sub_style,
                    )
                ],
            ],
            colWidths=[usable_w],
        )
    banner.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), primary_rl),
                ("LINEBELOW", (0, -1), (-1, -1), 2.0, secondary_rl),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 9),
                ("RIGHTPADDING", (0, 0), (-1, -1), 9),
                ("TOPPADDING", (0, 0), (-1, 0), 8),
                ("BOTTOMPADDING", (0, -1), (-1, -1), 8),
            ]
        )
    )
    elements.append(banner)
    elements.append(Spacer(1, 5 * mm))

    # Optional KPI Summary Grid (2 pairs per row)
    if summary_items:
        kv_rows: list[list[Any]] = []
        pair_row: list[Any] = []
        for label, val in summary_items:
            pair_row.extend(
                [
                    Paragraph(f"<b>{label}</b>", cell_style),
                    Paragraph(_fmt_pdf_cell(val, currency_sym), cell_style),
                ]
            )
            if len(pair_row) == 4:
                kv_rows.append(pair_row)
                pair_row = []
        if pair_row:
            pair_row.extend(["", ""])
            kv_rows.append(pair_row)

        kv_table = Table(
            kv_rows,
            colWidths=[usable_w * 0.22, usable_w * 0.28, usable_w * 0.22, usable_w * 0.28],
        )
        kv_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (0, -1), G10_ACCENT_RL),
                    ("BACKGROUND", (2, 0), (2, -1), G10_ACCENT_RL),
                    ("GRID", (0, 0), (-1, -1), 0.4, G10_BORDER_RL),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 6),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ]
            )
        )
        elements.append(kv_table)
        elements.append(Spacer(1, 4 * mm))

    # Data Sections
    for sec in sections or []:
        elements.append(Paragraph(sec["heading"], sec_style))
        headers = sec["headers"]
        raw_rows = sec["rows"]
        money_cols = set(sec.get("money_cols") or set())
        num_cols = max(1, len(headers))

        table_data: list[list[Any]] = [[Paragraph(str(h), hdr_style) for h in headers]]
        if raw_rows:
            for r in raw_rows:
                row_cells = []
                for idx, val in enumerate(r):
                    txt = _fmt_pdf_cell(val, currency_sym)
                    if idx in money_cols or isinstance(val, Decimal):
                        st = ParagraphStyle(
                            f"R_{idx}",
                            parent=cell_style,
                            alignment=2,  # RIGHT
                        )
                        row_cells.append(Paragraph(txt, st))
                    else:
                        row_cells.append(Paragraph(txt, cell_style))
                table_data.append(row_cells)
        else:
            empty_row = [Paragraph("No records found.", cell_style)] + [""] * (num_cols - 1)
            table_data.append(empty_row)

        col_w = usable_w / num_cols
        tbl = Table(table_data, colWidths=[col_w] * num_cols, repeatRows=1)
        tbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), primary_rl),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
                    ("GRID", (0, 0), (-1, -1), 0.35, G10_BORDER_RL),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 5),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ]
            )
        )
        elements.append(tbl)
        elements.append(Spacer(1, 4 * mm))

    if footer_text:
        elements.append(Spacer(1, 2 * mm))
        elements.append(
            Paragraph(
                f"<font size='7.5' color='#64748B'>{footer_text}</font>",
                ParagraphStyle("G10Footer", parent=cell_style, alignment=1),
            )
        )

    doc.build(elements)
    return buf.getvalue()


def render_report_excel(
    *,
    title: str,
    subtitle: str,
    sheets: list[dict],
) -> bytes:
    """
    Generate a genuine Microsoft Excel `.xlsx` workbook via OpenPyXL using live System Settings.

    Each item in `sheets` is:
    `{"name": str, "headers": list[str], "rows": list[list[Any]], "summary_items": optional list[tuple[str, Any]]}`
    """
    sys_cfg = _safe_sys_settings()
    group_name = sys_cfg.group_name if sys_cfg and sys_cfg.group_name else settings.GROUP_NAME
    group_location = sys_cfg.location_display if sys_cfg and sys_cfg.location_display else settings.GROUP_LOCATION
    primary_hex = (
        sys_cfg.primary_color.lstrip("#").upper()
        if sys_cfg and sys_cfg.primary_color
        else G10_PRIMARY_HEX
    )

    wb = Workbook()
    # Remove default sheet so we create clean named sheets
    wb.remove(wb.active)

    title_fill = PatternFill("solid", fgColor=primary_hex)
    sub_fill = PatternFill("solid", fgColor=G10_ACCENT_HEX)
    hdr_fill = PatternFill("solid", fgColor=primary_hex)
    title_font = Font(name="Calibri", size=13, bold=True, color="FFFFFF")
    hdr_font = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
    bold_font = Font(name="Calibri", size=10, bold=True, color="0F172A")
    body_font = Font(name="Calibri", size=10, color="1E293B")
    thin_side = Side(border_style="thin", color=G10_BORDER_HEX)
    cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    for sheet_spec in sheets:
        raw_name = (sheet_spec.get("name") or "Report")[:31]
        safe_name = "".join(ch for ch in raw_name if ch not in r"[]:*?/\\") or "Report"
        ws = wb.create_sheet(title=safe_name)

        headers = sheet_spec.get("headers") or []
        rows = sheet_spec.get("rows") or []
        summary_items = sheet_spec.get("summary_items") or []
        col_count = max(2, len(headers))

        # Banner row 1 & subtitle row 2
        ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=col_count)
        ws.cell(row=1, column=1, value=f"{group_name} — {title}").font = title_font
        ws.cell(row=1, column=1).fill = title_fill
        ws.cell(row=1, column=1).alignment = Alignment(vertical="center", horizontal="left")
        ws.row_dimensions[1].height = 24

        ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=col_count)
        ws.cell(row=2, column=1, value=f"{group_location} | {subtitle}").font = bold_font
        ws.cell(row=2, column=1).fill = sub_fill
        ws.row_dimensions[2].height = 18

        cur_row = 4

        # Optional summary block
        if summary_items:
            for k, v in summary_items:
                c1 = ws.cell(row=cur_row, column=1, value=str(k))
                c1.font = bold_font
                c1.fill = sub_fill
                c1.border = cell_border
                c2 = ws.cell(
                    row=cur_row,
                    column=2,
                    value=float(v) if isinstance(v, Decimal) else (v.strftime("%Y-%m-%d") if isinstance(v, date) else v),
                )
                c2.font = body_font
                c2.border = cell_border
                if isinstance(v, Decimal):
                    c2.number_format = "#,##0.00"
                    c2.alignment = Alignment(horizontal="right")
                cur_row += 1
            cur_row += 1

        # Data table header
        if headers:
            header_row_idx = cur_row
            for col_idx, h in enumerate(headers, start=1):
                cell = ws.cell(row=header_row_idx, column=col_idx, value=str(h))
                cell.font = hdr_font
                cell.fill = hdr_fill
                cell.border = cell_border
                cell.alignment = Alignment(horizontal="left", vertical="center")
            ws.row_dimensions[header_row_idx].height = 20
            ws.freeze_panes = f"A{header_row_idx + 1}"
            cur_row += 1

            for r in rows:
                for col_idx, val in enumerate(r, start=1):
                    if isinstance(val, Decimal):
                        cell = ws.cell(row=cur_row, column=col_idx, value=float(val))
                        cell.number_format = "#,##0.00"
                        cell.alignment = Alignment(horizontal="right")
                    elif isinstance(val, datetime):
                        cell = ws.cell(row=cur_row, column=col_idx, value=val.strftime("%Y-%m-%d %H:%M"))
                    elif isinstance(val, date):
                        cell = ws.cell(row=cur_row, column=col_idx, value=val.strftime("%Y-%m-%d"))
                    else:
                        cell = ws.cell(row=cur_row, column=col_idx, value="" if val is None else str(val))
                    cell.font = body_font
                    cell.border = cell_border
                cur_row += 1

        # Auto-fit column widths cleanly
        for col_idx in range(1, col_count + 1):
            col_letter = get_column_letter(col_idx)
            max_len = 12
            for row_idx in range(3, ws.max_row + 1):
                val = ws.cell(row=row_idx, column=col_idx).value
                if val is not None:
                    max_len = max(max_len, min(48, len(str(val)) + 3))
            ws.column_dimensions[col_letter].width = max_len

    out = BytesIO()
    wb.save(out)
    return out.getvalue()

