"""Printable numbered Treasurer PDF receipt generator using ReportLab."""

from io import BytesIO
import os
from pathlib import Path

from django.conf import settings
from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, LETTER
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from contributions.models import ContributionReceipt
from contributions.services import get_member_total_shares
from core.constants import ConstitutionKey
from core.services import get_text_setting


def _safe_sys_settings():
    try:
        from core.system_settings_services import get_system_settings

        return get_system_settings()
    except Exception:
        return None


def _get_g10_logo_image(size_mm: float = 14.0, sys_cfg=None):
    if sys_cfg is not None:
        for attr in ("logo",):
            field_file = getattr(sys_cfg, attr, None)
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


def _get_letterhead_image(width_mm: float = 174.0, sys_cfg=None):
    if sys_cfg is None:
        return None
    field_file = getattr(sys_cfg, "pdf_letterhead", None)
    if field_file and getattr(field_file, "name", ""):
        try:
            path = field_file.path
            if path and os.path.exists(path):
                return Image(path, width=width_mm * mm, height=26 * mm, kind="proportional")
        except Exception:
            return None
    return None


def render_receipt_pdf(receipt: ContributionReceipt) -> bytes:
    """
    Generate an official, printable PDF Treasurer receipt for `receipt`,
    using live organization identity, branding, currency, and paper size from System Settings.
    """
    sys_cfg = _safe_sys_settings()
    group_name = (sys_cfg.group_name if sys_cfg and sys_cfg.group_name else settings.GROUP_NAME)
    group_location = (sys_cfg.location_display if sys_cfg and sys_cfg.location_display else settings.GROUP_LOCATION)
    postal_address = (sys_cfg.postal_address if sys_cfg and sys_cfg.postal_address else "")
    formation_date = (
        sys_cfg.date_of_formation.strftime("%d %B %Y")
        if sys_cfg and sys_cfg.date_of_formation
        else settings.GROUP_FORMATION_DATE
    )
    currency_code = (sys_cfg.currency_code if sys_cfg and sys_cfg.currency_code else settings.CURRENCY_CODE)
    sym = (sys_cfg.currency_symbol if sys_cfg and sys_cfg.currency_symbol else settings.CURRENCY_SYMBOL)
    primary_hex = (sys_cfg.primary_color if sys_cfg and sys_cfg.primary_color else "#0B1F4D")
    secondary_hex = (sys_cfg.secondary_color if sys_cfg and sys_cfg.secondary_color else "#2563EB")
    footer_text = (
        sys_cfg.report_footer_text
        if sys_cfg and sys_cfg.report_footer_text
        else f"{group_name}, {group_location}"
    )
    paper_size = LETTER if (sys_cfg and sys_cfg.default_paper_size == "LETTER") else A4

    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=paper_size,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
        title=f"Receipt {receipt.receipt_number}",
        author=group_name,
    )

    styles = getSampleStyleSheet()
    primary = colors.HexColor(primary_hex)
    accent_line = colors.HexColor(secondary_hex)
    muted = colors.HexColor("#475569")
    light_bg = colors.HexColor("#F1F5F9")

    title_style = ParagraphStyle(
        "G10Title",
        parent=styles["Heading1"],
        fontName="Helvetica-Bold",
        fontSize=15,
        leading=19,
        textColor=colors.white,
    )
    subtitle_style = ParagraphStyle(
        "G10Subtitle",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9,
        leading=12,
        textColor=colors.HexColor("#DBEAFE"),
    )
    label_style = ParagraphStyle(
        "G10Label",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=9,
        textColor=muted,
    )
    normal_style = ParagraphStyle(
        "G10Normal",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9.5,
        leading=13,
        textColor=colors.HexColor("#0F172A"),
    )
    right_bold_style = ParagraphStyle(
        "G10RightBold",
        parent=normal_style,
        fontName="Helvetica-Bold",
        alignment=2,
    )

    elements = []
    bank_name = (
        f"{sys_cfg.main_bank_name} {sys_cfg.main_bank_branch}".strip()
        if sys_cfg and sys_cfg.main_bank_name
        else get_text_setting(ConstitutionKey.BANK_ACCOUNT_INSTITUTION)
    )
    letterhead_img = _get_letterhead_image(174.0, sys_cfg=sys_cfg)
    if letterhead_img:
        elements.append(letterhead_img)
        elements.append(Spacer(1, 3 * mm))
    logo_img = _get_g10_logo_image(14.5, sys_cfg=sys_cfg)
    postal_part = f" &bull; {postal_address}" if postal_address else ""

    # Branded Header Banner with Live Organization Logo & Colors
    header_table = Table(
        [
            [
                logo_img,
                Paragraph(
                    f"{group_name.upper()}<br/>"
                    f"<font size='8.5' color='#DBEAFE'>{group_location}{postal_part} &bull; Formed {formation_date} &bull; Bank: {bank_name}</font>",
                    title_style,
                ),
                Paragraph(
                    f"<b>OFFICIAL TREASURER RECEIPT</b><br/>"
                    f"<font size='11'><b>{receipt.receipt_number}</b></font><br/>"
                    f"<font size='8.5' color='#DBEAFE'>Date: {receipt.receipt_date.strftime('%d %b %Y')}</font>",
                    ParagraphStyle(
                        "HdrRight",
                        parent=subtitle_style,
                        alignment=2,
                        textColor=colors.white,
                    ),
                ),
            ],
        ],
        colWidths=[20 * mm, 92 * mm, 62 * mm],
    )
    header_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), primary),
                ("LINEBELOW", (0, 0), (-1, 0), 2.5, accent_line),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ("TOPPADDING", (0, 0), (-1, -1), 9),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ]
        )
    )
    elements.append(header_table)
    elements.append(Spacer(1, 8 * mm))

    # Member & Payment Metadata
    member = receipt.member
    meta_table = Table(
        [
            [
                Paragraph("RECEIVED FROM", label_style),
                Paragraph(f"<b>{member.full_name}</b> ({member.member_number})", normal_style),
                Paragraph("PAYMENT METHOD", label_style),
                Paragraph(receipt.get_payment_method_display(), normal_style),
            ],
            [
                Paragraph("PHONE / EMAIL", label_style),
                Paragraph(f"{member.phone} | {member.email}", normal_style),
                Paragraph("REFERENCE NO.", label_style),
                Paragraph(receipt.payment_reference or "—", normal_style),
            ],
            [
                Paragraph("CATEGORY", label_style),
                Paragraph(member.get_membership_type_display(), normal_style),
                Paragraph("CURRENCY", label_style),
                Paragraph(f"{currency_code} ({sym})", normal_style),
            ],
        ],
        colWidths=[30 * mm, 64 * mm, 32 * mm, 48 * mm],
    )
    meta_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), light_bg),
                ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#d2ddd9")),
                ("INNERGRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#e2e8e5")),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ]
        )
    )
    elements.append(meta_table)
    elements.append(Spacer(1, 7 * mm))

    # Itemized Breakdown Table
    rows = [
        [
            Paragraph("<b>#</b>", normal_style),
            Paragraph("<b>Description</b>", normal_style),
            Paragraph("<b>Period</b>", normal_style),
            Paragraph(f"<b>Amount ({currency_code})</b>", right_bold_style),
        ]
    ]
    entries = list(receipt.ledger_entries.all().order_by("id"))
    for idx, entry in enumerate(entries, start=1):
        rows.append(
            [
                Paragraph(str(idx), normal_style),
                Paragraph(entry.description, normal_style),
                Paragraph(entry.period_label, normal_style),
                Paragraph(
                    f"{sym} {entry.amount:,.2f}",
                    ParagraphStyle("AmtRight", parent=normal_style, alignment=2),
                ),
            ]
        )

    rows.append(
        [
            "",
            Paragraph("<b>TOTAL RECEIVED</b>", normal_style),
            "",
            Paragraph(f"<b>{sym} {receipt.total_amount:,.2f}</b>", right_bold_style),
        ]
    )

    items_table = Table(rows, colWidths=[12 * mm, 96 * mm, 28 * mm, 38 * mm])
    items_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#EFF6FF")),
                ("BACKGROUND", (0, -1), (-1, -1), light_bg),
                ("LINEABOVE", (0, 0), (-1, 0), 1, primary),
                ("LINEBELOW", (0, 0), (-1, 0), 1, primary),
                ("LINEABOVE", (0, -1), (-1, -1), 1, primary),
                ("LINEBELOW", (0, -1), (-1, -1), 1.5, primary),
                ("INNERGRID", (0, 1), (-1, -2), 0.25, colors.HexColor("#e2e8e5")),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ]
        )
    )
    elements.append(items_table)
    elements.append(Spacer(1, 6 * mm))

    # Share Capital Snapshot & Notes
    shares_as_of_receipt = get_member_total_shares(member, as_of_date=receipt.receipt_date)
    elements.append(
        Paragraph(
            f"<b>Member Share Capital (as of {receipt.receipt_date.strftime('%d %b %Y')}):</b> "
            f"{sym} {shares_as_of_receipt:,.2f}",
            normal_style,
        )
    )
    if receipt.notes:
        elements.append(Spacer(1, 2 * mm))
        elements.append(Paragraph(f"<b>Notes:</b> {receipt.notes}", normal_style))

    elements.append(Spacer(1, 14 * mm))

    # Treasurer Sign-Off Block
    treasurer_name = receipt.issued_by.display_name if receipt.issued_by else "Treasurer"
    generated_eat = timezone.localtime(timezone.now()).strftime("%d %b %Y %H:%M EAT")
    sig_table = Table(
        [
            [
                Paragraph(
                    f"<b>Issued By (Treasurer):</b> {treasurer_name}<br/>"
                    f"<font size='8' color='#52606d'>Role: {receipt.issued_by.get_role_display()}</font>",
                    normal_style,
                ),
                Paragraph(
                    "____________________________________<br/>"
                    "<font size='8' color='#52606d'>Treasurer Signature &amp; Official Stamp</font>",
                    ParagraphStyle("SigRight", parent=normal_style, alignment=2),
                ),
            ]
        ],
        colWidths=[87 * mm, 87 * mm],
    )
    sig_table.setStyle(
        TableStyle(
            [
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("VALIGN", (0, 0), (-1, -1), "BOTTOM"),
            ]
        )
    )
    elements.append(sig_table)
    elements.append(Spacer(1, 8 * mm))
    elements.append(
        Paragraph(
            f"<font size='8' color='#52606d'>Computer-generated numbered receipt ({receipt.receipt_number}) &bull; "
            f"Printed {generated_eat} &bull; {footer_text}.</font>",
            ParagraphStyle("Footer", parent=normal_style, alignment=1),
        )
    )

    doc.build(elements)
    pdf_bytes = buffer.getvalue()
    buffer.close()
    return pdf_bytes

