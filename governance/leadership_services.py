"""
Corporate Governance Services for G-10 Self Help Group:
- Office Bearer Records with dynamic 2-year renewable tenure (`ConstitutionKey.OFFICER_TERM_YEARS`)
- AGM Elections (Nominations, Active Member Ballots, Official Tallies, Declaration & Induction)
- Formal Officer Handover Records & Office-Specific Verification Checklists
- Audit Committee (Formed strictly by Chairperson, Approved by Members via majority vote)
- Audit Report Uploads & Findings Resolution / Verification Workflow
- Constitution Amendment Tracking (2/3 Vote -> Registrar Submission -> Registrar Approval & Live Enactment)
"""

import calendar
import re
from datetime import date

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.models import User, UserRole
from accounts.permissions import (
    can_amend_constitution,
    can_audit_books,
    can_enact_governance_votes,
    can_form_audit_committee,
)
from core.constants import ConstitutionKey
from core.models import (
    ConstitutionSetting,
    NotificationCategory,
    check_two_thirds_majority,
    minimum_two_thirds_votes,
    parse_and_validate_setting_value,
)
from core.notifications import notify_user, notify_users
from core.services import get_int_setting, invalidate_constitution_cache
from governance.leadership_models import (
    AGMElection,
    AGMElectionStatus,
    AmendmentProposalStatus,
    AuditCommittee,
    AuditCommitteeApprovalVote,
    AuditCommitteeMember,
    AuditCommitteeRole,
    AuditCommitteeStatus,
    AuditCommitteeVoteDecision,
    AuditFinding,
    AuditOpinion,
    AuditReport,
    AuditReportStatus,
    ConstitutionAmendmentProposal,
    ElectionBallot,
    ElectionCandidate,
    FindingSeverity,
    FindingStatus,
    HandoverChecklistItem,
    HandoverStatus,
    OfficeBearerTerm,
    OfficerHandover,
    OfficeTitle,
    TermStatus,
)
from members.models import Member, MemberStatus


def _next_code(model_cls, field_name: str, prefix: str) -> str:
    codes = model_cls.objects.select_for_update().filter(
        **{f"{field_name}__startswith": prefix}
    ).values_list(field_name, flat=True)
    max_seq = 0
    for code in codes:
        match = re.search(r"(\d+)$", code or "")
        if match:
            max_seq = max(max_seq, int(match.group(1)))
    return f"{prefix}{max_seq + 1:04d}"


def add_years(base_date: date, years: int) -> date:
    """Calendar-accurate addition of `years` years (handles Feb 29 -> Feb 28 cleanly)."""
    target_year = base_date.year + years
    last_day = calendar.monthrange(target_year, base_date.month)[1]
    return date(target_year, base_date.month, min(base_date.day, last_day))


# Default office-specific constitutional handover checklists
DEFAULT_HANDOVER_CHECKLISTS: dict[str, list[tuple[str, str]]] = {
    OfficeTitle.CHAIRPERSON: [
        ("Governance", "Official G-10 Constitution & Signed Amendments Binder"),
        ("Governance", "AGM & Executive Meeting Agenda / Governance Dossiers"),
        ("Banking & Mandates", "I&M Bank Kitale Main Account Signatory Mandate Handover"),
    ],
    OfficeTitle.SECRETARY: [
        ("Official Registers", "Official Minutes Books (Regular Meetings & AGMs)"),
        ("Confidential Records", "Confidential Next of Kin & Trustee Register"),
        ("Statutory & Seal", "Group Common Seal, Stamp & Registrar of Societies Certificate/Files"),
        ("Banking & Mandates", "I&M Bank Kitale Main Account Signatory Mandate Handover"),
    ],
    OfficeTitle.TREASURER: [
        ("Financial Records", "General Ledger, Cashbook, Member Share & Loan Registers"),
        ("Banking & Mandates", "I&M Bank Kitale Cheque Books, Statements & Signatory Mandate Transition"),
        ("Cash & Imprest", "Petty Cash Box, Imprest Float Verification & Receipt Books"),
        ("Credit & Collateral", "Verified Secured Loan Collateral Files (Logbooks, Title Deeds & Lawyer Oaths)"),
    ],
    OfficeTitle.CHIEF_WHIP: [
        ("Attendance & Discipline", "Regular Meeting Attendance Roll Call & Time-Keeping Register"),
        ("Fines & Compliance", "Fines Register, Suspension Notices & Disciplinary Dossiers"),
    ],
}


# =============================================================================
# 1. Office Bearer Records (Dynamic 2-Year Tenure)
# =============================================================================


def get_current_office_bearers() -> dict[str, OfficeBearerTerm | None]:
    """Return a map of each constitutional `OfficeTitle` -> its current active `OfficeBearerTerm`."""
    active_terms = OfficeBearerTerm.objects.filter(status=TermStatus.ACTIVE).select_related(
        "member", "user", "election"
    )
    by_office = {t.office: t for t in active_terms}
    return {office: by_office.get(office) for office, _ in OfficeTitle.choices}


def get_officer_tenure_alerts(as_of_date: date | None = None, warning_days: int = 60) -> list[dict]:
    """Return active officers whose 2-year tenure has expired or is due for AGM election."""
    today = as_of_date or timezone.localdate()
    alerts: list[dict] = []
    for term in OfficeBearerTerm.objects.filter(status=TermStatus.ACTIVE).select_related("member"):
        days_left = (term.expected_end_date - today).days
        if days_left < 0:
            alerts.append(
                {
                    "term": term,
                    "severity": "danger",
                    "days_remaining": days_left,
                    "message": (
                        f"{term.get_office_display()} ({term.member.full_name}) 2-year tenure expired "
                        f"{abs(days_left)} day(s) ago on {term.expected_end_date.strftime('%d %b %Y')} — AGM election overdue."
                    ),
                }
            )
        elif days_left <= warning_days:
            alerts.append(
                {
                    "term": term,
                    "severity": "warning",
                    "days_remaining": days_left,
                    "message": (
                        f"{term.get_office_display()} ({term.member.full_name}) tenure ends in "
                        f"{days_left} day(s) on {term.expected_end_date.strftime('%d %b %Y')}."
                    ),
                }
            )
    return alerts


@transaction.atomic
def create_office_bearer_term(
    *,
    office: str,
    member: Member,
    start_date: date,
    recorded_by,
    election: AGMElection | None = None,
    term_years: int | None = None,
    notes: str = "",
    close_existing_active: bool = True,
) -> OfficeBearerTerm:
    """
    Record an official Office Bearer term reading tenure length from `ConstitutionKey.OFFICER_TERM_YEARS` (2 years).

    Automatically tracks sequential `term_number` & `is_reelected` when an officer is re-elected.
    """
    if not can_enact_governance_votes(recorded_by):
        raise PermissionDenied("Only the Chairperson or Secretary may record office bearer terms.")
    if office not in OfficeTitle.values:
        raise ValidationError({"office": "Select a valid constitutional office."})
    if member.status != MemberStatus.ACTIVE:
        raise ValidationError({"member": "Only active members may hold a constitutional office."})

    years = term_years if term_years is not None else get_int_setting(ConstitutionKey.OFFICER_TERM_YEARS)
    if years <= 0:
        raise ValidationError({"term_years": "Officer term duration must be at least 1 year."})

    # Close existing active holder for this office if requested
    existing_active = OfficeBearerTerm.objects.select_for_update().filter(
        office=office,
        status=TermStatus.ACTIVE,
    )
    if existing_active.exists():
        if not close_existing_active:
            raise ValidationError(
                f"There is already an active {OfficeTitle(office).label}. End the current term first."
            )
        for prev in existing_active:
            prev.status = TermStatus.COMPLETED
            prev.actual_end_date = start_date
            prev.end_reason = (
                f"Succeeded following AGM Election {election.election_code}."
                if election
                else "Term succeeded by newly appointed/elected officer."
            )
            prev.save(update_fields=["status", "actual_end_date", "end_reason", "updated_at"])

    prior_terms_count = OfficeBearerTerm.objects.filter(office=office, member=member).count()
    term_number = prior_terms_count + 1
    expected_end = add_years(start_date, years)
    term_code = _next_code(OfficeBearerTerm, "term_code", f"G10-OFF-{start_date.year}-")

    return OfficeBearerTerm.objects.create(
        term_code=term_code,
        office=office,
        member=member,
        user=member.user,
        election=election,
        term_number=term_number,
        term_years=years,
        is_reelected=term_number > 1,
        start_date=start_date,
        expected_end_date=expected_end,
        status=TermStatus.ACTIVE,
        notes=(notes or "").strip(),
        recorded_by=recorded_by,
    )


@transaction.atomic
def end_office_bearer_term(
    *,
    term: OfficeBearerTerm,
    ended_by,
    end_status: str = TermStatus.COMPLETED,
    actual_end_date: date | None = None,
    end_reason: str = "",
) -> OfficeBearerTerm:
    """Conclude an active office bearer term (Completed, Resigned, or Removed)."""
    if not can_enact_governance_votes(ended_by):
        raise PermissionDenied("Only the Chairperson or Secretary may end an office bearer term.")
    if end_status not in {TermStatus.COMPLETED, TermStatus.RESIGNED, TermStatus.REMOVED, TermStatus.DISSOLVED}:
        raise ValidationError({"end_status": "Invalid closing term status."})

    locked = OfficeBearerTerm.objects.select_for_update().get(pk=term.pk)
    if locked.status != TermStatus.ACTIVE:
        raise ValidationError("Only ACTIVE office bearer terms can be ended.")

    locked.status = end_status
    locked.actual_end_date = actual_end_date or timezone.localdate()
    locked.end_reason = (end_reason or "").strip()
    locked.save(update_fields=["status", "actual_end_date", "end_reason", "updated_at"])
    term.refresh_from_db()
    return term


# =============================================================================
# 2. AGM Elections (Nominations -> Ballots/Tally -> Declare -> Induct 2-Year Terms)
# =============================================================================


@transaction.atomic
def create_agm_election(
    *,
    title: str,
    financial_year: int,
    agm_date: date,
    agm_meeting_reference: str,
    created_by,
    notice_sent_date: date | None = None,
    notes: str = "",
) -> AGMElection:
    """Open an AGM Election cycle (Chairperson or Secretary), snapshotting constitutional 2-year term."""
    if not can_enact_governance_votes(created_by):
        raise PermissionDenied("Only the Chairperson or Secretary may open an AGM election.")
    if not (title or "").strip():
        raise ValidationError({"title": "Election title is required."})
    if not (agm_meeting_reference or "").strip():
        raise ValidationError({"agm_meeting_reference": "AGM meeting reference is required."})

    # Optional notice check against AGM_NOTICE_DAYS (warn-free if omitted, strictly validated if provided)
    min_notice_days = get_int_setting(ConstitutionKey.AGM_NOTICE_DAYS)
    if notice_sent_date is not None:
        days_notice = (agm_date - notice_sent_date).days
        if days_notice < min_notice_days:
            raise ValidationError(
                {
                    "notice_sent_date": (
                        f"Constitutional AGM notice requires at least {min_notice_days} days before AGM "
                        f"(provided {days_notice} days)."
                    )
                }
            )

    term_years = get_int_setting(ConstitutionKey.OFFICER_TERM_YEARS)
    eligible_count = Member.objects.filter(status=MemberStatus.ACTIVE).count()
    code = _next_code(AGMElection, "election_code", f"G10-ELC-{financial_year}-")

    election = AGMElection.objects.create(
        election_code=code,
        title=title.strip(),
        financial_year=financial_year,
        agm_date=agm_date,
        agm_meeting_reference=agm_meeting_reference.strip(),
        notice_sent_date=notice_sent_date,
        term_years=term_years,
        status=AGMElectionStatus.NOMINATIONS_OPEN,
        total_eligible_voters=eligible_count,
        presiding_officer=created_by,
        notes=(notes or "").strip(),
    )

    active_users = [
        m.user for m in Member.objects.filter(status=MemberStatus.ACTIVE, user__isnull=False).select_related("user")
    ]
    if active_users:
        notify_users(
            recipients=active_users,
            category=NotificationCategory.GOVERNANCE,
            title=f"AGM Elections Opened: {election.election_code}",
            message=(
                f"{election.title} scheduled for {agm_date.strftime('%d %b %Y')} "
                f"({term_years}-year office bearer terms). Nominations are now open."
            ),
            link_url=election.get_absolute_url(),
        )
    return election


@transaction.atomic
def nominate_election_candidate(
    *,
    election: AGMElection,
    office: str,
    member: Member,
    recorded_by,
    nominated_by: Member | None = None,
    seconded_by: Member | None = None,
    manifesto: str = "",
) -> ElectionCandidate:
    """Nominate an active member for a constitutional office at an AGM election."""
    if not can_enact_governance_votes(recorded_by):
        raise PermissionDenied("Only the Chairperson or Secretary may register AGM election nominations.")
    locked = AGMElection.objects.select_for_update().get(pk=election.pk)
    if locked.status != AGMElectionStatus.NOMINATIONS_OPEN:
        raise ValidationError("Nominations can only be added while NOMINATIONS_OPEN.")
    if office not in OfficeTitle.values:
        raise ValidationError({"office": "Select a valid constitutional office."})
    if member.status != MemberStatus.ACTIVE:
        raise ValidationError({"member": "Only active members may contest AGM elections."})
    if ElectionCandidate.objects.filter(election=locked, office=office, member=member).exists():
        raise ValidationError(f"{member.full_name} is already nominated for {OfficeTitle(office).label}.")

    return ElectionCandidate.objects.create(
        election=locked,
        office=office,
        member=member,
        nominated_by=nominated_by,
        seconded_by=seconded_by,
        manifesto=(manifesto or "").strip(),
    )


@transaction.atomic
def open_election_voting(*, election: AGMElection, opened_by) -> AGMElection:
    """Transition an AGM election from NOMINATIONS_OPEN -> VOTING_OPEN."""
    if not can_enact_governance_votes(opened_by):
        raise PermissionDenied("Only the Chairperson or Secretary may open AGM election voting.")
    locked = AGMElection.objects.select_for_update().get(pk=election.pk)
    if locked.status != AGMElectionStatus.NOMINATIONS_OPEN:
        raise ValidationError("Voting can only be opened from NOMINATIONS_OPEN status.")
    if not locked.candidates.exists():
        raise ValidationError("Register at least one candidate before opening AGM voting.")

    locked.status = AGMElectionStatus.VOTING_OPEN
    locked.total_eligible_voters = Member.objects.filter(status=MemberStatus.ACTIVE).count()
    locked.save(update_fields=["status", "total_eligible_voters", "updated_at"])
    election.refresh_from_db()
    return election


@transaction.atomic
def cast_election_ballot(
    *,
    election: AGMElection,
    candidate: ElectionCandidate,
    voter_member: Member,
    cast_by,
) -> ElectionBallot:
    """
    Cast a single active-member vote for `candidate` in their contested office.
    Automatically increments `candidate.votes_received` and enforces 1 ballot per member per office.
    """
    locked_election = AGMElection.objects.select_for_update().get(pk=election.pk)
    if locked_election.status != AGMElectionStatus.VOTING_OPEN:
        raise ValidationError("Ballots may only be cast while AGM election voting is OPEN.")
    if voter_member.status != MemberStatus.ACTIVE:
        raise PermissionDenied("Only active members may vote in AGM elections.")
    if candidate.election_id != locked_election.pk:
        raise ValidationError("Candidate does not belong to this AGM election.")

    # Ensure user is casting their own ballot (or officer recording an in-room ballot)
    is_own = voter_member.user_id is not None and voter_member.user_id == cast_by.id
    if not (is_own or can_enact_governance_votes(cast_by)):
        raise PermissionDenied("You may only cast your own AGM election ballot.")

    if ElectionBallot.objects.filter(
        election=locked_election,
        office=candidate.office,
        voter_member=voter_member,
    ).exists():
        raise ValidationError(
            f"{voter_member.full_name} has already voted for {candidate.get_office_display()} in this election."
        )

    ballot = ElectionBallot.objects.create(
        election=locked_election,
        office=candidate.office,
        voter_member=voter_member,
        candidate=candidate,
        cast_by=cast_by,
    )
    locked_cand = ElectionCandidate.objects.select_for_update().get(pk=candidate.pk)
    locked_cand.votes_received = locked_cand.ballots.count()
    locked_cand.save(update_fields=["votes_received"])
    candidate.refresh_from_db()
    return ballot


@transaction.atomic
def declare_election_results(*, election: AGMElection, declared_by) -> AGMElection:
    """
    Verify tallies per contested office, prevent unbreakable ties, mark winners,
    and move election `VOTING_OPEN -> RESULTS_DECLARED`.
    """
    if not can_enact_governance_votes(declared_by):
        raise PermissionDenied("Only the Chairperson or Secretary may declare AGM election results.")

    locked = AGMElection.objects.select_for_update().get(pk=election.pk)
    if locked.status != AGMElectionStatus.VOTING_OPEN:
        raise ValidationError("Results can only be declared from VOTING_OPEN status.")

    contested_offices = list(locked.candidates.values_list("office", flat=True).distinct())
    if not contested_offices:
        raise ValidationError("No candidates exist to declare results.")

    for office in contested_offices:
        cands = list(
            ElectionCandidate.objects.select_for_update()
            .filter(election=locked, office=office)
            .order_by("-votes_received", "id")
        )
        top_votes = cands[0].votes_received
        if top_votes == 0 and len(cands) > 1:
            raise ValidationError(
                f"No votes have been cast for {OfficeTitle(office).label}."
            )
        tied = [c for c in cands if c.votes_received == top_votes]
        if len(tied) > 1:
            names = ", ".join(c.member.full_name for c in tied)
            raise ValidationError(
                f"Tie detected for {OfficeTitle(office).label} ({top_votes} votes each: {names}). "
                f"Break the tie before declaring results."
            )
        for idx, c in enumerate(cands):
            c.is_winner = idx == 0
            c.save(update_fields=["is_winner"])

    locked.status = AGMElectionStatus.RESULTS_DECLARED
    locked.declared_by = declared_by
    locked.declared_at = timezone.now()
    locked.save(update_fields=["status", "declared_by", "declared_at", "updated_at"])
    election.refresh_from_db()
    return election


@transaction.atomic
def induct_election_winners(
    *,
    election: AGMElection,
    inducted_by,
    induction_date: date | None = None,
    create_handover_dossiers: bool = True,
) -> dict[str, list]:
    """
    Induct all declared AGM election winners into official `OFFICER_TERM_YEARS` (2-year)
    `OfficeBearerTerm` records, closing outgoing terms and automatically generating
    formal `OfficerHandover` dossiers (with office-specific checklists) when an office changes hands!
    """
    if not can_enact_governance_votes(inducted_by):
        raise PermissionDenied("Only the Chairperson or Secretary may induct AGM election winners.")

    locked = AGMElection.objects.select_for_update().get(pk=election.pk)
    if locked.status != AGMElectionStatus.RESULTS_DECLARED:
        raise ValidationError("Winners can only be inducted after election results are DECLARED.")

    winners = list(
        locked.candidates.filter(is_winner=True).select_related("member", "member__user")
    )
    if not winners:
        raise ValidationError("No winning candidates found to induct.")

    start_dt = induction_date or locked.agm_date
    created_terms: list[OfficeBearerTerm] = []
    created_handovers: list[OfficerHandover] = []

    for winner in winners:
        outgoing = OfficeBearerTerm.objects.filter(
            office=winner.office,
            status=TermStatus.ACTIVE,
        ).select_related("member").first()

        new_term = create_office_bearer_term(
            office=winner.office,
            member=winner.member,
            start_date=start_dt,
            recorded_by=inducted_by,
            election=locked,
            term_years=locked.term_years,
            notes=f"Elected at {locked.agm_meeting_reference} ({winner.votes_received} votes).",
            close_existing_active=True,
        )
        created_terms.append(new_term)

        # Create handover dossier automatically when transitioning from an outgoing officer
        if create_handover_dossiers and outgoing is not None and outgoing.member_id != winner.member_id:
            handover = create_officer_handover(
                incoming_term=new_term,
                outgoing_term=outgoing,
                handover_date=start_dt,
                created_by=inducted_by,
                election=locked,
                summary_notes=(
                    f"AGM {locked.financial_year} transition from {outgoing.member.full_name} "
                    f"to {winner.member.full_name} ({new_term.get_office_display()})."
                ),
            )
            created_handovers.append(handover)

    locked.status = AGMElectionStatus.INDUCTED
    locked.inducted_by = inducted_by
    locked.inducted_at = timezone.now()
    locked.save(update_fields=["status", "inducted_by", "inducted_at", "updated_at"])
    election.refresh_from_db()

    return {"terms": created_terms, "handovers": created_handovers}


# =============================================================================
# 3. Officer Handover Records & Multi-Party Sign-Off
# =============================================================================


@transaction.atomic
def create_officer_handover(
    *,
    incoming_term: OfficeBearerTerm,
    created_by,
    outgoing_term: OfficeBearerTerm | None = None,
    handover_date: date | None = None,
    election: AGMElection | None = None,
    summary_notes: str = "",
    financial_balances_snapshot: str = "",
    documents_handed_over: str = "",
    handover_document=None,
) -> OfficerHandover:
    """Create an official Officer Handover dossier pre-populated with office-specific checklist items."""
    if not can_enact_governance_votes(created_by):
        raise PermissionDenied("Only the Chairperson or Secretary may create officer handover records.")

    h_date = handover_date or timezone.localdate()
    code = _next_code(OfficerHandover, "handover_code", f"G10-HND-{h_date.year}-")

    handover = OfficerHandover.objects.create(
        handover_code=code,
        office=incoming_term.office,
        election=election or incoming_term.election,
        outgoing_term=outgoing_term,
        incoming_term=incoming_term,
        outgoing_member=outgoing_term.member if outgoing_term else None,
        incoming_member=incoming_term.member,
        handover_date=h_date,
        status=HandoverStatus.DRAFT,
        summary_notes=(summary_notes or "").strip(),
        financial_balances_snapshot=(financial_balances_snapshot or "").strip(),
        documents_handed_over=(documents_handed_over or "").strip(),
        handover_document=handover_document,
        created_by=created_by,
    )

    for cat, item_label in DEFAULT_HANDOVER_CHECKLISTS.get(incoming_term.office, []):
        HandoverChecklistItem.objects.create(
            handover=handover,
            category=cat,
            item_name=item_label,
        )
    return handover


@transaction.atomic
def verify_handover_item(
    *,
    item: HandoverChecklistItem,
    verified_by,
    condition_notes: str = "",
) -> HandoverChecklistItem:
    """Mark an individual handover checklist item as physically verified."""
    handover = item.handover
    is_party = (
        (handover.outgoing_member and handover.outgoing_member.user_id == verified_by.id)
        or (handover.incoming_member and handover.incoming_member.user_id == verified_by.id)
        or can_enact_governance_votes(verified_by)
    )
    if not is_party:
        raise PermissionDenied(
            "Only the outgoing officer, incoming officer, Chairperson, or Secretary may verify handover items."
        )
    locked = HandoverChecklistItem.objects.select_for_update().get(pk=item.pk)
    locked.is_verified = True
    locked.condition_notes = (condition_notes or locked.condition_notes).strip()
    locked.verified_by = verified_by
    locked.verified_at = timezone.now()
    locked.save(update_fields=["is_verified", "condition_notes", "verified_by", "verified_at"])
    item.refresh_from_db()
    return item


@transaction.atomic
def sign_handover_outgoing(*, handover: OfficerHandover, signed_by) -> OfficerHandover:
    """Outgoing officer (or Chair/Secretary on record) signs off the handover inventory."""
    locked = OfficerHandover.objects.select_for_update().select_related("outgoing_member").get(pk=handover.pk)
    if locked.status != HandoverStatus.DRAFT:
        raise ValidationError("Outgoing sign-off is only allowed on DRAFT handover records.")
    is_outgoing = locked.outgoing_member and locked.outgoing_member.user_id == signed_by.id
    if not (is_outgoing or can_enact_governance_votes(signed_by)):
        raise PermissionDenied("Only the outgoing officer (or Chairperson/Secretary) may sign outgoing handover.")

    locked.outgoing_signed_by = signed_by
    locked.outgoing_signed_at = timezone.now()
    locked.status = HandoverStatus.OUTGOING_SIGNED
    locked.save(update_fields=["outgoing_signed_by", "outgoing_signed_at", "status", "updated_at"])
    handover.refresh_from_db()
    return handover


@transaction.atomic
def accept_handover_incoming(*, handover: OfficerHandover, accepted_by) -> OfficerHandover:
    """Incoming officer formally accepts custody of all handed-over records and assets."""
    locked = OfficerHandover.objects.select_for_update().select_related("incoming_member").get(pk=handover.pk)
    if locked.status != HandoverStatus.OUTGOING_SIGNED:
        raise ValidationError("Handover must be signed by the outgoing officer before incoming acceptance.")
    is_incoming = locked.incoming_member and locked.incoming_member.user_id == accepted_by.id
    if not (is_incoming or can_enact_governance_votes(accepted_by)):
        raise PermissionDenied("Only the incoming officer (or Chairperson/Secretary) may accept handover.")

    locked.incoming_signed_by = accepted_by
    locked.incoming_signed_at = timezone.now()
    locked.status = HandoverStatus.INCOMING_ACCEPTED
    locked.save(update_fields=["incoming_signed_by", "incoming_signed_at", "status", "updated_at"])
    handover.refresh_from_db()
    return handover


@transaction.atomic
def witness_and_complete_handover(*, handover: OfficerHandover, witnessed_by) -> OfficerHandover:
    """Chairperson or Secretary witnesses and finalizes the completed officer handover."""
    if not can_enact_governance_votes(witnessed_by):
        raise PermissionDenied("Only the Chairperson or Secretary may witness and complete a handover.")
    locked = OfficerHandover.objects.select_for_update().get(pk=handover.pk)
    if locked.status != HandoverStatus.INCOMING_ACCEPTED:
        raise ValidationError("Handover must be signed by both outgoing and incoming officers before witnessing.")
    if locked.checklist_items.filter(is_verified=False).exists():
        raise ValidationError("All handover checklist items must be verified before completing the handover.")

    locked.witnessed_by = witnessed_by
    locked.witnessed_at = timezone.now()
    locked.status = HandoverStatus.COMPLETED
    locked.save(update_fields=["witnessed_by", "witnessed_at", "status", "updated_at"])
    handover.refresh_from_db()
    return handover


# =============================================================================
# 4. Audit Committee (Formed by Chairperson & Approved by Members) + Reports & Findings
# =============================================================================


@transaction.atomic
def form_audit_committee(
    *,
    name: str,
    financial_year: int,
    mandate: str,
    member_appointments: list[tuple[Member, str]],
    formed_by,
    formed_date: date | None = None,
) -> AuditCommittee:
    """
    Form an Audit Committee — STRICTLY Chairperson ONLY (`can_form_audit_committee`).

    Starts in `PROPOSED` status and MUST be approved by a majority of active members before becoming active.
    """
    if not can_form_audit_committee(formed_by):
        raise PermissionDenied("Constitutional rule: ONLY the Chairperson may form an Audit Committee.")
    if not (name or "").strip():
        raise ValidationError({"name": "Audit committee name is required."})
    if not (mandate or "").strip():
        raise ValidationError({"mandate": "Audit committee mandate is required."})
    if not member_appointments:
        raise ValidationError("Appoint at least one active member to the Audit Committee.")

    f_date = formed_date or timezone.localdate()
    eligible_count = Member.objects.filter(status=MemberStatus.ACTIVE).count()
    code = _next_code(AuditCommittee, "committee_code", f"G10-AUDC-{financial_year}-")

    committee = AuditCommittee.objects.create(
        committee_code=code,
        name=name.strip(),
        financial_year=financial_year,
        mandate=mandate.strip(),
        formed_date=f_date,
        formed_by=formed_by,
        status=AuditCommitteeStatus.PROPOSED,
        total_eligible_members=eligible_count,
    )

    seen_ids: set[int] = set()
    for member, role in member_appointments:
        if member.status != MemberStatus.ACTIVE:
            raise ValidationError(f"Only active members may serve on the Audit Committee ({member.full_name}).")
        if member.pk in seen_ids:
            continue
        seen_ids.add(member.pk)
        AuditCommitteeMember.objects.create(
            committee=committee,
            member=member,
            role=role or AuditCommitteeRole.MEMBER,
            appointed_date=f_date,
        )

    active_users = [
        m.user for m in Member.objects.filter(status=MemberStatus.ACTIVE, user__isnull=False).select_related("user")
    ]
    if active_users:
        notify_users(
            recipients=active_users,
            category=NotificationCategory.GOVERNANCE,
            title=f"Member Approval Needed: {committee.name} ({code})",
            message=(
                f"The Chairperson has formed Audit Committee '{committee.name}' for FY {financial_year}. "
                f"Majority member approval ({committee.required_majority_votes}/{eligible_count}) is required."
            ),
            link_url=committee.get_absolute_url(),
        )
    return committee


@transaction.atomic
def cast_audit_committee_vote(
    *,
    committee: AuditCommittee,
    voter_member: Member,
    decision: str,
    voted_by,
    comment: str = "",
) -> AuditCommitteeApprovalVote:
    """
    Record an active member's approval/rejection vote on a Chairperson-formed Audit Committee.

    Automatically promotes `PROPOSED -> APPROVED_ACTIVE` once a strict majority (>50%) of
    active members approve, or `-> REJECTED` if a majority reject!
    """
    locked = AuditCommittee.objects.select_for_update().get(pk=committee.pk)
    if locked.status != AuditCommitteeStatus.PROPOSED:
        raise ValidationError("Voting is only open while the Audit Committee is awaiting member approval.")
    if voter_member.status != MemberStatus.ACTIVE:
        raise PermissionDenied("Only active members may vote on Audit Committee approval.")

    is_own = voter_member.user_id is not None and voter_member.user_id == voted_by.id
    if not (is_own or can_enact_governance_votes(voted_by)):
        raise PermissionDenied("You may only cast your own member approval vote.")
    if AuditCommitteeApprovalVote.objects.filter(committee=locked, voter_member=voter_member).exists():
        raise ValidationError(f"{voter_member.full_name} has already voted on this Audit Committee.")

    vote = AuditCommitteeApprovalVote.objects.create(
        committee=locked,
        voter_member=voter_member,
        decision=decision,
        comment=(comment or "").strip(),
        voted_by=voted_by,
    )

    eligible = locked.total_eligible_members or Member.objects.filter(status=MemberStatus.ACTIVE).count()
    approves = locked.approve_votes_count
    rejects = locked.reject_votes_count

    if approves * 2 > eligible:
        locked.status = AuditCommitteeStatus.APPROVED_ACTIVE
        locked.approved_date = timezone.localdate()
        locked.approved_recorded_by = voted_by
        locked.save(update_fields=["status", "approved_date", "approved_recorded_by", "updated_at"])
    elif rejects * 2 >= eligible:
        locked.status = AuditCommitteeStatus.REJECTED
        locked.save(update_fields=["status", "updated_at"])

    committee.refresh_from_db()
    return vote


@transaction.atomic
def record_audit_committee_meeting_approval(
    *,
    committee: AuditCommittee,
    meeting_reference: str,
    total_eligible_members: int,
    votes_in_favor: int,
    votes_against: int = 0,
    approved_date: date | None = None,
    recorded_by=None,
) -> AuditCommittee:
    """Record a General Meeting majority member approval vote on a Chairperson-formed Audit Committee."""
    if not can_enact_governance_votes(recorded_by):
        raise PermissionDenied("Only the Chairperson or Secretary may record a meeting approval vote.")
    if not (meeting_reference or "").strip():
        raise ValidationError({"meeting_reference": "Meeting reference is required."})
    if total_eligible_members <= 0 or votes_in_favor + votes_against > total_eligible_members:
        raise ValidationError("Invalid vote counts provided.")

    locked = AuditCommittee.objects.select_for_update().get(pk=committee.pk)
    if locked.status != AuditCommitteeStatus.PROPOSED:
        raise ValidationError("Only PROPOSED Audit Committees can record member approval.")

    locked.approval_meeting_reference = meeting_reference.strip()
    locked.total_eligible_members = total_eligible_members
    locked.meeting_votes_in_favor = votes_in_favor
    locked.meeting_votes_against = votes_against
    locked.approved_recorded_by = recorded_by
    if votes_in_favor * 2 > total_eligible_members:
        locked.status = AuditCommitteeStatus.APPROVED_ACTIVE
        locked.approved_date = approved_date or timezone.localdate()
    else:
        locked.status = AuditCommitteeStatus.REJECTED
    locked.save()
    committee.refresh_from_db()
    return committee


@transaction.atomic
def dissolve_audit_committee(
    *,
    committee: AuditCommittee,
    dissolved_by,
    dissolved_date: date | None = None,
) -> AuditCommittee:
    """Dissolve an active Audit Committee (Chairperson only)."""
    if not can_form_audit_committee(dissolved_by):
        raise PermissionDenied("Only the Chairperson may dissolve an Audit Committee.")
    locked = AuditCommittee.objects.select_for_update().get(pk=committee.pk)
    if locked.status != AuditCommitteeStatus.APPROVED_ACTIVE:
        raise ValidationError("Only APPROVED_ACTIVE Audit Committees can be dissolved.")
    locked.status = AuditCommitteeStatus.DISSOLVED
    locked.dissolved_date = dissolved_date or timezone.localdate()
    locked.dissolved_by = dissolved_by
    locked.save(update_fields=["status", "dissolved_date", "dissolved_by", "updated_at"])
    committee.refresh_from_db()
    return committee


def can_submit_audit_report(user, committee: AuditCommittee | None = None) -> bool:
    """
    Return True if `user` is the constitutional Auditor (`AUDIT_BOOKS`) OR an appointed
    member of an APPROVED_ACTIVE Audit Committee.
    """
    if not user or not user.is_authenticated or not user.is_active:
        return False
    if can_audit_books(user):
        return True
    member = getattr(user, "member_profile", None)
    if member is None:
        return False
    qs = AuditCommitteeMember.objects.filter(
        member=member,
        committee__status=AuditCommitteeStatus.APPROVED_ACTIVE,
    )
    if committee is not None:
        qs = qs.filter(committee=committee)
    return qs.exists()


@transaction.atomic
def submit_audit_report(
    *,
    title: str,
    financial_year: int,
    period_start: date,
    period_end: date,
    opinion: str,
    executive_summary: str,
    report_file,
    submitted_by,
    committee: AuditCommittee | None = None,
    submitted_date: date | None = None,
) -> AuditReport:
    """
    Upload and submit an official Audit Report.

    RBAC: Strictly Auditor (`AUDIT_BOOKS`) OR appointed member of an APPROVED_ACTIVE Audit Committee.
    If `committee` is linked, it MUST be `APPROVED_ACTIVE` (unapproved committees cannot submit reports).
    """
    if committee is not None and committee.status != AuditCommitteeStatus.APPROVED_ACTIVE:
        raise ValidationError(
            "An Audit Committee must be approved by members (APPROVED_ACTIVE) before submitting audit reports."
        )
    if not can_submit_audit_report(submitted_by, committee=committee):
        raise PermissionDenied(
            "Only the Group Auditor or an appointed member of an approved Audit Committee may upload Audit Reports."
        )
    if period_end < period_start:
        raise ValidationError({"period_end": "Audit period end date cannot be earlier than start date."})
    if not report_file:
        raise ValidationError({"report_file": "Please upload the signed Audit Report document."})

    s_date = submitted_date or timezone.localdate()
    code = _next_code(AuditReport, "report_code", f"G10-AUDR-{financial_year}-")
    report = AuditReport.objects.create(
        report_code=code,
        committee=committee,
        financial_year=financial_year,
        period_start=period_start,
        period_end=period_end,
        title=title.strip(),
        opinion=opinion,
        executive_summary=executive_summary.strip(),
        report_file=report_file,
        submitted_by=submitted_by,
        submitted_date=s_date,
        status=AuditReportStatus.SUBMITTED,
    )

    officers = User.objects.filter(
        role__in=[UserRole.CHAIRPERSON, UserRole.SECRETARY, UserRole.TREASURER],
        is_active=True,
    )
    notify_users(
        recipients=officers,
        category=NotificationCategory.GOVERNANCE,
        title=f"Audit Report Submitted: {code} (FY {financial_year})",
        message=f"'{report.title}' submitted with {report.get_opinion_display()}.",
        link_url=report.get_absolute_url(),
    )
    return report


@transaction.atomic
def present_audit_report_at_agm(
    *,
    report: AuditReport,
    agm_meeting_reference: str,
    agm_presented_date: date,
    recorded_by,
) -> AuditReport:
    """Record formal presentation of an Audit Report at the AGM."""
    if not (can_enact_governance_votes(recorded_by) or can_audit_books(recorded_by)):
        raise PermissionDenied("Only the Chairperson, Secretary, or Auditor may record AGM presentation.")
    locked = AuditReport.objects.select_for_update().get(pk=report.pk)
    locked.agm_meeting_reference = agm_meeting_reference.strip()
    locked.agm_presented_date = agm_presented_date
    if locked.status == AuditReportStatus.SUBMITTED:
        locked.status = AuditReportStatus.PRESENTED_TO_AGM
    locked.save(update_fields=["agm_meeting_reference", "agm_presented_date", "status", "updated_at"])
    report.refresh_from_db()
    return report


@transaction.atomic
def add_audit_finding(
    *,
    report: AuditReport,
    area: str,
    title: str,
    severity: str,
    description: str,
    recommendation: str,
    created_by,
    responsible_officer: User | None = None,
    due_date: date | None = None,
) -> AuditFinding:
    """Log an audit finding against an Audit Report (Auditor or approved Audit Committee member)."""
    if not can_submit_audit_report(created_by, committee=report.committee):
        raise PermissionDenied(
            "Only the Group Auditor or an approved Audit Committee member may log audit findings."
        )
    code = _next_code(AuditFinding, "finding_code", f"G10-FND-{report.financial_year}-")
    finding = AuditFinding.objects.create(
        finding_code=code,
        report=report,
        area=(area or "General Compliance").strip(),
        title=title.strip(),
        severity=severity,
        description=description.strip(),
        recommendation=recommendation.strip(),
        responsible_officer=responsible_officer,
        due_date=due_date,
        status=FindingStatus.OPEN,
        created_by=created_by,
    )
    if responsible_officer:
        notify_user(
            recipient=responsible_officer,
            category=NotificationCategory.GOVERNANCE,
            title=f"Audit Finding Assigned ({finding.get_severity_display()}): {code}",
            message=f"{finding.title} ({report.report_code}) — Recommendation: {finding.recommendation[:160]}",
            link_url=report.get_absolute_url(),
        )
    return finding


@transaction.atomic
def update_audit_finding(
    *,
    finding: AuditFinding,
    status: str,
    updated_by,
    management_response: str = "",
) -> AuditFinding:
    """
    Update an Audit Finding:
    - Management (`responsible_officer`, Chairperson, Secretary, Treasurer) may respond and set
      `IN_PROGRESS` or `RESOLVED`.
    - ONLY the Group Auditor or an active approved Audit Committee member may set `VERIFIED_CLOSED`!
    """
    locked = AuditFinding.objects.select_for_update().select_related("report", "report__committee").get(pk=finding.pk)
    is_auditor = can_submit_audit_report(updated_by, committee=locked.report.committee)
    is_management = (
        locked.responsible_officer_id == updated_by.id
        or can_enact_governance_votes(updated_by)
        or getattr(updated_by, "role", None) == UserRole.TREASURER
    )

    if status == FindingStatus.VERIFIED_CLOSED:
        if not is_auditor:
            raise PermissionDenied(
                "Only the Group Auditor or an approved Audit Committee member may verify and close findings."
            )
        locked.verified_by = updated_by
        locked.verified_at = timezone.now()
    elif not (is_auditor or is_management):
        raise PermissionDenied("You do not have permission to update this audit finding.")

    if status == FindingStatus.RESOLVED and locked.resolved_at is None:
        locked.resolved_at = timezone.now()
    if management_response:
        locked.management_response = management_response.strip()

    locked.status = status
    locked.save()

    # Automatically mark AuditReport CLOSED if all findings are VERIFIED_CLOSED and presented at AGM
    report = locked.report
    if (
        report.findings.exists()
        and not report.findings.exclude(status=FindingStatus.VERIFIED_CLOSED).exists()
        and report.status == AuditReportStatus.PRESENTED_TO_AGM
    ):
        report.status = AuditReportStatus.CLOSED
        report.save(update_fields=["status", "updated_at"])

    finding.refresh_from_db()
    return finding


# =============================================================================
# 5. Constitution Amendment Tracking (2/3 Vote -> Registrar Submission -> Approval)
# =============================================================================


@transaction.atomic
def create_amendment_proposal(
    *,
    title: str,
    clause_reference: str,
    proposed_text_or_value: str,
    rationale: str,
    proposed_by,
    target_setting: ConstitutionSetting | None = None,
    current_text_or_value: str = "",
    proposed_date: date | None = None,
) -> ConstitutionAmendmentProposal:
    """Create a DRAFT constitutional amendment proposal (validating typed value if linked to a setting)."""
    if not (can_amend_constitution(proposed_by) or can_enact_governance_votes(proposed_by)):
        raise PermissionDenied("Only the Chairperson, Secretary, or System Admin may draft amendment proposals.")
    if not (title or "").strip():
        raise ValidationError({"title": "Proposal title is required."})

    proposed_clean = (proposed_text_or_value or "").strip()
    current_clean = (current_text_or_value or "").strip()

    if target_setting is not None:
        proposed_clean = parse_and_validate_setting_value(target_setting.value_type, proposed_clean)
        if proposed_clean == target_setting.raw_value:
            raise ValidationError(
                {"proposed_text_or_value": "Proposed setting value is identical to the current value."}
            )
        if not current_clean:
            current_clean = target_setting.raw_value

    p_date = proposed_date or timezone.localdate()
    code = _next_code(ConstitutionAmendmentProposal, "proposal_code", f"G10-AMD-{p_date.year}-")

    return ConstitutionAmendmentProposal.objects.create(
        proposal_code=code,
        title=title.strip(),
        clause_reference=clause_reference.strip(),
        target_setting=target_setting,
        current_text_or_value=current_clean,
        proposed_text_or_value=proposed_clean,
        rationale=rationale.strip(),
        proposed_by=proposed_by,
        proposed_date=p_date,
        status=AmendmentProposalStatus.DRAFT,
    )


@transaction.atomic
def record_amendment_vote(
    *,
    proposal: ConstitutionAmendmentProposal,
    meeting_reference: str,
    vote_date: date,
    total_eligible_members: int,
    votes_in_favor: int,
    votes_against: int = 0,
    votes_abstained: int = 0,
    recorded_by=None,
) -> ConstitutionAmendmentProposal:
    """
    Record the General Meeting vote on a constitutional amendment proposal.

    Strictly checks the 2/3 majority rule (`votes_in_favor * 3 >= total_eligible_members * 2`):
    - Passed -> `VOTED_PASSED` (eligible for Registrar of Societies submission)
    - Failed -> `VOTED_REJECTED` (cannot be submitted to Registrar)
    """
    if not can_enact_governance_votes(recorded_by):
        raise PermissionDenied("Only the Chairperson or Secretary may record constitutional amendment votes.")
    if not (meeting_reference or "").strip():
        raise ValidationError({"meeting_reference": "General meeting / AGM reference is required."})
    if total_eligible_members <= 0 or votes_in_favor + votes_against + votes_abstained > total_eligible_members:
        raise ValidationError("Invalid vote counts: votes cast cannot exceed total eligible members.")

    locked = ConstitutionAmendmentProposal.objects.select_for_update().get(pk=proposal.pk)
    if locked.status != AmendmentProposalStatus.DRAFT:
        raise ValidationError("Only DRAFT amendment proposals can record a General Meeting vote.")

    locked.meeting_reference = meeting_reference.strip()
    locked.vote_date = vote_date
    locked.total_eligible_members = total_eligible_members
    locked.votes_in_favor = votes_in_favor
    locked.votes_against = votes_against
    locked.votes_abstained = votes_abstained
    locked.vote_recorded_by = recorded_by

    if check_two_thirds_majority(votes_in_favor, total_eligible_members):
        locked.status = AmendmentProposalStatus.VOTED_PASSED
    else:
        locked.status = AmendmentProposalStatus.VOTED_REJECTED

    locked.save()
    proposal.refresh_from_db()
    return proposal


@transaction.atomic
def submit_amendment_to_registrar(
    *,
    proposal: ConstitutionAmendmentProposal,
    registrar_submission_reference: str,
    submitted_by,
    registrar_submitted_date: date | None = None,
    registrar_submission_document=None,
) -> ConstitutionAmendmentProposal:
    """Submit a 2/3-passed constitutional amendment to the Registrar of Societies (Kenya)."""
    if not can_enact_governance_votes(submitted_by):
        raise PermissionDenied("Only the Chairperson or Secretary may submit amendments to the Registrar.")
    if not (registrar_submission_reference or "").strip():
        raise ValidationError({"registrar_submission_reference": "Registrar submission reference is required."})

    locked = ConstitutionAmendmentProposal.objects.select_for_update().get(pk=proposal.pk)
    if locked.status != AmendmentProposalStatus.VOTED_PASSED or not locked.meets_two_thirds_rule:
        raise ValidationError(
            "Constitutional rule: Only amendments passed by a verified 2/3 majority vote may be "
            "submitted to the Registrar of Societies."
        )

    locked.registrar_submission_reference = registrar_submission_reference.strip()
    locked.registrar_submitted_date = registrar_submitted_date or timezone.localdate()
    if registrar_submission_document is not None:
        locked.registrar_submission_document = registrar_submission_document
    locked.submitted_to_registrar_by = submitted_by
    locked.status = AmendmentProposalStatus.SUBMITTED_TO_REGISTRAR
    locked.save()
    proposal.refresh_from_db()
    return proposal


@transaction.atomic
def record_amendment_registrar_decision(
    *,
    proposal: ConstitutionAmendmentProposal,
    approved: bool,
    recorded_by,
    registrar_approval_reference: str = "",
    registrar_approval_date: date | None = None,
    registrar_approval_document=None,
    registrar_remarks: str = "",
) -> ConstitutionAmendmentProposal:
    """
    Record the Registrar of Societies' decision on a submitted constitutional amendment.

    - If `approved=True`: requires `registrar_approval_reference` & date, sets `REGISTRAR_APPROVED`,
      and if linked to a `ConstitutionSetting`, AUTOMATICALLY enacts the versioned amendment via
      `setting.amend(..., registrar_approved=True)` and invalidates the settings cache!
    - If `approved=False`: sets `REGISTRAR_REJECTED` without altering any live constitutional setting.
    """
    if not can_enact_governance_votes(recorded_by):
        raise PermissionDenied("Only the Chairperson or Secretary may record Registrar decisions.")

    locked = ConstitutionAmendmentProposal.objects.select_for_update().select_related("target_setting").get(
        pk=proposal.pk
    )
    if locked.status != AmendmentProposalStatus.SUBMITTED_TO_REGISTRAR or not locked.meets_two_thirds_rule:
        raise ValidationError(
            "Amendment must be SUBMITTED_TO_REGISTRAR (with a passed 2/3 vote) before recording Registrar decision."
        )

    decision_date = registrar_approval_date or timezone.localdate()
    locked.registrar_remarks = (registrar_remarks or "").strip()
    locked.enacted_by = recorded_by

    if not approved:
        if not locked.registrar_remarks:
            raise ValidationError({"registrar_remarks": "Please record the Registrar's reason for declining."})
        locked.registrar_approved = False
        locked.registrar_approval_date = decision_date
        locked.status = AmendmentProposalStatus.REGISTRAR_REJECTED
        locked.save()
        proposal.refresh_from_db()
        return proposal

    if not (registrar_approval_reference or "").strip():
        raise ValidationError(
            {"registrar_approval_reference": "Registrar of Societies approval reference is required."}
        )

    locked.registrar_approved = True
    locked.registrar_approval_reference = registrar_approval_reference.strip()
    locked.registrar_approval_date = decision_date
    if registrar_approval_document is not None:
        locked.registrar_approval_document = registrar_approval_document
    locked.status = AmendmentProposalStatus.REGISTRAR_APPROVED

    # Automatically enact linked ConstitutionSetting upon Registrar of Societies approval!
    if locked.target_setting is not None:
        history_entry = locked.target_setting.amend(
            new_value=locked.proposed_text_or_value,
            meeting_reference=locked.meeting_reference,
            amendment_date=locked.vote_date or decision_date,
            approved_by=recorded_by,
            total_eligible_members=locked.total_eligible_members,
            votes_in_favor=locked.votes_in_favor,
            votes_against=locked.votes_against,
            votes_abstained=locked.votes_abstained,
            approver_names=f"{recorded_by.display_name} ({locked.proposal_code})",
            registrar_approved=True,
            registrar_reference=locked.registrar_approval_reference,
            registrar_approval_date=decision_date,
            reason=f"{locked.title}: {locked.rationale}",
        )
        invalidate_constitution_cache()
        locked.applied_history_entry = history_entry

    locked.save()
    proposal.refresh_from_db()
    return proposal

