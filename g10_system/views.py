"""Role-based Dashboard, Global Search, PWA Service Worker & Health Check views."""

import calendar
from decimal import Decimal

from django.conf import settings
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.cache import cache
from django.db.models import Count, F, Q, Sum
from django.db.models.functions import Coalesce
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import cache_page
from django.views.generic import TemplateView

from accounts.models import User, UserRole
from accounts.permissions import (
    PermissionCode,
    can_manage_members,
    can_raise_fines,
    can_record_money,
    can_view_all_id_numbers,
    can_view_audit_log,
    has_role_permission,
)
from contributions.models import (
    ContributionReceipt,
    MemberLedgerEntry,
    MonthlyShareContribution,
    WelfareContribution,
)
from contributions.services import (
    get_group_contributions_totals,
    get_member_contributions_summary,
)
from core.cache_utils import DASHBOARD_STATS_TTL, dashboard_stats_cache_key
from core.constants import ConstitutionKey
from core.services import get_all_typed_settings
from finance.accounting import get_account_balances, get_trial_balance
from finance.accounting_models import (
    BankReconciliation,
    BankReconciliationStatus,
    GLAccountCode,
    PaymentVoucher,
    PaymentVoucherStatus,
)
from finance.models import Fine, FineStatus, MemberSuspension, SuspensionStatus
from finance.services import get_member_fines_summary
from governance.leadership_models import (
    AuditCommittee,
    AuditCommitteeStatus,
    AuditFinding,
    ConstitutionAmendmentProposal,
    FindingStatus,
)
from governance.leadership_services import get_officer_tenure_alerts
from governance.models import CertificateStatus, ExitStatus, MemberCertificate, MembershipExit
from investments.services import get_group_investments_summary
from loans.models import LoanApplication, LoanStatus
from loans.services import get_group_loan_portfolio_totals, get_member_loan_summary
from meetings.models import Meeting, MeetingAttendance, MeetingAttendanceStatus, MeetingStatus
from meetings.services import get_agm_deadline_info, next_first_sunday
from members.models import Member, MemberStatus
from welfare.models import WelfareClaim, WelfareClaimStatus
from welfare.services import get_member_welfare_summary, get_welfare_fund_kpi_totals


class DashboardPlaceholderView(LoginRequiredMixin, TemplateView):
    """
    Role-based G-10 Dashboard.

    Dynamically adapts action queues, KPIs, and report shortcuts to the authenticated user's
    constitutional role (Chairperson, Secretary, Treasurer, Chief Whip, Auditor, Member, System Admin)
    while retaining backward-compatible context keys (`placeholder_metrics`, `registered_modules`).
    """

    template_name = "dashboard/index.html"

    def _build_role_panel(self, user, today, sym: str) -> dict:
        role = getattr(user, "role", UserRole.MEMBER)
        actions: list[dict] = []
        highlights: list[dict] = []

        if role == UserRole.MEMBER:
            member = getattr(user, "member_profile", None)
            panel_title = "My Member Financial Portal"
            if member is not None:
                c = get_member_contributions_summary(member, as_of_date=today)
                ls = get_member_loan_summary(member)
                ws = get_member_welfare_summary(member)
                fs = get_member_fines_summary(member)
                highlights = [
                    {"label": "My Total Shares", "value": f"{sym} {c['total_shares']:,.2f}", "accent": "success"},
                    {"label": "3-Month Backdated Shares", "value": f"{sym} {c['backdated_shares']:,.2f}", "accent": "info"},
                    {"label": "My Loan Balance", "value": f"{sym} {ls['total_outstanding']:,.2f}", "accent": "primary"},
                    {
                        "label": "My Unpaid Fines & Arrears",
                        "value": f"{sym} {(c['monthly_share_arrears'] + c['penalty_arrears'] + fs['total_unpaid'] + ws['outstanding_refund']):,.2f}",
                        "accent": "danger",
                    },
                ]
                pending_loan_votes = LoanApplication.objects.filter(status=LoanStatus.VOTING).exclude(
                    approval_votes__voter=member
                ).count()
                pending_audit_votes = AuditCommittee.objects.filter(status=AuditCommitteeStatus.PROPOSED).exclude(
                    approval_votes__voter_member=member
                ).count()
                actions = [
                    {"label": "Export My Statement (PDF)", "url": f"{reverse('reports:member_statement', args=[member.pk])}?export=pdf", "badge": "PDF", "style": "outline-danger"},
                    {"label": "Export My Statement (Excel)", "url": f"{reverse('reports:member_statement', args=[member.pk])}?export=xlsx", "badge": "XLSX", "style": "outline-success"},
                    {"label": "Loan Votes Awaiting Me", "url": reverse("loans:list"), "badge": str(pending_loan_votes), "style": "outline-primary"},
                    {"label": "Audit Committee Approvals", "url": reverse("governance:audit_dashboard"), "badge": str(pending_audit_votes), "style": "outline-warning text-dark"},
                ]

        elif role == UserRole.TREASURER:
            panel_title = "Treasurer Financial Operations Desk"
            gl_bals = get_account_balances(
                [GLAccountCode.MAIN_BANK, GLAccountCode.PROJECT_BANK, GLAccountCode.PETTY_CASH]
            )
            main_bank = gl_bals[GLAccountCode.MAIN_BANK]
            proj_bank = gl_bals[GLAccountCode.PROJECT_BANK]
            petty = gl_bals[GLAccountCode.PETTY_CASH]
            vouchers_ready = PaymentVoucher.objects.filter(status=PaymentVoucherStatus.APPROVED).count()
            loans_to_disburse = LoanApplication.objects.filter(status=LoanStatus.APPROVED).count()
            welfare_to_pay = WelfareClaim.objects.filter(status=WelfareClaimStatus.APPROVED).count()
            exits_to_settle = MembershipExit.objects.filter(status=ExitStatus.APPROVED_FOR_SETTLEMENT).count()
            highlights = [
                {"label": "GL Main Bank (I&M Kitale)", "value": f"{sym} {main_bank:,.2f}", "accent": "success"},
                {"label": "GL Project Bank", "value": f"{sym} {proj_bank:,.2f}", "accent": "warning"},
                {"label": "Petty Cash Imprest", "value": f"{sym} {petty:,.2f}", "accent": "info"},
                {"label": "Approved Vouchers to Pay", "value": f"{vouchers_ready} ready", "accent": "primary"},
            ]
            actions = [
                {"label": "Record Contribution / Money", "url": reverse("contributions:record_payment"), "badge": "Cash-In", "style": "g10"},
                {"label": "Execute Approved Vouchers", "url": reverse("finance:voucher_list"), "badge": str(vouchers_ready), "style": "outline-primary"},
                {"label": "Loans Ready to Disburse", "url": reverse("loans:list"), "badge": str(loans_to_disburse), "style": "outline-success"},
                {"label": "Welfare Payouts Pending", "url": reverse("welfare:dashboard"), "badge": str(welfare_to_pay), "style": "outline-danger"},
                {"label": "Exits Ready to Settle", "url": reverse("governance:dashboard"), "badge": str(exits_to_settle), "style": "outline-dark"},
                {"label": "Arrears Report (PDF)", "url": f"{reverse('reports:arrears')}?export=pdf", "badge": "PDF", "style": "outline-danger"},
            ]

        elif role == UserRole.CHAIRPERSON:
            panel_title = "Chairperson Executive Governance Desk"
            vouchers_pending = PaymentVoucher.objects.filter(status=PaymentVoucherStatus.PENDING_APPROVAL).count()
            welfare_pending = WelfareClaim.objects.filter(
                status__in=[WelfareClaimStatus.SUBMITTED, WelfareClaimStatus.UNDER_REVIEW]
            ).count()
            certs_pending = MemberCertificate.objects.filter(
                status__in=[CertificateStatus.PENDING_SIGNATURES, CertificateStatus.PARTIALLY_SIGNED],
                chairperson_signed_at__isnull=True,
            ).count()
            tenure_alerts = get_officer_tenure_alerts(as_of_date=today)
            highlights = [
                {"label": "Vouchers Awaiting Sign-Off", "value": f"{vouchers_pending} pending", "accent": "primary"},
                {"label": "Welfare Claims to Review", "value": f"{welfare_pending} open", "accent": "danger"},
                {"label": "Certificates to Co-Sign", "value": f"{certs_pending} pending", "accent": "success"},
                {"label": "Officer Tenure Alerts", "value": f"{len(tenure_alerts)} alert(s)", "accent": "warning"},
            ]
            actions = [
                {"label": "Sign Payment Vouchers (3-of-4)", "url": reverse("finance:voucher_list"), "badge": str(vouchers_pending), "style": "outline-primary"},
                {"label": "Audit Committees & Reports", "url": reverse("governance:audit_dashboard"), "badge": "Chair", "style": "outline-success"},
                {"label": "AGM Elections & Handovers", "url": reverse("governance:election_list"), "badge": "2-Yr", "style": "outline-dark"},
                {"label": "Group Summary (PDF)", "url": f"{reverse('reports:group_summary')}?export=pdf", "badge": "PDF", "style": "outline-danger"},
            ]

        elif role == UserRole.SECRETARY:
            panel_title = "Secretary Statutory, Minutes & Next of Kin Desk"
            resignations_pending = MembershipExit.objects.filter(
                status=ExitStatus.NOTICE_PENDING, received_by_secretary__isnull=True
            ).count()
            certs_pending = MemberCertificate.objects.filter(
                status__in=[CertificateStatus.PENDING_SIGNATURES, CertificateStatus.PARTIALLY_SIGNED],
                secretary_signed_at__isnull=True,
            ).count()
            amendments_active = ConstitutionAmendmentProposal.objects.filter(
                status__in=["DRAFT", "VOTED_PASSED", "SUBMITTED_TO_REGISTRAR"]
            ).count()
            vouchers_pending = PaymentVoucher.objects.filter(status=PaymentVoucherStatus.PENDING_APPROVAL).count()
            highlights = [
                {"label": "Resignations to Acknowledge", "value": f"{resignations_pending} pending", "accent": "warning"},
                {"label": "Certificates to Co-Sign", "value": f"{certs_pending} pending", "accent": "success"},
                {"label": "Open Constitution Filings", "value": f"{amendments_active} active", "accent": "info"},
                {"label": "Vouchers Awaiting Sign-Off", "value": f"{vouchers_pending} pending", "accent": "primary"},
            ]
            actions = [
                {"label": "Meetings & AGM Notices", "url": reverse("meetings:list"), "badge": "30d", "style": "g10"},
                {"label": "Constitution Amendments", "url": reverse("governance:amendment_list"), "badge": str(amendments_active), "style": "outline-primary"},
                {"label": "Co-Sign Member Certificates", "url": reverse("governance:certificate_list"), "badge": str(certs_pending), "style": "outline-success"},
                {"label": "Confidential Next of Kin", "url": reverse("members:list"), "badge": "Private", "style": "outline-dark"},
            ]

        elif role == UserRole.CHIEF_WHIP:
            panel_title = "Chief Whip Attendance, Fines & Discipline Desk"
            unpaid_fines = Fine.objects.filter(status__in=[FineStatus.UNPAID, FineStatus.PARTIAL]).count()
            active_suspensions = MemberSuspension.objects.filter(status=SuspensionStatus.ACTIVE).count()
            highlights = [
                {"label": "Unpaid / Partial Fines", "value": f"{unpaid_fines} fine(s)", "accent": "danger"},
                {"label": "Active Suspensions", "value": f"{active_suspensions} member(s)", "accent": "warning"},
                {"label": "Next Regular Roll Call", "value": next_first_sunday(today).strftime("%d %b %Y"), "accent": "primary"},
            ]
            actions = [
                {"label": "Raise Constitutional Fine", "url": reverse("finance:fine_raise"), "badge": "Chief Whip", "style": "g10"},
                {"label": "Discipline & Suspensions", "url": reverse("finance:discipline_dashboard"), "badge": str(active_suspensions), "style": "outline-warning text-dark"},
                {"label": "Record Roll Call", "url": reverse("governance:dashboard"), "badge": "1st Sun", "style": "outline-primary"},
                {"label": "Arrears Report (PDF)", "url": f"{reverse('reports:arrears')}?export=pdf", "badge": "PDF", "style": "outline-danger"},
            ]

        elif role == UserRole.AUDITOR:
            panel_title = "Independent Auditor Assurance Desk"
            tb = get_trial_balance(as_of_date=today)
            open_findings = AuditFinding.objects.exclude(status=FindingStatus.VERIFIED_CLOSED).count()
            draft_recons = BankReconciliation.objects.filter(status=BankReconciliationStatus.DRAFT).count()
            highlights = [
                {"label": "General Ledger Trial Balance", "value": "Balanced (0.00)" if tb["is_balanced"] else "CHECK", "accent": "success" if tb["is_balanced"] else "danger"},
                {"label": "Open Audit Findings", "value": f"{open_findings} open", "accent": "warning"},
                {"label": "Unreconciled Bank Statements", "value": f"{draft_recons} draft", "accent": "info"},
            ]
            actions = [
                {"label": "Upload Audit Report / Findings", "url": reverse("governance:audit_dashboard"), "badge": str(open_findings), "style": "g10"},
                {"label": "Inspect General Ledger", "url": reverse("finance:banking_dashboard"), "badge": "Read-Only", "style": "outline-primary"},
                {"label": "Annual Financial Report", "url": reverse("finance:annual_report"), "badge": f"FY {today.year}", "style": "outline-success"},
                {"label": "Audit Reports Pack (Excel)", "url": f"{reverse('reports:audits')}?export=xlsx", "badge": "XLSX", "style": "outline-dark"},
            ]

        else:  # SYSTEM_ADMIN
            panel_title = "System Administration & Platform Oversight"
            active_users = User.objects.filter(is_active=True).count()
            highlights = [
                {"label": "Active System Users", "value": f"{active_users} account(s)", "accent": "primary"},
                {"label": "Live Domain Modules", "value": "11 / 11 Implemented", "accent": "success"},
                {"label": "SMS Gateway Backend", "value": getattr(settings, "G10_SMS_BACKEND", "console").upper(), "accent": "info"},
            ]
            actions = [
                {"label": "Manage Users & Roles", "url": reverse("accounts:user_list"), "badge": str(active_users), "style": "g10"},
                {"label": "Constitution Settings", "url": reverse("core:constitution_list"), "badge": "50 Rules", "style": "outline-primary"},
                {"label": "Reports & Reminder Logs", "url": reverse("reports:hub"), "badge": "PDF/XLSX", "style": "outline-success"},
            ]

        return {"title": panel_title, "highlights": highlights, "actions": actions}

    def _build_quick_actions(self, user, member_pk: int | None = None) -> list[dict]:
        actions: list[dict] = []
        if can_record_money(user):
            actions.append(
                {
                    "label": "Record Payment",
                    "url": reverse("contributions:record_payment"),
                    "icon": "bi-plus-circle-fill",
                    "style": "g10",
                }
            )
        if member_pk is not None:
            actions.append(
                {
                    "label": "New Loan",
                    "url": reverse("loans:apply"),
                    "icon": "bi-cash-coin",
                    "style": "outline-primary",
                }
            )
        elif has_role_permission(user, PermissionCode.MANAGE_LOANS):
            actions.append(
                {
                    "label": "Loans Portfolio",
                    "url": reverse("loans:list"),
                    "icon": "bi-cash-coin",
                    "style": "outline-primary",
                }
            )
        if can_raise_fines(user):
            actions.append(
                {
                    "label": "Mark Attendance",
                    "url": reverse("meetings:list"),
                    "icon": "bi-clipboard-check",
                    "style": "g10",
                }
            )
            actions.append(
                {
                    "label": "Raise Fine",
                    "url": reverse("finance:fine_raise"),
                    "icon": "bi-exclamation-triangle",
                    "style": "outline-warning",
                }
            )
        elif has_role_permission(user, PermissionCode.MANAGE_MEETINGS_AND_MINUTES):
            actions.append(
                {
                    "label": "Schedule Meeting",
                    "url": reverse("meetings:list"),
                    "icon": "bi-calendar-plus",
                    "style": "outline-primary",
                }
            )
        if member_pk is not None:
            actions.append(
                {
                    "label": "My Statement",
                    "url": reverse("members:statement", args=[member_pk]),
                    "icon": "bi-file-earmark-text",
                    "style": "outline-secondary",
                }
            )
        if can_manage_members(user) and len(actions) < 4:
            actions.append(
                {
                    "label": "Add Member",
                    "url": reverse("members:create"),
                    "icon": "bi-person-plus",
                    "style": "outline-secondary",
                }
            )
        if can_view_audit_log(user) and len(actions) < 4:
            actions.append(
                {
                    "label": "Audit Log",
                    "url": reverse("core:audit_log"),
                    "icon": "bi-shield-check",
                    "style": "outline-secondary",
                }
            )
        actions.append(
            {
                "label": "Reports",
                "url": reverse("reports:hub"),
                "icon": "bi-file-earmark-bar-graph",
                "style": "outline-secondary",
            }
        )
        return actions[:5]

    def _build_chart_data(self, today) -> dict:
        """Build Chart.js datasets using database aggregations (last 6 months contributions, loans, attendance)."""
        # 1. Monthly contributions over last 6 months
        months: list[tuple[int, int]] = []
        y, m = today.year, today.month
        for _ in range(6):
            months.append((y, m))
            m -= 1
            if m == 0:
                m = 12
                y -= 1
        months.reverse()

        min_year, min_month = months[0]
        share_rows = (
            MonthlyShareContribution.objects.filter(
                Q(year__gt=min_year) | Q(year=min_year, month__gte=min_month)
            )
            .values("year", "month")
            .annotate(total=Coalesce(Sum("amount_paid"), Decimal("0.00")))
        )
        welfare_rows = (
            WelfareContribution.objects.filter(
                Q(year__gt=min_year) | Q(year=min_year, month__gte=min_month)
            )
            .values("year", "month")
            .annotate(total=Coalesce(Sum("amount_paid"), Decimal("0.00")))
        )
        share_map = {(r["year"], r["month"]): float(r["total"]) for r in share_rows}
        welfare_map = {(r["year"], r["month"]): float(r["total"]) for r in welfare_rows}

        chart_contributions = {
            "labels": [f"{calendar.month_abbr[mm]} {yy}" for yy, mm in months],
            "shares": [share_map.get((yy, mm), 0.0) for yy, mm in months],
            "welfare": [welfare_map.get((yy, mm), 0.0) for yy, mm in months],
        }

        # 2. Loan portfolio by status
        loan_rows = (
            LoanApplication.objects.values("status")
            .annotate(
                count=Count("id"),
                principal=Coalesce(Sum("approved_amount"), Decimal("0.00")),
            )
        )
        status_counts = {r["status"]: r["count"] for r in loan_rows}
        status_amounts = {r["status"]: float(r["principal"]) for r in loan_rows}
        loan_buckets = [
            ("Active", [LoanStatus.ACTIVE, LoanStatus.DISBURSED]),
            ("Voting", [LoanStatus.VOTING]),
            ("Approved", [LoanStatus.APPROVED]),
            ("Cleared", [LoanStatus.CLEARED]),
            ("Defaulted", [LoanStatus.DEFAULTED]),
        ]
        chart_loans = {
            "labels": [label for label, _ in loan_buckets],
            "counts": [sum(status_counts.get(s, 0) for s in codes) for _, codes in loan_buckets],
            "amounts": [sum(status_amounts.get(s, 0.0) for s in codes) for _, codes in loan_buckets],
        }

        # 3. Meeting attendance distribution
        att_rows = MeetingAttendance.objects.values("status").annotate(count=Count("id"))
        att_map = {r["status"]: r["count"] for r in att_rows}
        chart_attendance = {
            "labels": ["On Time", "Late", "With Apology", "No Apology"],
            "counts": [
                att_map.get(MeetingAttendanceStatus.PRESENT_ON_TIME, 0),
                att_map.get(MeetingAttendanceStatus.LATE, 0),
                att_map.get(MeetingAttendanceStatus.ABSENT_WITH_APOLOGY, 0),
                att_map.get(MeetingAttendanceStatus.ABSENT_WITHOUT_APOLOGY, 0),
            ],
        }

        return {
            "chart_contributions": chart_contributions,
            "chart_loans": chart_loans,
            "chart_attendance": chart_attendance,
        }

    def _build_recent_activity(self, user, member=None) -> list[dict]:
        """Return up to 8 recent activity items strictly respecting member financial privacy."""
        qs = (
            MemberLedgerEntry.objects.select_related("member", "receipt")
            .only(
                "id",
                "entry_type",
                "amount",
                "transaction_date",
                "description",
                "member_id",
                "receipt_id",
                "member__id",
                "member__full_name",
                "member__member_number",
                "receipt__id",
            )
            .order_by("-transaction_date", "-id")
        )
        if not has_role_permission(user, PermissionCode.VIEW_ALL_STATEMENTS):
            if member is None:
                member = getattr(user, "member_profile", None)
            if member is None:
                return []
            qs = qs.filter(member=member)

        items: list[dict] = []
        for entry in qs[:8]:
            is_outflow = entry.amount < Decimal("0.00")
            items.append(
                {
                    "title": entry.get_entry_type_display(),
                    "subtitle": f"{entry.member.full_name} ({entry.member.member_number})",
                    "description": entry.description,
                    "amount": entry.amount,
                    "is_outflow": is_outflow,
                    "date": entry.transaction_date,
                    "url": reverse("contributions:receipt_detail", args=[entry.receipt_id])
                    if entry.receipt_id
                    else reverse("members:statement", args=[entry.member_id]),
                }
            )
        return items

    def _get_cached_group_dashboard_data(self, today) -> dict:
        """Cache shared group-wide KPIs, charts & upcoming meetings (invalidated via signals)."""
        cache_key = dashboard_stats_cache_key(today.isoformat())
        cached = cache.get(cache_key)
        if cached is not None:
            return cached

        totals = get_group_contributions_totals(as_of_date=today)
        loan_totals = get_group_loan_portfolio_totals()
        welfare_kpi = get_welfare_fund_kpi_totals(as_of_date=today)
        inv_summary = get_group_investments_summary()
        member_counts = Member.objects.aggregate(
            total=Count("id"),
            active=Count("id", filter=Q(status=MemberStatus.ACTIVE)),
        )
        unpaid_fines_total = Fine.objects.filter(
            status__in=[FineStatus.UNPAID, FineStatus.PARTIAL]
        ).aggregate(
            rem=Coalesce(Sum(F("amount") - F("amount_paid")), Decimal("0.00"))
        )["rem"]
        total_arrears = (
            totals.get("total_share_arrears", Decimal("0.00"))
            + totals.get("total_penalty_arrears", Decimal("0.00"))
            + unpaid_fines_total
        )
        upcoming_meetings = list(
            Meeting.objects.filter(
                status__in=[MeetingStatus.SCHEDULED, MeetingStatus.NOTICE_SENT],
                scheduled_date__gte=today,
            )
            .only("id", "title", "scheduled_date", "venue", "status")
            .order_by("scheduled_date")[:4]
        )
        charts = self._build_chart_data(today)
        agm_info = get_agm_deadline_info(today.year, as_of_date=today)

        payload = {
            "totals": totals,
            "loan_totals": loan_totals,
            "welfare_report": welfare_kpi,
            "inv_summary": inv_summary,
            "active_members": int(member_counts["active"] or 0),
            "total_members": int(member_counts["total"] or 0),
            "unpaid_fines_total": unpaid_fines_total,
            "total_arrears": total_arrears,
            "upcoming_meetings": upcoming_meetings,
            "agm_info": agm_info,
            **charts,
        }
        cache.set(cache_key, payload, timeout=DASHBOARD_STATS_TTL)
        return payload

    def get_context_data(self, **kwargs):
        from accounts.context_processors import _get_cached_member_profile_stub

        context = super().get_context_data(**kwargs)
        today = timezone.localdate()
        rules = get_all_typed_settings()
        sym = settings.CURRENCY_SYMBOL

        group_data = self._get_cached_group_dashboard_data(today)
        totals = group_data["totals"]
        loan_totals = group_data["loan_totals"]
        welfare_report = group_data["welfare_report"]
        inv_summary = group_data["inv_summary"]
        upcoming_meetings = group_data["upcoming_meetings"]
        next_meeting = upcoming_meetings[0] if upcoming_meetings else None
        next_sunday = next_first_sunday(today)

        member_stub = _get_cached_member_profile_stub(self.request.user)
        member_pk = member_stub["pk"] if member_stub else None
        user_member = (
            getattr(self.request.user, "member_profile", None)
            if self.request.user.role == UserRole.MEMBER
            else None
        )

        context["page_title"] = f"{self.request.user.get_role_display()} Dashboard"
        context["active_nav"] = "dashboard"
        context["active_members_count"] = group_data["active_members"]
        context["total_members_count"] = group_data["total_members"]
        context["active_default_flags_count"] = totals["active_flags_count"]
        context["role_panel"] = self._build_role_panel(self.request.user, today, sym)
        context["quick_actions"] = self._build_quick_actions(self.request.user, member_pk=member_pk)
        context["next_regular_sunday"] = next_sunday
        context["next_meeting"] = next_meeting
        context["total_arrears_amount"] = group_data["total_arrears"]
        context["unpaid_fines_total"] = group_data["unpaid_fines_total"]
        context["agm_info"] = group_data["agm_info"]
        context["upcoming_meetings"] = upcoming_meetings
        context["recent_activity"] = self._build_recent_activity(self.request.user, member=user_member)
        context["chart_contributions"] = group_data["chart_contributions"]
        context["chart_loans"] = group_data["chart_loans"]
        context["chart_attendance"] = group_data["chart_attendance"]
        context["placeholder_metrics"] = [
            {
                "label": "Total Share Capital",
                "amount": totals["total_share_capital"],
                "subtitle": (
                    f"Monthly target: {sym} "
                    f"{rules[ConstitutionKey.MONTHLY_SHARE_CONTRIBUTION]:,.2f} / member"
                ),
                "icon": "bi-piggy-bank",
                "accent": "success",
            },
            {
                "label": "Active Loan Portfolio",
                "amount": loan_totals["total_outstanding"],
                "subtitle": (
                    f"{loan_totals['active_loans_count']} active | "
                    f"Penalty: {rules[ConstitutionKey.LOAN_LATE_PENALTY_MONTHLY_PCT]:.2f}%/mo | "
                    f"Fee: {rules[ConstitutionKey.LOAN_PROCESSING_FEE_PCT]:.2f}%"
                ),
                "icon": "bi-cash-coin",
                "accent": "primary",
            },
            {
                "label": "Welfare Fund Balance",
                "amount": welfare_report["net_cash_balance"],
                "subtitle": (
                    f"Levy: {sym} {rules[ConstitutionKey.MONTHLY_WELFARE_CONTRIBUTION]:,.2f}/mo | "
                    f"Refunds due: {sym} {welfare_report['outstanding_refundable_advances']:,.2f}"
                ),
                "icon": "bi-heart-pulse",
                "accent": "danger",
            },
            {
                "label": "Investment Project Pool",
                "amount": inv_summary["total_project_account_cash"],
                "subtitle": (
                    f"{inv_summary['commenced_projects_count']} active | "
                    f"Gate: {sym} {rules[ConstitutionKey.INVESTMENT_PROJECT_START_THRESHOLD]:,.2f}"
                ),
                "icon": "bi-building",
                "accent": "warning",
            },
        ]
        context["registered_modules"] = [
            ("core", "Constitution Rules, Versioned Amendments & SMS/Notifications", "Phase 1", True),
            ("accounts", "Accounts, Email/Phone Auth & RBAC", "Phase 1", True),
            ("members", "Membership & Confidential Next of Kin", "Phase 2", True),
            ("contributions", "Shares, Welfare, Receipts & Backdated Calc", "Phase 3", True),
            ("loans", "Loans, Collateral, Top-Ups & 5% Penalties", "Phase 4", True),
            ("meetings", "Regular Meetings, AGM 30-Day Notices & Minutes", "Phase 5", True),
            ("welfare", "Welfare Claims, Committees & Refunds", "Phase 6", True),
            ("finance", "General Ledger, Banking, Fines & Dividends", "Phase 7", True),
            ("investments", "Investments, Project Accounts & Vesting", "Phase 8", True),
            ("governance", "Officers, Elections, Audits, Amendments & Dissolution", "Phase 9", True),
            ("reports", "Role Dashboards, PDF/Excel Reports & Reminders", "Phase 10", True),
        ]
        return context


class HealthCheckView(TemplateView):
    """Lightweight unauthenticated liveness/readiness endpoint for load balancers & systemd monitors."""

    def get(self, request, *args, **kwargs):
        from django.conf import settings
        from django.db import connection
        from django.http import JsonResponse

        db_ok = True
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
                cursor.fetchone()
        except Exception:
            db_ok = False

        status_code = 200 if db_ok else 503
        response = JsonResponse(
            {
                "status": "ok" if db_ok else "degraded",
                "database": "ok" if db_ok else "error",
                "group": settings.GROUP_NAME,
            },
            status=status_code,
        )
        response["Cache-Control"] = "no-store"
        return response


class GlobalSearchView(LoginRequiredMixin, View):
    """HTMX live search across Members, Loans, Meetings, and Receipts with strict RBAC & ID-privacy filtering."""

    def get(self, request, *args, **kwargs):
        query = request.GET.get("q", "").strip()
        if len(query) < 2:
            return render(
                request,
                "partials/global_search_results.html",
                {"query": "", "has_results": False},
            )

        user = request.user
        member_filter = (
            Q(member_number__icontains=query)
            | Q(full_name__icontains=query)
            | Q(email__icontains=query)
            | Q(phone__icontains=query)
        )
        # Never let non-privileged users enumerate members by National ID number
        if can_view_all_id_numbers(user):
            member_filter |= Q(id_number__icontains=query)

        members = list(Member.objects.filter(member_filter).order_by("member_number")[:5])

        loan_qs = LoanApplication.objects.select_related("member").filter(
            Q(loan_number__icontains=query)
            | Q(purpose__icontains=query)
            | Q(member__full_name__icontains=query)
            | Q(member__member_number__icontains=query)
        )
        if not (
            has_role_permission(user, PermissionCode.VIEW_ALL_STATEMENTS)
            or has_role_permission(user, PermissionCode.MANAGE_LOANS)
        ):
            loan_qs = loan_qs.filter(Q(member__user=user) | Q(status=LoanStatus.VOTING))
        loans = list(loan_qs.order_by("-application_date", "-id")[:5])

        meetings = list(
            Meeting.objects.filter(
                Q(meeting_code__icontains=query)
                | Q(title__icontains=query)
                | Q(venue__icontains=query)
            ).order_by("-scheduled_date")[:5]
        )

        receipt_qs = ContributionReceipt.objects.select_related("member").filter(
            Q(receipt_number__icontains=query)
            | Q(payment_reference__icontains=query)
            | Q(member__member_number__icontains=query)
            | Q(member__full_name__icontains=query)
        )
        if not has_role_permission(user, PermissionCode.VIEW_ALL_STATEMENTS):
            receipt_qs = receipt_qs.filter(member__user=user)
        receipts = list(receipt_qs.order_by("-receipt_date", "-id")[:5])

        has_results = bool(members or loans or meetings or receipts)
        return render(
            request,
            "partials/global_search_results.html",
            {
                "query": query,
                "members": members,
                "loans": loans,
                "meetings": meetings,
                "receipts": receipts,
                "has_results": has_results,
            },
        )


@method_decorator(cache_page(300), name="get")
class ServiceWorkerView(View):
    """Serve the static-shell PWA service worker from root scope (`/sw.js`, safely cached)."""

    def get(self, request, *args, **kwargs):
        response = render(request, "sw.js", content_type="application/javascript")
        response["Service-Worker-Allowed"] = "/"
        response["Cache-Control"] = "public, max-age=300"
        return response
