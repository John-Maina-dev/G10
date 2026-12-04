"""
Comprehensive Reports Data Engine for G-10 Self Help Group:
1. Member Statement (shares, loans, welfare, fines, investments, dividends & ledger history)
2. Group Summary (executive financial, GL, membership, loans, welfare, investments & governance overview)
3. Consolidated Arrears Report (shares/default penalties, overdue loans, fines, welfare advances & flags)
4. Loan Portfolio Report (all loan types, outstanding, overdue, fees, collateral status & totals)
5. Upcoming Meetings & AGM Notice Compliance Report
6. Annual Dividends Report (cycles, pool breakdown & member allocations)
7. Audit Reports & Findings Register (audit committees, uploaded reports & findings tracker)

All monetary arithmetic strictly uses `Decimal`.
"""

from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from django.db.models import Sum
from django.utils import timezone

from contributions.models import (
    MemberLedgerEntry,
    MembershipDefaultFlag,
    MonthlyShareContribution,
)
from contributions.services import (
    get_group_contributions_totals,
    get_member_contributions_summary,
)
from core.constants import ConstitutionKey
from core.services import get_all_typed_settings
from finance.accounting import get_annual_financial_report
from finance.dividends import compute_annual_dividend_pool, get_member_dividends_summary
from finance.models import AGMArrearsFlag, AGMArrearsFlagStatus, DividendCycle, Fine, FineStatus
from finance.services import get_member_fines_summary
from governance.leadership_models import AuditCommittee, AuditFinding, AuditReport, FindingStatus
from governance.leadership_services import get_current_office_bearers, get_officer_tenure_alerts
from investments.services import get_group_investments_summary, get_member_investments_summary
from loans.models import LoanApplication, LoanInstallment, LoanInstallmentStatus, LoanStatus
from loans.services import get_group_loan_portfolio_totals, get_member_loan_summary
from meetings.models import Meeting, MeetingStatus
from meetings.services import get_agm_deadline_info, next_first_sunday
from members.models import Member, MemberStatus
from welfare.models import WelfareClaim, WelfareClaimStatus
from welfare.services import get_member_welfare_summary, get_welfare_fund_balance_report

ZERO = Decimal("0.00")
TWO_PLACES = Decimal("0.01")


def _q(val: Decimal) -> Decimal:
    return Decimal(val or ZERO).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


# =============================================================================
# 1. Member Statement Report (Shares, Loans, Welfare, Fines, Investments, Dividends)
# =============================================================================


def build_member_statement_report(
    member: Member, as_of_date: date | None = None, full_ledger: bool = False
) -> dict:
    """
    Compile a member's complete financial statement across all G-10 modules.

    `full_ledger=True` returns every ledger line (used for the pre-purge archival export);
    otherwise only the 200 most recent lines are included.
    """
    today = as_of_date or timezone.localdate()
    contrib = get_member_contributions_summary(member, as_of_date=today)
    loans_summary = get_member_loan_summary(member)
    welfare_summary = get_member_welfare_summary(member)
    fines_summary = get_member_fines_summary(member)
    investments_summary = get_member_investments_summary(member)
    dividends_summary = get_member_dividends_summary(member)

    loans = list(
        LoanApplication.objects.filter(member=member)
        .prefetch_related("installments", "repayments")
        .order_by("-application_date", "-id")
    )
    welfare_claims = list(
        WelfareClaim.objects.filter(member=member).order_by("-event_date", "-id")
    )
    fines = list(Fine.objects.filter(member=member).order_by("-incident_date", "-id"))
    ledger_qs = (
        MemberLedgerEntry.objects.filter(member=member, transaction_date__lte=today)
        .select_related("receipt")
        .order_by("-transaction_date", "-id")
    )
    ledger_entries = list(ledger_qs if full_ledger else ledger_qs[:200])

    total_arrears_and_obligations = _q(
        contrib["monthly_share_arrears"]
        + contrib["penalty_arrears"]
        + loans_summary["total_outstanding"]
        + fines_summary["total_unpaid"]
        + welfare_summary["outstanding_refund"]
    )

    return {
        "as_of_date": today,
        "member": member,
        "contrib": contrib,
        "loans_summary": loans_summary,
        "welfare_summary": welfare_summary,
        "fines_summary": fines_summary,
        "investments_summary": investments_summary,
        "dividends_summary": dividends_summary,
        "loans": loans,
        "welfare_claims": welfare_claims,
        "fines": fines,
        "ledger_entries": ledger_entries,
        "total_arrears_and_obligations": total_arrears_and_obligations,
    }


# =============================================================================
# 2. Group Summary Report
# =============================================================================


def build_group_summary_report(financial_year: int | None = None, as_of_date: date | None = None) -> dict:
    """Compile the executive Group Summary across membership, shares, loans, welfare, investments & GL."""
    today = as_of_date or timezone.localdate()
    year = financial_year or today.year
    rules = get_all_typed_settings()

    contrib_totals = get_group_contributions_totals()
    loan_totals = get_group_loan_portfolio_totals()
    welfare_report = get_welfare_fund_balance_report(as_of_date=today)
    inv_summary = get_group_investments_summary()
    annual_fin = get_annual_financial_report(year)
    current_officers = get_current_office_bearers()
    tenure_alerts = get_officer_tenure_alerts(as_of_date=today)
    agm_info = get_agm_deadline_info(year, as_of_date=today)

    unpaid_fines_total = _q(
        Fine.objects.filter(status__in=[FineStatus.UNPAID, FineStatus.PARTIAL]).aggregate(
            t=Sum("amount")
        )["t"]
        or ZERO
    )
    unpaid_fines_paid = _q(
        Fine.objects.filter(status__in=[FineStatus.UNPAID, FineStatus.PARTIAL]).aggregate(
            t=Sum("amount_paid")
        )["t"]
        or ZERO
    )
    net_unpaid_fines = _q(max(ZERO, unpaid_fines_total - unpaid_fines_paid))

    member_counts = {
        "total": Member.objects.count(),
        "active": Member.objects.filter(status=MemberStatus.ACTIVE).count(),
        "suspended": Member.objects.filter(status=MemberStatus.SUSPENDED).count(),
        "exited_or_deceased": Member.objects.filter(
            status__in=[MemberStatus.RESIGNED, MemberStatus.EXPELLED, MemberStatus.DECEASED]
        ).count(),
        "constitutional_limit": rules[ConstitutionKey.MAX_MEMBER_LIMIT],
    }

    return {
        "as_of_date": today,
        "financial_year": year,
        "member_counts": member_counts,
        "contrib_totals": contrib_totals,
        "loan_totals": loan_totals,
        "welfare_report": welfare_report,
        "inv_summary": inv_summary,
        "annual_fin": annual_fin,
        "net_unpaid_fines": net_unpaid_fines,
        "open_audit_findings_count": AuditFinding.objects.exclude(
            status=FindingStatus.VERIFIED_CLOSED
        ).count(),
        "current_officers": current_officers,
        "tenure_alerts": tenure_alerts,
        "agm_info": agm_info,
    }


# =============================================================================
# 3. Consolidated Arrears Report
# =============================================================================


def build_arrears_report(as_of_date: date | None = None) -> dict:
    """Compile member-by-member arrears across monthly shares, overdue loans, fines, and welfare refunds."""
    today = as_of_date or timezone.localdate()
    members = list(Member.objects.all().order_by("member_number"))

    rows: list[dict] = []
    totals = {
        "share_arrears": ZERO,
        "share_penalty_arrears": ZERO,
        "loan_overdue": ZERO,
        "unpaid_fines": ZERO,
        "welfare_refunds_due": ZERO,
        "grand_total_arrears": ZERO,
    }

    active_flags_by_member = {
        f.member_id: f
        for f in MembershipDefaultFlag.objects.filter(is_active=True)
    }
    agm_flags_by_member: dict[int, int] = {}
    for flag in AGMArrearsFlag.objects.filter(status=AGMArrearsFlagStatus.FLAGGED):
        agm_flags_by_member[flag.member_id] = agm_flags_by_member.get(flag.member_id, 0) + 1

    for m in members:
        c_sum = get_member_contributions_summary(m, as_of_date=today)
        share_arr = _q(c_sum["monthly_share_arrears"])
        share_pen = _q(c_sum["penalty_arrears"])

        overdue_insts = LoanInstallment.objects.filter(
            loan__member=m,
            loan__status__in=[LoanStatus.DISBURSED, LoanStatus.ACTIVE, LoanStatus.DEFAULTED],
            due_date__lt=today,
        ).exclude(status=LoanInstallmentStatus.PAID)
        loan_overdue = _q(sum((inst.balance_remaining for inst in overdue_insts), ZERO))

        f_sum = get_member_fines_summary(m)
        unpaid_fines = _q(f_sum["total_unpaid"])

        w_sum = get_member_welfare_summary(m)
        welfare_due = _q(w_sum["outstanding_refund"])

        grand = _q(share_arr + share_pen + loan_overdue + unpaid_fines + welfare_due)
        flag = active_flags_by_member.get(m.pk)
        agm_flag_cnt = agm_flags_by_member.get(m.pk, 0)

        if grand > ZERO or flag is not None or agm_flag_cnt > 0:
            rows.append(
                {
                    "member": m,
                    "share_arrears": share_arr,
                    "share_penalty_arrears": share_pen,
                    "loan_overdue": loan_overdue,
                    "unpaid_fines": unpaid_fines,
                    "welfare_refunds_due": welfare_due,
                    "total_arrears": grand,
                    "default_flag": flag,
                    "agm_arrears_flags_count": agm_flag_cnt,
                }
            )
            totals["share_arrears"] = _q(totals["share_arrears"] + share_arr)
            totals["share_penalty_arrears"] = _q(totals["share_penalty_arrears"] + share_pen)
            totals["loan_overdue"] = _q(totals["loan_overdue"] + loan_overdue)
            totals["unpaid_fines"] = _q(totals["unpaid_fines"] + unpaid_fines)
            totals["welfare_refunds_due"] = _q(totals["welfare_refunds_due"] + welfare_due)
            totals["grand_total_arrears"] = _q(totals["grand_total_arrears"] + grand)

    rows.sort(key=lambda r: r["total_arrears"], reverse=True)
    return {
        "as_of_date": today,
        "rows": rows,
        "totals": totals,
        "flagged_members_count": len(active_flags_by_member),
        "open_agm_flags_count": sum(agm_flags_by_member.values()),
    }


# =============================================================================
# 4. Loan Portfolio Report
# =============================================================================


def build_loan_portfolio_report(as_of_date: date | None = None) -> dict:
    """Compile full Loan Portfolio across Emergency, Short-Term, and Long-Term Unsecured & Secured loans."""
    today = as_of_date or timezone.localdate()
    loans = list(
        LoanApplication.objects.select_related("member")
        .prefetch_related("installments", "repayments", "collaterals")
        .order_by("-application_date", "-id")
    )

    rows: list[dict] = []
    totals = {
        "count": len(loans),
        "active_count": 0,
        "approved_principal": ZERO,
        "processing_fees": ZERO,
        "total_repaid": ZERO,
        "total_outstanding": ZERO,
        "total_overdue": ZERO,
        "penalty_accrued": ZERO,
    }
    by_type: dict[str, dict] = {}

    for loan in loans:
        insts = list(loan.installments.all())
        outstanding = _q(sum((i.balance_remaining for i in insts), ZERO))
        overdue = _q(
            sum(
                (
                    i.balance_remaining
                    for i in insts
                    if i.due_date < today and i.status != LoanInstallmentStatus.PAID
                ),
                ZERO,
            )
        )
        pen_accrued = _q(sum((i.penalty_accrued for i in insts), ZERO))
        repaid = _q(sum((r.total_amount for r in loan.repayments.all()), ZERO))
        collaterals = list(loan.collaterals.all())
        collateral_label = (
            "Verified"
            if any(c.is_complete_and_verified for c in collaterals)
            else ("Submitted (Pending)" if collaterals else ("Required" if loan.requires_collateral else "N/A"))
        )

        is_active = loan.status in {LoanStatus.DISBURSED, LoanStatus.ACTIVE, LoanStatus.DEFAULTED}
        if is_active:
            totals["active_count"] += 1

        totals["approved_principal"] = _q(totals["approved_principal"] + loan.approved_amount)
        totals["processing_fees"] = _q(totals["processing_fees"] + loan.processing_fee_amount)
        totals["total_repaid"] = _q(totals["total_repaid"] + repaid)
        totals["total_outstanding"] = _q(totals["total_outstanding"] + outstanding)
        totals["total_overdue"] = _q(totals["total_overdue"] + overdue)
        totals["penalty_accrued"] = _q(totals["penalty_accrued"] + pen_accrued)

        t_label = loan.get_loan_type_display()
        if t_label not in by_type:
            by_type[t_label] = {"count": 0, "principal": ZERO, "outstanding": ZERO, "overdue": ZERO}
        by_type[t_label]["count"] += 1
        by_type[t_label]["principal"] = _q(by_type[t_label]["principal"] + loan.approved_amount)
        by_type[t_label]["outstanding"] = _q(by_type[t_label]["outstanding"] + outstanding)
        by_type[t_label]["overdue"] = _q(by_type[t_label]["overdue"] + overdue)

        rows.append(
            {
                "loan": loan,
                "repaid": repaid,
                "outstanding": outstanding,
                "overdue": overdue,
                "penalty_accrued": pen_accrued,
                "collateral_status": collateral_label,
            }
        )

    return {
        "as_of_date": today,
        "rows": rows,
        "totals": totals,
        "by_type": [{"loan_type": k, **v} for k, v in by_type.items()],
    }


# =============================================================================
# 5. Upcoming Meetings & AGM Compliance Report
# =============================================================================


def build_upcoming_meetings_report(as_of_date: date | None = None) -> dict:
    """Compile upcoming meetings, constitutional First Sunday schedule, and AGM notice deadline status."""
    today = as_of_date or timezone.localdate()
    upcoming = list(
        Meeting.objects.filter(
            status__in=[MeetingStatus.SCHEDULED, MeetingStatus.NOTICE_SENT],
            scheduled_date__gte=today,
        )
        .select_related("called_by")
        .order_by("scheduled_date", "start_time")
    )
    past = list(
        Meeting.objects.filter(status=MeetingStatus.HELD)
        .select_related("called_by")
        .order_by("-scheduled_date")[:15]
    )
    return {
        "as_of_date": today,
        "next_regular_sunday": next_first_sunday(today),
        "agm_info": get_agm_deadline_info(today.year, as_of_date=today),
        "upcoming_meetings": upcoming,
        "past_meetings": past,
    }


# =============================================================================
# 6. Annual Dividends Report
# =============================================================================


def build_dividends_report(financial_year: int | None = None) -> dict:
    """Compile annual dividend cycles, live pool breakdown, and member allocation schedules."""
    year = financial_year or timezone.localdate().year
    live_pool = compute_annual_dividend_pool(year)
    cycles = list(
        DividendCycle.objects.prefetch_related("allocations__member")
        .order_by("-financial_year", "-id")
    )
    selected_cycle = next((c for c in cycles if c.financial_year == year), cycles[0] if cycles else None)
    allocations = list(selected_cycle.allocations.select_related("member").all()) if selected_cycle else []
    return {
        "financial_year": year,
        "live_pool": live_pool,
        "cycles": cycles,
        "selected_cycle": selected_cycle,
        "allocations": allocations,
    }


# =============================================================================
# 7. Audit Reports & Findings Register
# =============================================================================


def build_audit_reports_summary() -> dict:
    """Compile all Audit Committees, uploaded Audit Reports, and structured Audit Findings."""
    committees = list(
        AuditCommittee.objects.select_related("formed_by")
        .prefetch_related("members__member")
        .order_by("-financial_year", "-formed_date")
    )
    reports = list(
        AuditReport.objects.select_related("committee", "submitted_by")
        .prefetch_related("findings__responsible_officer")
        .order_by("-financial_year", "-submitted_date")
    )
    findings = list(
        AuditFinding.objects.select_related("report", "responsible_officer", "verified_by")
        .order_by("-created_at")
    )
    open_count = sum(1 for f in findings if f.status != FindingStatus.VERIFIED_CLOSED)
    closed_count = sum(1 for f in findings if f.status == FindingStatus.VERIFIED_CLOSED)
    return {
        "as_of_date": timezone.localdate(),
        "committees": committees,
        "reports": reports,
        "findings": findings,
        "open_findings_count": open_count,
        "closed_findings_count": closed_count,
    }

