"""Printable Landscape A4 Official Member Certificate PDF Generator (signed by Chairperson & Secretary)."""

import os
from io import BytesIO
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, LETTER, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from governance.models import CertificateStatus, MemberCertificate


def _safe_sys_settings():
    try:
        from core.system_settings_services import get_system_settings

        return get_system_settings()
    except Exception:
        return None


def _make_border_drawer(page_size, primary_hex: str, secondary_hex: str):
    def _draw_certificate_border(canvas, doc):
        """Draw a formal double decorative border around the Landscape Membership Certificate."""
        width, height = page_size
        primary = colors.HexColor(primary_hex)
        accent = colors.HexColor(secondary_hex)

        canvas.saveState()
        canvas.setStrokeColor(primary)
        canvas.setLineWidth(4)
        canvas.rect(10 * mm, 10 * mm, width - 20 * mm, height - 20 * mm)

        canvas.setStrokeColor(accent)
        canvas.setLineWidth(1.5)
        canvas.rect(13.5 * mm, 13.5 * mm, width - 27 * mm, height - 27 * mm)

        canvas.setFillColor(primary)
        for x in (10 * mm, width - 15 * mm):
            for y in (10 * mm, height - 15 * mm):
                canvas.rect(x, y, 5 * mm, 5 * mm, fill=1, stroke=0)

        canvas.restoreState()

    return _draw_certificate_border


def _load_image_file(field_file, width_mm: float, height_mm: float) -> Image | None:
    if not field_file or not getattr(field_file, "name", ""):
        return None
    try:
        path = field_file.path
        if path and os.path.exists(path):
            return Image(path, width=width_mm * mm, height=height_mm * mm, kind="proportional")
    except Exception:
        return None
    return None


def _load_officer_signature_image(user, fallback_field=None) -> Image | None:
    """Return signing officer specimen signature, falling back to System Settings branding signature."""
    if user:
        profile = getattr(user, "member_profile", None)
        if profile and profile.signature:
            img = _load_image_file(profile.signature, 38, 14)
            if img is not None:
                return img
    if fallback_field is not None:
        return _load_image_file(fallback_field, 38, 14)
    return None


def render_member_certificate_pdf(certificate: MemberCertificate) -> bytes:
    """
    Generate an official, printable Landscape Membership Certificate PDF using live System Settings.

    Strictly requires `certificate.status == ISSUED` and BOTH Chairperson & Secretary signatures.
    """
    if certificate.status != CertificateStatus.ISSUED or not certificate.is_fully_signed:
        raise ValidationError(
            "Official PDF certificate can only be generated once signed by BOTH Chairperson and Secretary."
        )

    sys_cfg = _safe_sys_settings()
    group_name = sys_cfg.group_name if sys_cfg and sys_cfg.group_name else settings.GROUP_NAME
    short_name = sys_cfg.short_name if sys_cfg and sys_cfg.short_name else "G-10"
    group_location = sys_cfg.location_display if sys_cfg and sys_cfg.location_display else settings.GROUP_LOCATION
    formation_date = (
        sys_cfg.date_of_formation.strftime("%d %B %Y")
        if sys_cfg and sys_cfg.date_of_formation
        else settings.GROUP_FORMATION_DATE
    )
    sym = sys_cfg.currency_symbol if sys_cfg and sys_cfg.currency_symbol else settings.CURRENCY_SYMBOL
    primary_hex = sys_cfg.primary_color if sys_cfg and sys_cfg.primary_color else "#0B1F4D"
    secondary_hex = sys_cfg.secondary_color if sys_cfg and sys_cfg.secondary_color else "#2563EB"
    base_size = LETTER if (sys_cfg and sys_cfg.default_paper_size == "LETTER") else A4
    page_size = landscape(base_size)

    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=page_size,
        leftMargin=22 * mm,
        rightMargin=22 * mm,
        topMargin=20 * mm,
        bottomMargin=18 * mm,
        title=f"Membership Certificate {certificate.certificate_number}",
        author=group_name,
    )

    styles = getSampleStyleSheet()
    primary = colors.HexColor(primary_hex)
    gold = colors.HexColor(secondary_hex)
    dark = colors.HexColor("#0F172A")
    muted = colors.HexColor("#475569")

    group_hdr_style = ParagraphStyle(
        "CertGroupHdr",
        parent=styles["Heading1"],
        fontName="Helvetica-Bold",
        fontSize=19,
        leading=23,
        alignment=1,
        textColor=primary,
    )
    sub_hdr_style = ParagraphStyle(
        "CertSubHdr",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9.5,
        leading=13,
        alignment=1,
        textColor=muted,
    )
    cert_title_style = ParagraphStyle(
        "CertTitle",
        parent=styles["Heading1"],
        fontName="Helvetica-Bold",
        fontSize=24,
        leading=28,
        alignment=1,
        textColor=gold,
    )
    body_center_style = ParagraphStyle(
        "CertBody",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=11.5,
        leading=17,
        alignment=1,
        textColor=dark,
    )
    member_name_style = ParagraphStyle(
        "CertMemberName",
        parent=styles["Heading1"],
        fontName="Helvetica-Bold",
        fontSize=22,
        leading=26,
        alignment=1,
        textColor=primary,
    )
    sig_style = ParagraphStyle(
        "CertSig",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9.5,
        leading=13,
        alignment=1,
        textColor=dark,
    )
    seal_style = ParagraphStyle(
        "CertSeal",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=9,
        leading=12,
        alignment=1,
        textColor=primary,
    )

    member = certificate.member
    elements = []

    logo = _load_image_file(getattr(sys_cfg, "logo", None), 16, 16) if sys_cfg else None
    if logo is None:
        logo_path = Path(settings.BASE_DIR) / "static" / "img" / "g10-logo-192.png"
        if logo_path.exists():
            logo = Image(str(logo_path), width=16 * mm, height=16 * mm)
    if logo is not None:
        logo.hAlign = "CENTER"
        elements.append(logo)
        elements.append(Spacer(1, 2 * mm))

    elements.append(Paragraph(group_name.upper(), group_hdr_style))
    elements.append(
        Paragraph(
            f"{group_location} &bull; Formed {formation_date} &bull; "
            f"Certificate No: <b>{certificate.certificate_number}</b>",
            sub_hdr_style,
        )
    )
    elements.append(Spacer(1, 5 * mm))
    elements.append(Paragraph("CERTIFICATE OF MEMBERSHIP", cert_title_style))
    elements.append(Spacer(1, 4 * mm))
    elements.append(
        Paragraph("This is to proudly certify that", body_center_style)
    )
    elements.append(Spacer(1, 2 * mm))
    elements.append(Paragraph(member.full_name.upper(), member_name_style))
    elements.append(Spacer(1, 3 * mm))

    body_clause = (
        sys_cfg.certificate_body_text.replace("{group_name}", f"<b>{group_name}</b>")
        if sys_cfg and sys_cfg.certificate_body_text
        else f"is a duly registered member in good standing of <b>{group_name}</b>, subject to the Constitution and Rules of the Group."
    )
    elements.append(
        Paragraph(
            f"Member Number <b>{member.member_number}</b> &bull; National ID / Passport: <b>{member.id_number}</b><br/>"
            f"({member.get_membership_type_display()}) &mdash; {body_clause}<br/>"
            f"Admitted on <b>{member.date_joined.strftime('%d %B %Y')}</b>, "
            f"holding certified share capital of <b>{sym} {certificate.shares_snapshot:,.2f}</b> "
            f"as of <b>{certificate.issue_date.strftime('%d %B %Y')}</b>.",
            body_center_style,
        )
    )
    elements.append(Spacer(1, 12 * mm))

    # Dual Signatory Block: Chairperson (Left) | Group Seal (Center) | Secretary (Right)
    chair_img = _load_officer_signature_image(
        certificate.chairperson_user,
        fallback_field=getattr(sys_cfg, "chairperson_signature", None) if sys_cfg else None,
    )
    sec_img = _load_officer_signature_image(
        certificate.secretary_user,
        fallback_field=getattr(sys_cfg, "secretary_signature", None) if sys_cfg else None,
    )

    chair_sig_cell = chair_img if chair_img else Paragraph("<i>Digitally Signed</i>", sub_hdr_style)
    sec_sig_cell = sec_img if sec_img else Paragraph("<i>Digitally Signed</i>", sub_hdr_style)

    chair_signed_str = (
        certificate.chairperson_signed_at.strftime("%d %b %Y")
        if certificate.chairperson_signed_at
        else ""
    )
    sec_signed_str = (
        certificate.secretary_signed_at.strftime("%d %b %Y")
        if certificate.secretary_signed_at
        else ""
    )

    sig_table = Table(
        [
            [
                chair_sig_cell,
                Paragraph(
                    f"<b>{short_name.upper()} OFFICIAL SEAL</b><br/>"
                    f"<font size='8' color='#52606d'>{group_location}<br/>"
                    f"Issued {certificate.issue_date.strftime('%d %b %Y')}</font>",
                    seal_style,
                ),
                sec_sig_cell,
            ],
            [
                Paragraph(
                    f"___________________________________<br/>"
                    f"<b>{certificate.chairperson_name}</b><br/>"
                    f"<font size='8.5' color='#52606d'>Chairperson &bull; Signed {chair_signed_str}</font>",
                    sig_style,
                ),
                "",
                Paragraph(
                    f"___________________________________<br/>"
                    f"<b>{certificate.secretary_name}</b><br/>"
                    f"<font size='8.5' color='#52606d'>Secretary &bull; Signed {sec_signed_str}</font>",
                    sig_style,
                ),
            ],
        ],
        colWidths=[92 * mm, 68 * mm, 92 * mm],
    )
    sig_table.setStyle(
        TableStyle(
            [
                ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("BOX", (1, 0), (1, 0), 1.2, gold),
                ("BACKGROUND", (1, 0), (1, 0), colors.HexColor("#EFF6FF")),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    elements.append(sig_table)

    border_fn = _make_border_drawer(page_size, primary_hex, secondary_hex)
    doc.build(elements, onFirstPage=border_fn, onLaterPages=border_fn)
    pdf_bytes = buffer.getvalue()
    buffer.close()
    return pdf_bytes

