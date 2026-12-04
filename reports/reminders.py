"""
Automated Constitutional Reminder Engine for G-10 Self Help Group.

Dispatches idempotent In-App + Email + SMS-ready alerts (logged in `ReminderDispatchLog`
and `SMSLog`) for:
1. Monthly Share (Ksh 15,000) & Welfare (Ksh 1,500) contributions due before month end
2. Upcoming & overdue Loan Installments (warning of 5% monthly compounded late penalty)
3. Upcoming Group Meetings (scheduled meetings + constitutional First Sunday reminder)
4. AGM 30-Day Advance Notice Deadline (4th week of November deadline; alerts Chair & Secretary)
"""

from datetime import date, timedelta
from decimal import Decimal

from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from accounts.models import User, UserRole
from contributions.models import (
    MonthlyShareContribution,
    WelfareContribution,
)
from contributions.services import ensure_monthly_obligations, month_end_date
from core.constants import ConstitutionKey
from core.models import NotificationCategory, ReminderDispatchLog, ReminderType
from core.notifications import notify_user
from core.services import get_decimal_setting
from loans.models import LoanInstallment, LoanInstallmentStatus, LoanStatus
from meetings.models import Meeting, MeetingStatus
from meetings.services import get_agm_deadline_info, next_first_sunday
from members.models import Member, MemberStatus

ZERO = Decimal("0.00")


def _dispatch_once(
    *,
    reminder_key: str,
    reminder_type: str,
    recipient: User,
    target_date: date,
    title: str,
    message: str,
    category: str,
    link_url: str = "",
    send_email: bool = True,
    send_sms: bool = True,
) -> bool:
    """Strictly idempotent reminder dispatch guarded by unique `ReminderDispatchLog.reminder_key`."""
    from core.migration_guard import is_date_before_or_on_go_live, is_migration_mode_active

    if is_migration_mode_active() or is_date_before_or_on_go_live(target_date):
        return False
    if recipient is None or not recipient.is_active:
        return False
    if ReminderDispatchLog.objects.filter(reminder_key=reminder_key).exists():
        return False

    with transaction.atomic():
        _, created = ReminderDispatchLog.objects.get_or_create(
            reminder_key=reminder_key,
            defaults={
                "reminder_type": reminder_type,
                "recipient": recipient,
                "target_date": target_date,
                "summary": title[:255],
                "sent_email": send_email,
                "sent_sms": send_sms,
            },
        )
        if not created:
            return False

    notify_user(
        recipient=recipient,
        category=category,
        title=title,
        message=message,
        link_url=link_url,
        send_email=send_email,
        send_sms=send_sms,
    )
    return True


def dispatch_monthly_contribution_reminders(
    *,
    as_of_date: date | None = None,
    days_before_month_end: int = 5,
    send_email: bool = True,
    send_sms: bool = True,
) -> int:
    """
    Remind active members with unpaid monthly share or welfare contributions within
    `days_before_month_end` days of month end (warning of constitutional Ksh 2,000 default penalty).
    """
    today = as_of_date or timezone.localdate()
    due_date = month_end_date(today.year, today.month)
    days_left = (due_date - today).days
    if days_left > days_before_month_end:
        return 0

    ensure_monthly_obligations(today.year, today.month)
    default_fine = get_decimal_setting(ConstitutionKey.FINE_MONTHLY_SHARE_DEFAULT)
    period_label = due_date.strftime("%b %Y")
    sent_count = 0

    active_members = Member.objects.filter(
        status=MemberStatus.ACTIVE, user__isnull=False
    ).select_related("user")

    for member in active_members:
        share_obs = MonthlyShareContribution.objects.filter(
            member=member, year=today.year, month=today.month
        ).first()
        welfare_obs = WelfareContribution.objects.filter(
            member=member, year=today.year, month=today.month
        ).first()

        share_due = share_obs.share_arrears if share_obs else ZERO
        welfare_due = welfare_obs.arrears_amount if welfare_obs else ZERO
        total_due = share_due + welfare_due
        if total_due <= ZERO:
            continue

        r_key = f"monthly_contrib:{today.year}-{today.month:02d}:member:{member.pk}"
        timing_phrase = (
            f"due in {days_left} day(s) ({due_date.strftime('%d %b %Y')})"
            if days_left >= 0
            else f"overdue since {due_date.strftime('%d %b %Y')}"
        )
        ok = _dispatch_once(
            reminder_key=r_key,
            reminder_type=ReminderType.MONTHLY_CONTRIBUTION,
            recipient=member.user,
            target_date=due_date,
            category=NotificationCategory.CONTRIBUTION,
            title=f"Monthly Contribution Reminder ({period_label})",
            message=(
                f"Your {period_label} contribution balance of Ksh {total_due:,.2f} "
                f"(Shares: Ksh {share_due:,.2f}, Welfare: Ksh {welfare_due:,.2f}) is {timing_phrase}. "
                f"Please pay before month end to avoid the constitutional Ksh {default_fine:,.2f} default penalty."
            ),
            link_url=reverse("members:statement", kwargs={"pk": member.pk}),
            send_email=send_email,
            send_sms=send_sms,
        )
        if ok:
            sent_count += 1
    return sent_count


def dispatch_loan_installment_reminders(
    *,
    as_of_date: date | None = None,
    days_ahead: int = 7,
    send_email: bool = True,
    send_sms: bool = True,
) -> int:
    """
    Remind borrowers of loan installments due within `days_ahead` days OR already overdue
    (warning of constitutional 5% monthly compounded late penalty).
    """
    today = as_of_date or timezone.localdate()
    cutoff = today + timedelta(days=days_ahead)
    late_pct = get_decimal_setting(ConstitutionKey.LOAN_LATE_PENALTY_MONTHLY_PCT)
    sent_count = 0

    installments = (
        LoanInstallment.objects.filter(
            loan__status__in=[LoanStatus.DISBURSED, LoanStatus.ACTIVE, LoanStatus.DEFAULTED],
            loan__member__user__isnull=False,
            due_date__lte=cutoff,
        )
        .exclude(status=LoanInstallmentStatus.PAID)
        .select_related("loan", "loan__member", "loan__member__user")
    )

    for inst in installments:
        remaining = inst.balance_remaining
        if remaining <= ZERO:
            continue
        is_overdue = inst.due_date < today
        bucket = f"overdue:{today.strftime('%Y-%m')}" if is_overdue else "upcoming"
        r_key = f"loan_inst:{inst.pk}:{bucket}"
        title = (
            f"OVERDUE Loan Installment — {inst.loan.loan_number} (#{inst.installment_number})"
            if is_overdue
            else f"Upcoming Loan Installment Due — {inst.loan.loan_number} (#{inst.installment_number})"
        )
        status_note = (
            f"was due on {inst.due_date.strftime('%d %b %Y')} and incurs {late_pct:.2f}% compounded monthly penalty"
            if is_overdue
            else f"is due on {inst.due_date.strftime('%d %b %Y')} (late payments attract {late_pct:.2f}% monthly compounded penalty)"
        )
        ok = _dispatch_once(
            reminder_key=r_key,
            reminder_type=ReminderType.LOAN_INSTALLMENT,
            recipient=inst.loan.member.user,
            target_date=inst.due_date,
            category=NotificationCategory.LOAN_STATUS,
            title=title,
            message=(
                f"Installment #{inst.installment_number} on {inst.loan.loan_number} "
                f"(balance Ksh {remaining:,.2f}) {status_note}."
            ),
            link_url=inst.loan.get_absolute_url(),
            send_email=send_email,
            send_sms=send_sms,
        )
        if ok:
            sent_count += 1
    return sent_count


def dispatch_meeting_reminders(
    *,
    as_of_date: date | None = None,
    days_ahead: int = 7,
    send_email: bool = True,
    send_sms: bool = True,
) -> int:
    """
    Remind active members of:
    1. Any scheduled/noticed `Meeting` occurring within `days_ahead` days, AND
    2. The constitutional First Sunday regular monthly meeting if within `days_ahead` days
       and not already represented by a scheduled meeting on that exact date.
    """
    today = as_of_date or timezone.localdate()
    cutoff = today + timedelta(days=days_ahead)
    sent_count = 0

    active_members = list(
        Member.objects.filter(status=MemberStatus.ACTIVE, user__isnull=False).select_related("user")
    )
    upcoming = list(
        Meeting.objects.filter(
            status__in=[MeetingStatus.SCHEDULED, MeetingStatus.NOTICE_SENT],
            scheduled_date__range=(today, cutoff),
        )
    )
    scheduled_dates = {m.scheduled_date for m in upcoming}

    for mtg in upcoming:
        days_left = (mtg.scheduled_date - today).days
        for member in active_members:
            r_key = f"meeting:{mtg.pk}:member:{member.pk}"
            ok = _dispatch_once(
                reminder_key=r_key,
                reminder_type=ReminderType.UPCOMING_MEETING,
                recipient=member.user,
                target_date=mtg.scheduled_date,
                category=NotificationCategory.MEETING,
                title=f"Upcoming Meeting Reminder: {mtg.title}",
                message=(
                    f"Reminder: {mtg.title} ({mtg.get_meeting_type_display()}) holds on "
                    f"{mtg.scheduled_date.strftime('%A, %d %b %Y')} at {mtg.venue} ({days_left} day(s) away)."
                ),
                link_url=mtg.get_absolute_url(),
                send_email=send_email,
                send_sms=send_sms,
            )
            if ok:
                sent_count += 1

    # Also check constitutional First Sunday Regular Meeting date
    first_sun = next_first_sunday(today)
    if today <= first_sun <= cutoff and first_sun not in scheduled_dates:
        days_left = (first_sun - today).days
        for member in active_members:
            r_key = f"first_sunday:{first_sun.isoformat()}:member:{member.pk}"
            ok = _dispatch_once(
                reminder_key=r_key,
                reminder_type=ReminderType.UPCOMING_MEETING,
                recipient=member.user,
                target_date=first_sun,
                category=NotificationCategory.MEETING,
                title=f"Regular Monthly Meeting Reminder ({first_sun.strftime('%d %b %Y')})",
                message=(
                    f"Constitutional reminder: G-10's regular monthly meeting (First Sunday) is on "
                    f"{first_sun.strftime('%A, %d %b %Y')} ({days_left} day(s) away). Remember lateness/absence fines apply."
                ),
                link_url=reverse("meetings:list"),
                send_email=send_email,
                send_sms=send_sms,
            )
            if ok:
                sent_count += 1

    return sent_count


def dispatch_agm_notice_deadline_reminders(
    *,
    as_of_date: date | None = None,
    lead_days: int = 14,
    send_email: bool = True,
    send_sms: bool = True,
) -> int:
    """
    Alert Chairperson and Secretary when the constitutional AGM advance notice deadline
    (`AGM_DEADLINE_RULE` minus `AGM_NOTICE_DAYS` = 30 days) is within `lead_days` or overdue!
    """
    today = as_of_date or timezone.localdate()
    info = get_agm_deadline_info(today.year, as_of_date=today)
    if info["notice_issued"] or info["agm_held"]:
        return 0
    if info["days_until_notice_deadline"] > lead_days:
        return 0

    officers = User.objects.filter(
        role__in=[UserRole.CHAIRPERSON, UserRole.SECRETARY],
        is_active=True,
    )
    sent_count = 0
    stage = "overdue" if info["is_notice_overdue"] else "due_soon"
    for officer in officers:
        r_key = f"agm_notice_deadline:{today.year}:{stage}:user:{officer.pk}"
        title = (
            f"URGENT: FY {today.year} AGM {info['agm_notice_days']}-Day Notice Deadline OVERDUE"
            if info["is_notice_overdue"]
            else f"AGM {info['agm_notice_days']}-Day Notice Deadline Approaching ({info['notice_deadline_date'].strftime('%d %b %Y')})"
        )
        msg = (
            f"Per G-10 Constitution ({info['agm_deadline_rule']}), the FY {today.year} AGM must be held "
            f"by {info['agm_latest_date'].strftime('%d %b %Y')} with at least {info['agm_notice_days']} days' advance notice "
            f"(notice deadline: {info['notice_deadline_date'].strftime('%d %b %Y')}). "
            f"Please schedule the AGM and issue official notices immediately."
        )
        ok = _dispatch_once(
            reminder_key=r_key,
            reminder_type=ReminderType.AGM_NOTICE_DEADLINE,
            recipient=officer,
            target_date=info["notice_deadline_date"],
            category=NotificationCategory.MEETING,
            title=title,
            message=msg,
            link_url=reverse("meetings:list"),
            send_email=send_email,
            send_sms=send_sms,
        )
        if ok:
            sent_count += 1
    return sent_count


def run_all_constitutional_reminders(
    *,
    as_of_date: date | None = None,
    send_email: bool = True,
    send_sms: bool = True,
) -> dict[str, int]:
    """Run all 4 constitutional reminder engines and return per-category dispatch counts."""
    from core.migration_guard import is_migration_mode_active

    if is_migration_mode_active():
        return {
            "monthly_contributions": 0,
            "loan_installments": 0,
            "upcoming_meetings": 0,
            "agm_notice_deadline": 0,
            "total_sent": 0,
            "skipped_migration_mode": True,
        }
    today = as_of_date or timezone.localdate()
    c_cnt = dispatch_monthly_contribution_reminders(
        as_of_date=today, send_email=send_email, send_sms=send_sms
    )
    l_cnt = dispatch_loan_installment_reminders(
        as_of_date=today, send_email=send_email, send_sms=send_sms
    )
    m_cnt = dispatch_meeting_reminders(
        as_of_date=today, send_email=send_email, send_sms=send_sms
    )
    a_cnt = dispatch_agm_notice_deadline_reminders(
        as_of_date=today, send_email=send_email, send_sms=send_sms
    )
    return {
        "monthly_contributions": c_cnt,
        "loan_installments": l_cnt,
        "upcoming_meetings": m_cnt,
        "agm_notice_deadline": a_cnt,
        "total_sent": c_cnt + l_cnt + m_cnt + a_cnt,
    }

