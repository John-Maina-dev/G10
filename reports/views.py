"""
Role-Scoped Reports Hub & Dual PDF / Excel Export Views for G-10 Self Help Group:
- Member Statement (shares, loans, welfare, fines, investments, dividends & ledger)
- Group Summary
- Consolidated Arrears
- Loan Portfolio
- Upcoming Meetings & AGM Notice Deadline
- Annual Dividends
- Audit Reports & Findings
- Constitutional Reminders Trigger & SMS-Ready Audit Log
"""

import csv
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView

from accounts.permissions import (
    PermissionCode,
    RolePermissionRequiredMixin,
    can_enact_governance_votes,
    can_record_money,
    can_view_member_statement,
    has_role_permission,
)
from core.models import ReminderDispatchLog, SMSLog
from members.models import Member
from reports.exporters import render_report_excel, render_report_pdf
from reports.reminders import run_all_constitutional_reminders
from reports.services import (
    build_arrears_report,
    build_audit_reports_summary,
    build_dividends_report,
    build_group_summary_report,
    build_loan_portfolio_report,
    build_member_statement_report,
    build_upcoming_meetings_report,
)


class _EchoBuffer:
    """File-like object used to stream CSV rows incrementally without buffering in memory."""

    def write(self, value):
        return value


def _streaming_csv_response(headers: list[str], rows_iter, filename: str) -> StreamingHttpResponse:
    """Stream bulk tabular exports directly to the client with O(1) memory overhead."""
    writer = csv.writer(_EchoBuffer())

    def _row_stream():
        yield writer.writerow(headers)
        for row in rows_iter:
            yield writer.writerow(row)

    resp = StreamingHttpResponse(_row_stream(), content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = f'attachment; filename="{filename}"'
    resp["Cache-Control"] = "private, no-store"
    return resp


def _pdf_response(pdf_bytes: bytes, filename: str) -> HttpResponse:
    resp = HttpResponse(pdf_bytes, content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename="{filename}"'
    resp["Content-Length"] = str(len(pdf_bytes))
    resp["Cache-Control"] = "private, no-store"
    return resp


def _xlsx_response(xlsx_bytes: bytes, filename: str) -> HttpResponse:
    resp = HttpResponse(
        xlsx_bytes,
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    resp["Content-Disposition"] = f'attachment; filename="{filename}"'
    resp["Content-Length"] = str(len(xlsx_bytes))
    resp["Cache-Control"] = "private, no-store"
    return resp


def _parse_year(request) -> int:
    raw = (request.GET.get("year") or "").strip()
    if raw.isdigit() and 2019 <= int(raw) <= 2100:
        return int(raw)
    return timezone.localdate().year


class ReportsHubView(LoginRequiredMixin, TemplateView):
    """Central G-10 Reports & AGM Pack Launcher with PDF/Excel exports & Reminder Center."""

    template_name = "reports/hub.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        year = _parse_year(self.request)
        can_all = has_role_permission(user, PermissionCode.VIEW_ALL_STATEMENTS)
        can_arrears = can_all or has_role_permission(user, PermissionCode.RECORD_ATTENDANCE_AND_FINES)

        context["page_title"] = "Reports, Exports & Reminders"
        context["active_nav"] = "reports"
        context["selected_year"] = year
        context["can_view_all_reports"] = can_all
        context["can_view_arrears"] = can_arrears
        context["can_run_reminders"] = can_enact_governance_votes(user) or can_record_money(user)
        context["members_for_statement"] = (
            Member.objects.all().order_by("member_number")
            if can_all
            else Member.objects.filter(user=user)
        )
        context["recent_reminders"] = (
            ReminderDispatchLog.objects.select_related("recipient")[:15] if can_all else []
        )
        context["recent_sms_logs"] = (
            SMSLog.objects.select_related("recipient")[:15] if can_all else []
        )
        return context


class RunConstitutionalRemindersView(LoginRequiredMixin, View):
    """Trigger all 4 constitutional reminder engines (Chairperson, Secretary, or Treasurer)."""

    def post(self, request):
        if not (can_enact_governance_votes(request.user) or can_record_money(request.user)):
            raise PermissionDenied(
                "Only the Chairperson, Secretary, or Treasurer may dispatch group reminders."
            )
        res = run_all_constitutional_reminders(send_email=True, send_sms=True)
        messages.success(
            request,
            f"Reminder engine completed — dispatched {res['total_sent']} new reminder(s) "
            f"(Contributions: {res['monthly_contributions']}, Loan Installments: {res['loan_installments']}, "
            f"Meetings: {res['upcoming_meetings']}, AGM Notice Deadline: {res['agm_notice_deadline']}).",
        )
        return redirect("reports:hub")


# =============================================================================
# 1. Member Statement Report (PDF / Excel / HTML)
# =============================================================================


class MemberStatementReportView(LoginRequiredMixin, View):
    """Export or view a member's complete statement (shares, loans, welfare, fines, investments, dividends)."""

    def get(self, request, pk):
        member = get_object_or_404(Member, pk=pk)
        if not can_view_member_statement(request.user, member):
            raise PermissionDenied("You do not have permission to access this member's statement.")

        fmt = (request.GET.get("export") or "").strip().lower()
        # `full=1` = complete archival statement (every ledger line); when exported by a System Admin it
        # is recorded so the member's personal data can later be purged (members.purge_member_personal_data).
        full_export = (request.GET.get("full") or "").strip() == "1"
        if fmt not in {"pdf", "xlsx"}:
            return redirect("members:statement", pk=member.pk)

        data = build_member_statement_report(member, full_ledger=full_export)
        c = data["contrib"]
        ls = data["loans_summary"]
        ws = data["welfare_summary"]
        fs = data["fines_summary"]
        ins = data["investments_summary"]
        ds = data["dividends_summary"]

        title = f"Member Statement — {member.full_name} ({member.member_number})"
        subtitle = f"Membership: {member.get_membership_type_display()} | Status: {member.get_status_display()} | As of {data['as_of_date'].strftime('%d %b %Y')}"

        summary_items = [
            ("Total Shares Held", c["total_shares"]),
            ("3-Month Backdated Shares", c["backdated_shares"]),
            ("Monthly Share Arrears", c["monthly_share_arrears"]),
            ("Share Default Penalty Arrears", c["penalty_arrears"]),
            ("Active Loan Balance", ls["total_outstanding"]),
            ("Welfare Contributions Paid", c["welfare_paid"]),
            ("Welfare Refunds Outstanding", ws["outstanding_refund"]),
            ("Unpaid Chief Whip Fines", fs["total_unpaid"]),
            ("Investment Capital Contributed", ins["total_invested"]),
            ("Total Net Dividends Received", ds["total_net_payout"]),
        ]

        loan_rows = [
            [
                ln.loan_number,
                ln.get_loan_type_display(),
                ln.application_date,
                ln.approved_amount,
                ln.processing_fee_amount,
                ln.get_status_display(),
            ]
            for ln in data["loans"]
        ]
        welfare_rows = [
            [
                wc.claim_number,
                wc.get_event_type_display(),
                wc.event_date,
                wc.entitled_amount,
                wc.disbursed_amount,
                wc.refund_balance_outstanding,
                wc.get_status_display(),
            ]
            for wc in data["welfare_claims"]
        ]
        fine_rows = [
            [
                fn.fine_number,
                fn.get_fine_type_display(),
                fn.incident_date,
                fn.amount,
                fn.amount_paid,
                fn.balance_due,
                fn.get_status_display(),
            ]
            for fn in data["fines"]
        ]
        ledger_rows = [
            [
                le.transaction_date,
                le.get_entry_type_display(),
                le.reference_code or (le.receipt.receipt_number if le.receipt else ""),
                le.description,
                le.amount,
            ]
            for le in data["ledger_entries"]
        ]

        ledger_heading = (
            "Member Ledger Transactions (Complete History)"
            if full_export
            else "Member Ledger Transactions (Most Recent 200)"
        )

        def _mark_full_export(kind: str) -> None:
            """Record that a System Admin took a complete archival export (PDF or Excel)."""
            from accounts.permissions import can_delete_members
            from core.audit import record_audit_event
            from core.models import AuditCategory

            if not (full_export and can_delete_members(request.user)):
                return
            field = "statement_pdf_exported_at" if kind == "pdf" else "statement_xlsx_exported_at"
            Member.objects.filter(pk=member.pk).update(**{field: timezone.now()})
            record_audit_event(
                category=AuditCategory.PRIVACY_ID,
                action="MEMBER_FULL_STATEMENT_EXPORTED",
                actor=request.user,
                target=member,
                summary=(
                    f"System Admin {request.user.email} exported the complete {kind.upper()} statement "
                    f"of member {member.member_number} ({len(data['ledger_entries'])} ledger line(s))."
                ),
                metadata={"format": kind, "ledger_lines": len(data["ledger_entries"])},
            )

        if fmt == "pdf":
            pdf = render_report_pdf(
                title=title,
                subtitle=subtitle,
                summary_items=summary_items,
                sections=[
                    {
                        "heading": "Loans Summary",
                        "headers": ["Loan #", "Type", "Date", "Approved", "Fee", "Status"],
                        "rows": loan_rows,
                        "money_cols": {3, 4},
                    },
                    {
                        "heading": "Welfare Claims & Refund Balances",
                        "headers": ["Claim #", "Category", "Event Date", "Entitled", "Disbursed", "Refund Due", "Status"],
                        "rows": welfare_rows,
                        "money_cols": {3, 4, 5},
                    },
                    {
                        "heading": "Constitutional Fines",
                        "headers": ["Fine #", "Type", "Incident Date", "Amount", "Paid", "Balance", "Status"],
                        "rows": fine_rows,
                        "money_cols": {3, 4, 5},
                    },
                    {
                        "heading": ledger_heading,
                        "headers": ["Date", "Entry Type", "Reference", "Description", "Amount"],
                        "rows": ledger_rows,
                        "money_cols": {4},
                    },
                ],
            )
            _mark_full_export("pdf")
            return _pdf_response(pdf, f"G10_Statement_{member.member_number}.pdf")

        xlsx = render_report_excel(
            title=title,
            subtitle=subtitle,
            sheets=[
                {
                    "name": "Summary & Ledger",
                    "summary_items": summary_items,
                    "headers": ["Date", "Entry Type", "Reference", "Description", "Amount (KES)"],
                    "rows": ledger_rows,
                },
                {
                    "name": "Loans",
                    "headers": ["Loan #", "Type", "Date", "Approved (KES)", "Fee (KES)", "Status"],
                    "rows": loan_rows,
                },
                {
                    "name": "Welfare",
                    "headers": ["Claim #", "Category", "Event Date", "Entitled (KES)", "Disbursed (KES)", "Refund Due (KES)", "Status"],
                    "rows": welfare_rows,
                },
                {
                    "name": "Fines",
                    "headers": ["Fine #", "Type", "Incident Date", "Amount (KES)", "Paid (KES)", "Balance (KES)", "Status"],
                    "rows": fine_rows,
                },
            ],
        )
        _mark_full_export("xlsx")
        return _xlsx_response(xlsx, f"G10_Statement_{member.member_number}.xlsx")


# =============================================================================
# 2. Group Summary Report
# =============================================================================


class GroupSummaryReportView(RolePermissionRequiredMixin, TemplateView):
    template_name = "reports/group_summary.html"
    required_permission = PermissionCode.VIEW_ALL_STATEMENTS

    def get(self, request, *args, **kwargs):
        year = _parse_year(request)
        data = build_group_summary_report(financial_year=year)
        fmt = (request.GET.get("export") or "").strip().lower()
        if fmt == "csv":
            af = data["annual_fin"]
            tb_rows = (
                [
                    r["account"].code,
                    r["account"].name,
                    r["account"].get_account_type_display(),
                    str(r["debit_balance"]),
                    str(r["credit_balance"]),
                ]
                for r in af["trial_balance"]["rows"]
            )
            return _streaming_csv_response(
                ["GL Code", "Account Name", "Type", "Debit Balance", "Credit Balance"],
                tb_rows,
                f"G10_Trial_Balance_FY{year}.csv",
            )
        if fmt in {"pdf", "xlsx"}:
            af = data["annual_fin"]
            mc = data["member_counts"]
            title = f"Executive Group Summary — FY {year}"
            subtitle = f"As of {data['as_of_date'].strftime('%d %b %Y')} | Active Members: {mc['active']}/{mc['constitutional_limit']}"
            summary_items = [
                ("Active / Total Members", f"{mc['active']} / {mc['total']} (Limit {mc['constitutional_limit']})"),
                ("Total Share Capital", data["contrib_totals"]["total_share_capital"]),
                ("Active Loan Portfolio", data["loan_totals"]["total_outstanding"]),
                ("Welfare Fund Net Cash", data["welfare_report"]["net_cash_balance"]),
                ("Investment Project Cash", data["inv_summary"]["total_project_account_cash"]),
                ("GL Main Bank (I&M Kitale)", af["main_bank_balance"]),
                ("GL Project Bank", af["project_bank_balance"]),
                ("GL Petty Cash Float", af["petty_cash_balance"]),
                (f"FY {year} Total Income", af["total_income"]),
                (f"FY {year} Total Expenses", af["total_expenses"]),
                (f"FY {year} Net Surplus", af["net_surplus_for_year"]),
                ("Balance Sheet Balanced", "YES (0.00 Diff)" if af["is_balance_sheet_balanced"] else "CHECK"),
            ]
            tb_rows = [
                [r["account"].code, r["account"].name, r["account"].get_account_type_display(), r["debit_balance"], r["credit_balance"]]
                for r in af["trial_balance"]["rows"]
            ]
            officer_rows = [
                [
                    office_code,
                    term.member.full_name if term else "Vacant",
                    term.start_date if term else "",
                    term.expected_end_date if term else "",
                    f"Term #{term.term_number}" if term else "—",
                ]
                for office_code, term in data["current_officers"].items()
            ]
            if fmt == "pdf":
                pdf = render_report_pdf(
                    title=title,
                    subtitle=subtitle,
                    summary_items=summary_items,
                    sections=[
                        {
                            "heading": f"General Ledger Trial Balance (FY {year})",
                            "headers": ["GL Code", "Account Name", "Type", "Debit Balance", "Credit Balance"],
                            "rows": tb_rows,
                            "money_cols": {3, 4},
                        },
                        {
                            "heading": "Current Constitutional Office Bearers (2-Year Tenure)",
                            "headers": ["Office", "Holder", "Term Start", "Term End", "Term #"],
                            "rows": officer_rows,
                        },
                    ],
                )
                return _pdf_response(pdf, f"G10_Group_Summary_FY{year}.pdf")
            xlsx = render_report_excel(
                title=title,
                subtitle=subtitle,
                sheets=[
                    {
                        "name": "Group Summary & TB",
                        "summary_items": summary_items,
                        "headers": ["GL Code", "Account Name", "Type", "Debit (KES)", "Credit (KES)"],
                        "rows": tb_rows,
                    },
                    {
                        "name": "Office Bearers",
                        "headers": ["Office", "Holder", "Term Start", "Term End", "Term #"],
                        "rows": officer_rows,
                    },
                ],
            )
            return _xlsx_response(xlsx, f"G10_Group_Summary_FY{year}.xlsx")

        self.report_data = data
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = f"Group Summary — FY {self.report_data['financial_year']}"
        context["active_nav"] = "reports"
        context["report"] = self.report_data
        return context


# =============================================================================
# 3. Consolidated Arrears Report
# =============================================================================


class ArrearsReportView(LoginRequiredMixin, TemplateView):
    template_name = "reports/arrears_report.html"

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        allowed = has_role_permission(request.user, PermissionCode.VIEW_ALL_STATEMENTS) or has_role_permission(
            request.user, PermissionCode.RECORD_ATTENDANCE_AND_FINES
        )
        if not allowed:
            raise PermissionDenied("You do not have permission to view the group arrears report.")
        return super().dispatch(request, *args, **kwargs)

    def get(self, request, *args, **kwargs):
        data = build_arrears_report()
        fmt = (request.GET.get("export") or "").strip().lower()
        if fmt in {"pdf", "xlsx"}:
            t = data["totals"]
            title = "Consolidated Member Arrears Report"
            subtitle = f"As of {data['as_of_date'].strftime('%d %b %Y')} | Flagged (3m): {data['flagged_members_count']} | Open AGM (>6m) Flags: {data['open_agm_flags_count']}"
            summary_items = [
                ("Monthly Share Arrears", t["share_arrears"]),
                ("Share Default Penalties", t["share_penalty_arrears"]),
                ("Overdue Loan Installments", t["loan_overdue"]),
                ("Unpaid Chief Whip Fines", t["unpaid_fines"]),
                ("Welfare Refunds Due", t["welfare_refunds_due"]),
                ("Grand Total Arrears", t["grand_total_arrears"]),
            ]
            rows = [
                [
                    r["member"].member_number,
                    r["member"].full_name,
                    r["share_arrears"],
                    r["share_penalty_arrears"],
                    r["loan_overdue"],
                    r["unpaid_fines"],
                    r["welfare_refunds_due"],
                    r["total_arrears"],
                    "3m Flagged" if r["default_flag"] else (f"AGM >6m ({r['agm_arrears_flags_count']})" if r["agm_arrears_flags_count"] else "Normal"),
                ]
                for r in data["rows"]
            ]
            headers = ["Member #", "Full Name", "Share Arrears", "Default Pen.", "Overdue Loans", "Unpaid Fines", "Welfare Due", "Total Arrears", "Flag"]
            if fmt == "pdf":
                pdf = render_report_pdf(
                    title=title,
                    subtitle=subtitle,
                    summary_items=summary_items,
                    sections=[{"heading": "Member Arrears Breakdown", "headers": headers, "rows": rows, "money_cols": {2, 3, 4, 5, 6, 7}}],
                )
                return _pdf_response(pdf, f"G10_Arrears_Report_{data['as_of_date'].isoformat()}.pdf")
            xlsx = render_report_excel(
                title=title,
                subtitle=subtitle,
                sheets=[{"name": "Arrears", "summary_items": summary_items, "headers": headers, "rows": rows}],
            )
            return _xlsx_response(xlsx, f"G10_Arrears_Report_{data['as_of_date'].isoformat()}.xlsx")

        self.report_data = data
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Consolidated Arrears Report"
        context["active_nav"] = "reports"
        context["report"] = self.report_data
        return context


# =============================================================================
# 4. Loan Portfolio Report
# =============================================================================


class LoanPortfolioReportView(RolePermissionRequiredMixin, TemplateView):
    template_name = "reports/loan_portfolio.html"
    required_permission = PermissionCode.VIEW_ALL_STATEMENTS

    def get(self, request, *args, **kwargs):
        data = build_loan_portfolio_report()
        fmt = (request.GET.get("export") or "").strip().lower()
        if fmt in {"pdf", "xlsx"}:
            t = data["totals"]
            title = "Loan Portfolio & Collateral Report"
            subtitle = f"As of {data['as_of_date'].strftime('%d %b %Y')} | Total Loans: {t['count']} (Active: {t['active_count']})"
            summary_items = [
                ("Total Approved Principal", t["approved_principal"]),
                ("Total Processing Fees (0.5%)", t["processing_fees"]),
                ("Total Repaid (All Sources)", t["total_repaid"]),
                ("Total Outstanding Balance", t["total_outstanding"]),
                ("Total Overdue Arrears", t["total_overdue"]),
                ("5% Compounded Penalties Accrued", t["penalty_accrued"]),
            ]
            rows = [
                [
                    r["loan"].loan_number,
                    r["loan"].member.full_name,
                    r["loan"].get_loan_type_display(),
                    r["loan"].tenure_months,
                    r["loan"].approved_amount,
                    r["repaid"],
                    r["outstanding"],
                    r["overdue"],
                    r["collateral_status"],
                    r["loan"].get_status_display(),
                ]
                for r in data["rows"]
            ]
            headers = ["Loan #", "Borrower", "Loan Type", "Months", "Principal", "Repaid", "Outstanding", "Overdue", "Collateral", "Status"]
            if fmt == "pdf":
                pdf = render_report_pdf(
                    title=title,
                    subtitle=subtitle,
                    summary_items=summary_items,
                    sections=[{"heading": "Complete Loan Portfolio Register", "headers": headers, "rows": rows, "money_cols": {4, 5, 6, 7}}],
                )
                return _pdf_response(pdf, f"G10_Loan_Portfolio_{data['as_of_date'].isoformat()}.pdf")
            xlsx = render_report_excel(
                title=title,
                subtitle=subtitle,
                sheets=[
                    {"name": "Loan Portfolio", "summary_items": summary_items, "headers": headers, "rows": rows},
                    {
                        "name": "By Loan Type",
                        "headers": ["Loan Type", "Count", "Approved Principal (KES)", "Outstanding (KES)", "Overdue (KES)"],
                        "rows": [[b["loan_type"], b["count"], b["principal"], b["outstanding"], b["overdue"]] for b in data["by_type"]],
                    },
                ],
            )
            return _xlsx_response(xlsx, f"G10_Loan_Portfolio_{data['as_of_date'].isoformat()}.xlsx")

        self.report_data = data
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Loan Portfolio Report"
        context["active_nav"] = "reports"
        context["report"] = self.report_data
        return context


# =============================================================================
# 5. Upcoming Meetings & AGM Notice Compliance Report
# =============================================================================


class UpcomingMeetingsReportView(LoginRequiredMixin, TemplateView):
    template_name = "reports/upcoming_meetings.html"

    def get(self, request, *args, **kwargs):
        data = build_upcoming_meetings_report()
        fmt = (request.GET.get("export") or "").strip().lower()
        if fmt in {"pdf", "xlsx"}:
            agm = data["agm_info"]
            title = "Upcoming Meetings & AGM Notice Compliance Report"
            subtitle = f"As of {data['as_of_date'].strftime('%d %b %Y')} | Next First Sunday: {data['next_regular_sunday'].strftime('%d %b %Y')}"
            summary_items = [
                ("Next Regular Meeting (1st Sunday)", data["next_regular_sunday"]),
                ("AGM Latest Date (4th Wk Nov)", agm["agm_latest_date"]),
                (f"AGM {agm['agm_notice_days']}-Day Notice Deadline", agm["notice_deadline_date"]),
                ("AGM Notice Status", "Issued" if agm["notice_issued"] else ("Overdue" if agm["is_notice_overdue"] else "Pending")),
            ]
            upcoming_rows = [
                [m.meeting_code, m.title, m.get_meeting_type_display(), m.scheduled_date, m.venue, m.get_status_display()]
                for m in data["upcoming_meetings"]
            ]
            headers = ["Code", "Title", "Type", "Date", "Venue", "Status"]
            if fmt == "pdf":
                pdf = render_report_pdf(
                    title=title,
                    subtitle=subtitle,
                    summary_items=summary_items,
                    sections=[{"heading": "Upcoming Scheduled Meetings", "headers": headers, "rows": upcoming_rows}],
                )
                return _pdf_response(pdf, f"G10_Upcoming_Meetings_{data['as_of_date'].isoformat()}.pdf")
            xlsx = render_report_excel(
                title=title,
                subtitle=subtitle,
                sheets=[{"name": "Upcoming Meetings", "summary_items": summary_items, "headers": headers, "rows": upcoming_rows}],
            )
            return _xlsx_response(xlsx, f"G10_Upcoming_Meetings_{data['as_of_date'].isoformat()}.xlsx")

        self.report_data = data
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Upcoming Meetings Report"
        context["active_nav"] = "reports"
        context["report"] = self.report_data
        return context


# =============================================================================
# 6. Annual Dividends Report
# =============================================================================


class DividendsReportView(RolePermissionRequiredMixin, TemplateView):
    template_name = "reports/dividends_report.html"
    required_permission = PermissionCode.VIEW_ALL_STATEMENTS

    def get(self, request, *args, **kwargs):
        year = _parse_year(request)
        data = build_dividends_report(financial_year=year)
        fmt = (request.GET.get("export") or "").strip().lower()
        if fmt in {"pdf", "xlsx"}:
            pool = data["live_pool"]
            title = f"Annual Dividends Report — FY {year}"
            subtitle = "Dividend Pool = Realized Loan Interest + Penalties/Fines | Weighted by Year Share Contributions"
            summary_items = [
                ("Loan Interest Income", pool["loan_interest_pool"]),
                ("Loan Late Penalties", pool["loan_penalties_pool"]),
                ("Monthly Share Default Penalties", pool["share_default_penalties_pool"]),
                ("Constitutional Fines Collected", pool["fines_pool"]),
                ("Total Dividend Pool", pool["total_dividend_pool"]),
                ("Cycle Status", data["selected_cycle"].get_status_display() if data["selected_cycle"] else "Not Generated"),
            ]
            alloc_rows = [
                [
                    a.member.member_number,
                    a.member.full_name,
                    a.year_share_contributions,
                    f"{a.share_weight_pct:.2f}%",
                    a.gross_dividend,
                    a.agm_over6m_share_deduction,
                    a.loan_arrears_offset + a.share_arrears_offset,
                    a.net_payout_amount,
                ]
                for a in data["allocations"]
            ]
            headers = ["Member #", "Member", "Year Shares", "Weight", "Gross Div.", "AGM >6m Ded.", "Offsets", "Net Payout"]
            if fmt == "pdf":
                pdf = render_report_pdf(
                    title=title,
                    subtitle=subtitle,
                    summary_items=summary_items,
                    sections=[{"heading": "Member Dividend Allocation Schedule", "headers": headers, "rows": alloc_rows, "money_cols": {2, 4, 5, 6, 7}}],
                )
                return _pdf_response(pdf, f"G10_Dividends_Report_FY{year}.pdf")
            xlsx = render_report_excel(
                title=title,
                subtitle=subtitle,
                sheets=[{"name": f"Dividends FY{year}", "summary_items": summary_items, "headers": headers, "rows": alloc_rows}],
            )
            return _xlsx_response(xlsx, f"G10_Dividends_Report_FY{year}.xlsx")

        self.report_data = data
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = f"Dividends Report — FY {self.report_data['financial_year']}"
        context["active_nav"] = "reports"
        context["report"] = self.report_data
        return context


# =============================================================================
# 7. Audit Reports & Findings Summary
# =============================================================================


class AuditReportsSummaryView(LoginRequiredMixin, TemplateView):
    template_name = "reports/audit_reports.html"

    def get(self, request, *args, **kwargs):
        data = build_audit_reports_summary()
        fmt = (request.GET.get("export") or "").strip().lower()
        if fmt in {"pdf", "xlsx"}:
            title = "Audit Committees, Audit Reports & Findings Register"
            subtitle = f"As of {data['as_of_date'].strftime('%d %b %Y')} | Open Findings: {data['open_findings_count']} | Verified Closed: {data['closed_findings_count']}"
            summary_items = [
                ("Audit Committees Formed", len(data["committees"])),
                ("Audit Reports Filed", len(data["reports"])),
                ("Open / Pending Findings", data["open_findings_count"]),
                ("Verified Closed Findings", data["closed_findings_count"]),
            ]
            report_rows = [
                [r.report_code, r.financial_year, r.title, r.get_opinion_display(), r.submitted_date, r.get_status_display()]
                for r in data["reports"]
            ]
            finding_rows = [
                [
                    f.finding_code,
                    f.report.report_code,
                    f.area,
                    f.title,
                    f.get_severity_display(),
                    f.responsible_officer.display_name if f.responsible_officer else "—",
                    f.get_status_display(),
                ]
                for f in data["findings"]
            ]
            if fmt == "pdf":
                pdf = render_report_pdf(
                    title=title,
                    subtitle=subtitle,
                    summary_items=summary_items,
                    sections=[
                        {
                            "heading": "Uploaded Audit Reports",
                            "headers": ["Code", "FY", "Title", "Opinion", "Submitted", "Status"],
                            "rows": report_rows,
                        },
                        {
                            "heading": "Audit Findings & Remediation Register",
                            "headers": ["Code", "Report", "Area", "Title", "Severity", "Owner", "Status"],
                            "rows": finding_rows,
                        },
                    ],
                )
                return _pdf_response(pdf, f"G10_Audit_Reports_{data['as_of_date'].isoformat()}.pdf")
            xlsx = render_report_excel(
                title=title,
                subtitle=subtitle,
                sheets=[
                    {
                        "name": "Audit Reports",
                        "summary_items": summary_items,
                        "headers": ["Code", "FY", "Title", "Opinion", "Submitted", "Status"],
                        "rows": report_rows,
                    },
                    {
                        "name": "Audit Findings",
                        "headers": ["Code", "Report", "Area", "Title", "Severity", "Owner", "Status"],
                        "rows": finding_rows,
                    },
                ],
            )
            return _xlsx_response(xlsx, f"G10_Audit_Reports_{data['as_of_date'].isoformat()}.xlsx")

        self.report_data = data
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Audit Reports & Findings Register"
        context["active_nav"] = "reports"
        context["report"] = self.report_data
        return context
