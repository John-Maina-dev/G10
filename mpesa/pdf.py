"""Official branded PDF receipt generator for M-Pesa payments (delegates to ContributionReceipt PDF when linked)."""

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

from contributions.pdf import render_receipt_pdf
from mpesa.models import MpesaTransaction


def render_mpesa_receipt_pdf(tx: MpesaTransaction) -> bytes:
    """
    Generate an official numbered PDF receipt for a confirmed `MpesaTransaction`.

    - If linked to a `ContributionReceipt`, renders the official Treasurer Receipt PDF.
    - Otherwise (Loan Repayment, Fine Payment, Project Contribution, Advance Credit),
      renders a branded ReportLab M-Pesa Payment Receipt PDF using live System Settings.
    """
    if tx.contribution_receipt_id:
        return render_receipt_pdf(tx.contribution_receipt)

    try:
        from core.system_settings_services import get_system_settings

        sys_cfg = get_system_settings()
    except Exception:
        sys_cfg = None

    group_name = sys_cfg.group_name if sys_cfg and sys_cfg.group_name else settings.GROUP_NAME
    group_location = sys_cfg.location_display if sys_cfg and sys_cfg.location_display else settings.GROUP_LOCATION
    postal_address = sys_cfg.postal_address if sys_cfg and sys_cfg.postal_address else ""
    currency_code = sys_cfg.currency_code if sys_cfg and sys_cfg.currency_code else settings.CURRENCY_CODE
    sym = sys_cfg.currency_symbol if sys_cfg and sys_cfg.currency_symbol else settings.CURRENCY_SYMBOL
    primary_hex = sys_cfg.primary_color if sys_cfg and sys_cfg.primary_color else "#0B1F4D"
    secondary_hex = sys_cfg.secondary_color if sys_cfg and sys_cfg.secondary_color else "#2563EB"
    footer_text = sys_cfg.report_footer_text if sys_cfg and sys_cfg.report_footer_text else f"{group_name}, {group_location}"
    paper_size = LETTER if (sys_cfg and sys_cfg.default_paper_size == "LETTER") else A4

    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=paper_size,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
        title=f"M-Pesa Receipt {tx.official_receipt_code}",
        author=group_name,
    )
    styles = getSampleStyleSheet()
    primary = colors.HexColor(primary_hex)
    accent = colors.HexColor(secondary_hex)
    normal = ParagraphStyle("MpNormal", parent=styles["Normal"], fontSize=9.5, leading=13)
    title_st = ParagraphStyle("MpTitle", parent=styles["Heading1"], fontSize=14, leading=18, textColor=colors.white)
    hdr_right = ParagraphStyle("MpHdrR", parent=normal, alignment=2, textColor=colors.white, fontSize=9)

    logo = ""
    if sys_cfg and getattr(sys_cfg, "logo", None) and sys_cfg.logo.name:
        try:
            if os.path.exists(sys_cfg.logo.path):
                logo = Image(sys_cfg.logo.path, width=14 * mm, height=14 * mm, kind="proportional")
        except Exception:
            logo = ""
    if not logo:
        default_logo = Path(settings.BASE_DIR) / "static" / "img" / "g10-logo-192.png"
        if default_logo.exists():
            logo = Image(str(default_logo), width=14 * mm, height=14 * mm)

    tx_time = (
        timezone.localtime(tx.transaction_date).strftime("%d %b %Y %H:%M")
        if tx.transaction_date
        else timezone.localtime(tx.created_at).strftime("%d %b %Y %H:%M")
    )
    sandbox_tag = " [SANDBOX TEST]" if tx.is_sandbox else ""

    elements = []
    header = Table(
        [
            [
                logo,
                Paragraph(
                    f"{group_name.upper()}<br/>"
                    f"<font size='8.5' color='#DBEAFE'>{group_location}"
                    + (f" &bull; {postal_address}" if postal_address else "")
                    + "</font>",
                    title_st,
                ),
                Paragraph(
                    f"<b>OFFICIAL M-PESA RECEIPT{sandbox_tag}</b><br/>"
                    f"<b>{tx.official_receipt_code}</b><br/>"
                    f"<font size='8' color='#DBEAFE'>{tx_time}</font>",
                    hdr_right,
                ),
            ]
        ],
        colWidths=[20 * mm, 92 * mm, 62 * mm],
    )
    header.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), primary),
                ("LINEBELOW", (0, 0), (-1, 0), 2.5, accent),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ("TOPPADDING", (0, 0), (-1, -1), 8),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
            ]
        )
    )
    elements.append(header)
    elements.append(Spacer(1, 8 * mm))

    member_str = (
        f"{tx.member.full_name} ({tx.member.member_number})"
        if tx.member_id
        else (tx.payer_name or tx.phone_number)
    )
    rows = [
        [Paragraph("<b>Received From</b>", normal), Paragraph(member_str, normal)],
        [Paragraph("<b>M-Pesa Receipt Number</b>", normal), Paragraph(f"<b>{tx.mpesa_receipt_number or '—'}</b>", normal)],
        [Paragraph("<b>M-Pesa Phone</b>", normal), Paragraph(tx.phone_number, normal)],
        [Paragraph("<b>Channel</b>", normal), Paragraph(tx.get_channel_display(), normal)],
        [Paragraph("<b>Payment Purpose</b>", normal), Paragraph(tx.get_purpose_display(), normal)],
        [Paragraph("<b>Amount Received</b>", normal), Paragraph(f"<b>{sym} {tx.effective_amount:,.2f} ({currency_code})</b>", normal)],
    ]
    if tx.loan_repayment_id:
        lr = tx.loan_repayment
        rows.append(
            [
                Paragraph("<b>Loan Allocation</b>", normal),
                Paragraph(
                    f"{lr.loan.loan_number} — Penalty: {sym} {lr.penalty_portion:,.2f}, "
                    f"Interest: {sym} {lr.interest_portion:,.2f}, Principal: {sym} {lr.principal_portion:,.2f}",
                    normal,
                ),
            ]
        )
    if tx.fine_payment_id:
        rows.append(
            [
                Paragraph("<b>Fine Settled</b>", normal),
                Paragraph(f"{tx.fine_payment.fine.fine_number} ({tx.fine_payment.fine.get_fine_type_display()})", normal),
            ]
        )
    if tx.project_contribution_id:
        rows.append(
            [
                Paragraph("<b>Investment Project</b>", normal),
                Paragraph(f"{tx.project_contribution.project.project_code} — {tx.project_contribution.project.name}", normal),
            ]
        )
    if tx.is_advance_applied and tx.advance_amount > 0:
        rows.append(
            [
                Paragraph("<b>Advance Credit Applied</b>", normal),
                Paragraph(f"{sym} {tx.advance_amount:,.2f} (Overpayment surplus)", normal),
            ]
        )

    tbl = Table(rows, colWidths=[56 * mm, 118 * mm])
    tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#EFF6FF")),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
                ("LEFTPADDING", (0, 0), (-1, -1), 7),
                ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    elements.append(tbl)
    elements.append(Spacer(1, 10 * mm))
    elements.append(
        Paragraph(
            f"<font size='8' color='#64748B'>Automated M-Pesa Receipt &bull; Posted to M-Pesa Clearing Account (GL 1015) &bull; {footer_text}</font>",
            ParagraphStyle("MpFoot", parent=normal, alignment=1),
        )
    )

    doc.build(elements)
    return buf.getvalue()

