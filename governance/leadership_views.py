"""
Views for G-10 Corporate Governance:
- Office Bearers (2-Year Tenure) & Officer Handovers
- AGM Elections (Nominations, Voting, Declaration & 2-Year Induction)
- Audit Committees (Chairperson Formed, Member Approved) & Audit Report Uploads / Findings
- Constitution Amendment Tracking (2/3 Vote -> Registrar Submission -> Registrar Approval & Auto-Enactment)
- Dissolution Registrar Submission & Plan Cancellation actions
"""

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect
from django.views import View
from django.views.generic import DetailView, ListView, TemplateView

from accounts.permissions import (
    PermissionCode,
    RolePermissionRequiredMixin,
    can_amend_constitution,
    can_audit_books,
    can_enact_governance_votes,
    can_form_audit_committee,
    has_role_permission,
)
from core.constants import ConstitutionKey
from core.services import get_int_setting
from governance.leadership_forms import (
    AGMElectionForm,
    AmendmentProposalForm,
    AmendmentRegistrarDecisionForm,
    AmendmentVoteForm,
    AuditCommitteeForm,
    AuditCommitteeMeetingApprovalForm,
    AuditCommitteeMemberVoteForm,
    AuditFindingForm,
    AuditFindingUpdateForm,
    AuditReportUploadForm,
    DissolutionCancelForm,
    ElectionCandidateForm,
    OfficeBearerTermForm,
    OfficerHandoverCreateForm,
    RegistrarSubmissionForm,
)
from governance.leadership_models import (
    AGMElection,
    AuditCommittee,
    AuditCommitteeRole,
    AuditFinding,
    AuditReport,
    ConstitutionAmendmentProposal,
    ElectionCandidate,
    HandoverChecklistItem,
    OfficeBearerTerm,
    OfficerHandover,
    OfficeTitle,
    TermStatus,
)
from governance.leadership_services import (
    accept_handover_incoming,
    add_audit_finding,
    can_submit_audit_report,
    cast_audit_committee_vote,
    cast_election_ballot,
    create_agm_election,
    create_amendment_proposal,
    create_office_bearer_term,
    create_officer_handover,
    declare_election_results,
    dissolve_audit_committee,
    end_office_bearer_term,
    form_audit_committee,
    get_current_office_bearers,
    get_officer_tenure_alerts,
    induct_election_winners,
    nominate_election_candidate,
    open_election_voting,
    present_audit_report_at_agm,
    record_amendment_registrar_decision,
    record_amendment_vote,
    record_audit_committee_meeting_approval,
    sign_handover_outgoing,
    submit_amendment_to_registrar,
    submit_audit_report,
    update_audit_finding,
    verify_handover_item,
    witness_and_complete_handover,
)
from governance.models import DissolutionPlan
from governance.services import cancel_dissolution_plan, submit_dissolution_to_registrar


# =============================================================================
# 1. Office Bearers (2-Year Tenure) & Handover Records
# =============================================================================


class OfficersAndHandoversView(LoginRequiredMixin, TemplateView):
    """Office Bearers register (2-year tenure), tenure alerts, term history & handover dossiers."""

    template_name = "governance/officers_dashboard.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        current_map = get_current_office_bearers()
        context["page_title"] = "Office Bearers & Handovers"
        context["active_nav"] = "governance"
        context["officer_term_years"] = get_int_setting(ConstitutionKey.OFFICER_TERM_YEARS)
        context["office_cards"] = [
            {"office_code": code, "office_label": label, "term": current_map.get(code)}
            for code, label in OfficeTitle.choices
        ]
        context["tenure_alerts"] = get_officer_tenure_alerts()
        context["all_terms"] = OfficeBearerTerm.objects.select_related("member", "election")[:30]
        context["handovers"] = OfficerHandover.objects.select_related(
            "outgoing_member", "incoming_member", "election"
        )[:20]
        context["can_enact_governance"] = can_enact_governance_votes(self.request.user)
        context["term_form"] = OfficeBearerTermForm()
        context["handover_form"] = OfficerHandoverCreateForm()
        return context


class CreateOfficeBearerTermView(RolePermissionRequiredMixin, View):
    required_permission = PermissionCode.MANAGE_GOVERNANCE

    def post(self, request):
        form = OfficeBearerTermForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Please check the office bearer term fields.")
            return redirect("governance:officers_dashboard")
        cd = form.cleaned_data
        try:
            term = create_office_bearer_term(
                office=cd["office"],
                member=cd["member"],
                start_date=cd["start_date"],
                notes=cd.get("notes", ""),
                recorded_by=request.user,
            )
            messages.success(
                request,
                f"Recorded {term.get_office_display()} term ({term.term_code}) for {term.member.full_name} "
                f"({term.term_years}-year tenure through {term.expected_end_date.strftime('%d %b %Y')}).",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect("governance:officers_dashboard")


class EndOfficeBearerTermView(RolePermissionRequiredMixin, View):
    required_permission = PermissionCode.MANAGE_GOVERNANCE

    def post(self, request, pk):
        term = get_object_or_404(OfficeBearerTerm, pk=pk)
        end_status = request.POST.get("end_status", TermStatus.COMPLETED)
        reason = request.POST.get("end_reason", "")
        try:
            end_office_bearer_term(term=term, ended_by=request.user, end_status=end_status, end_reason=reason)
            messages.success(request, f"Ended office bearer term {term.term_code} ({term.get_status_display()}).")
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect("governance:officers_dashboard")


class CreateOfficerHandoverView(RolePermissionRequiredMixin, View):
    required_permission = PermissionCode.MANAGE_GOVERNANCE

    def post(self, request):
        form = OfficerHandoverCreateForm(request.POST, request.FILES)
        if not form.is_valid():
            messages.error(request, "Please check the officer handover form fields.")
            return redirect("governance:officers_dashboard")
        cd = form.cleaned_data
        try:
            h = create_officer_handover(
                incoming_term=cd["incoming_term"],
                outgoing_term=cd.get("outgoing_term"),
                handover_date=cd["handover_date"],
                financial_balances_snapshot=cd.get("financial_balances_snapshot", ""),
                documents_handed_over=cd.get("documents_handed_over", ""),
                summary_notes=cd.get("summary_notes", ""),
                handover_document=cd.get("handover_document"),
                created_by=request.user,
            )
            messages.success(request, f"Created handover dossier {h.handover_code} with office checklist.")
            return redirect(h.get_absolute_url())
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
            return redirect("governance:officers_dashboard")


class HandoverDetailView(LoginRequiredMixin, DetailView):
    model = OfficerHandover
    template_name = "governance/handover_detail.html"
    context_object_name = "handover"

    def get_queryset(self):
        return OfficerHandover.objects.select_related(
            "outgoing_member", "incoming_member", "outgoing_term", "incoming_term",
            "election", "outgoing_signed_by", "incoming_signed_by", "witnessed_by",
        ).prefetch_related("checklist_items__verified_by")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        h = self.object
        u = self.request.user
        context["page_title"] = f"Officer Handover — {h.handover_code}"
        context["active_nav"] = "governance"
        context["can_enact_governance"] = can_enact_governance_votes(u)
        context["can_sign_outgoing"] = (
            (h.outgoing_member and h.outgoing_member.user_id == u.id) or can_enact_governance_votes(u)
        )
        context["can_accept_incoming"] = (
            (h.incoming_member and h.incoming_member.user_id == u.id) or can_enact_governance_votes(u)
        )
        return context


class HandoverVerifyItemView(LoginRequiredMixin, View):
    def post(self, request, pk, item_pk):
        item = get_object_or_404(HandoverChecklistItem, pk=item_pk, handover_id=pk)
        try:
            verify_handover_item(
                item=item,
                verified_by=request.user,
                condition_notes=request.POST.get("condition_notes", ""),
            )
            messages.success(request, f"Verified handover item: {item.item_name}.")
        except (ValidationError, PermissionDenied) as exc:
            if isinstance(exc, PermissionDenied):
                raise
            messages.error(request, "; ".join(exc.messages))
        return redirect("governance:handover_detail", pk=pk)


class HandoverActionView(LoginRequiredMixin, View):
    """Handles outgoing sign-off, incoming acceptance, and witness completion."""

    def post(self, request, pk, action):
        handover = get_object_or_404(OfficerHandover, pk=pk)
        try:
            if action == "outgoing-sign":
                sign_handover_outgoing(handover=handover, signed_by=request.user)
                messages.success(request, "Outgoing officer signed handover dossier.")
            elif action == "incoming-accept":
                accept_handover_incoming(handover=handover, accepted_by=request.user)
                messages.success(request, "Incoming officer formally accepted handover custody.")
            elif action == "witness-complete":
                witness_and_complete_handover(handover=handover, witnessed_by=request.user)
                messages.success(request, f"Handover {handover.handover_code} witnessed and completed.")
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(handover.get_absolute_url())


# =============================================================================
# 2. AGM Elections Views
# =============================================================================


class ElectionListView(LoginRequiredMixin, ListView):
    model = AGMElection
    template_name = "governance/election_list.html"
    context_object_name = "elections"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "AGM Officer Elections"
        context["active_nav"] = "governance"
        context["can_enact_governance"] = can_enact_governance_votes(self.request.user)
        context["election_form"] = AGMElectionForm()
        return context


class ElectionCreateView(RolePermissionRequiredMixin, View):
    required_permission = PermissionCode.MANAGE_GOVERNANCE

    def post(self, request):
        form = AGMElectionForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Please check the AGM election details.")
            return redirect("governance:election_list")
        cd = form.cleaned_data
        try:
            election = create_agm_election(
                title=cd["title"],
                financial_year=cd["financial_year"],
                agm_date=cd["agm_date"],
                agm_meeting_reference=cd["agm_meeting_reference"],
                notice_sent_date=cd.get("notice_sent_date"),
                notes=cd.get("notes", ""),
                created_by=request.user,
            )
            messages.success(request, f"Opened AGM Election {election.election_code} ({election.term_years}-year terms).")
            return redirect(election.get_absolute_url())
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
            return redirect("governance:election_list")


class ElectionDetailView(LoginRequiredMixin, DetailView):
    model = AGMElection
    template_name = "governance/election_detail.html"
    context_object_name = "election"

    def get_queryset(self):
        return AGMElection.objects.select_related("presiding_officer", "declared_by", "inducted_by").prefetch_related(
            "candidates__member", "candidates__nominated_by", "candidates__seconded_by", "inducted_terms__member", "handovers"
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        el = self.object
        member = getattr(self.request.user, "member_profile", None)
        voted_offices = set()
        if member is not None:
            voted_offices = set(el.ballots.filter(voter_member=member).values_list("office", flat=True))

        office_sections = []
        for code, label in OfficeTitle.choices:
            cands = [c for c in el.candidates.all() if c.office == code]
            office_sections.append(
                {
                    "office_code": code,
                    "office_label": label,
                    "candidates": cands,
                    "user_has_voted": code in voted_offices,
                }
            )
        context["page_title"] = f"AGM Election — {el.election_code}"
        context["active_nav"] = "governance"
        context["office_sections"] = office_sections
        context["can_enact_governance"] = can_enact_governance_votes(self.request.user)
        context["current_member"] = member
        context["candidate_form"] = ElectionCandidateForm()
        return context


class ElectionNominateView(RolePermissionRequiredMixin, View):
    required_permission = PermissionCode.MANAGE_GOVERNANCE

    def post(self, request, pk):
        election = get_object_or_404(AGMElection, pk=pk)
        form = ElectionCandidateForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Please select an office and active member candidate.")
            return redirect(election.get_absolute_url())
        cd = form.cleaned_data
        try:
            cand = nominate_election_candidate(
                election=election,
                office=cd["office"],
                member=cd["member"],
                nominated_by=cd.get("nominated_by"),
                seconded_by=cd.get("seconded_by"),
                manifesto=cd.get("manifesto", ""),
                recorded_by=request.user,
            )
            messages.success(request, f"Nominated {cand.member.full_name} for {cand.get_office_display()}.")
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(election.get_absolute_url())


class ElectionVoteView(LoginRequiredMixin, View):
    def post(self, request, pk, candidate_pk):
        election = get_object_or_404(AGMElection, pk=pk)
        candidate = get_object_or_404(ElectionCandidate, pk=candidate_pk, election=election)
        voter = getattr(request.user, "member_profile", None)
        if voter is None:
            raise PermissionDenied("Only linked active members may cast AGM election ballots.")
        try:
            cast_election_ballot(
                election=election,
                candidate=candidate,
                voter_member=voter,
                cast_by=request.user,
            )
            messages.success(request, f"Your vote for {candidate.member.full_name} ({candidate.get_office_display()}) was recorded.")
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(election.get_absolute_url())


class ElectionStageActionView(RolePermissionRequiredMixin, View):
    required_permission = PermissionCode.MANAGE_GOVERNANCE

    def post(self, request, pk, action):
        election = get_object_or_404(AGMElection, pk=pk)
        try:
            if action == "open-voting":
                open_election_voting(election=election, opened_by=request.user)
                messages.success(request, f"Voting is now OPEN for {election.election_code}.")
            elif action == "declare":
                declare_election_results(election=election, declared_by=request.user)
                messages.success(request, f"Election results declared for {election.election_code}.")
            elif action == "induct":
                res = induct_election_winners(election=election, inducted_by=request.user)
                messages.success(
                    request,
                    f"Inducted {len(res['terms'])} office bearer(s) into {election.term_years}-year terms "
                    f"and generated {len(res['handovers'])} handover dossier(s).",
                )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(election.get_absolute_url())


# =============================================================================
# 3. Audit Committee (Chairperson Formed, Member Approved) & Audit Reports/Findings
# =============================================================================


class AuditDashboardView(LoginRequiredMixin, TemplateView):
    template_name = "governance/audit_dashboard.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Audit Committee & Audit Reports"
        context["active_nav"] = "governance"
        context["committees"] = AuditCommittee.objects.select_related("formed_by").prefetch_related("members__member")
        context["reports"] = AuditReport.objects.select_related("committee", "submitted_by").prefetch_related("findings")
        context["can_form_audit_committee"] = can_form_audit_committee(self.request.user)
        context["can_upload_report"] = can_submit_audit_report(self.request.user)
        context["committee_form"] = AuditCommitteeForm()
        context["report_form"] = AuditReportUploadForm()
        return context


class AuditCommitteeCreateView(LoginRequiredMixin, View):
    """STRICTLY Chairperson ONLY."""

    def post(self, request):
        if not can_form_audit_committee(request.user):
            raise PermissionDenied("Only the Chairperson may form an Audit Committee.")
        form = AuditCommitteeForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Please check the Audit Committee details.")
            return redirect("governance:audit_dashboard")
        cd = form.cleaned_data
        appointments = [(cd["committee_chair"], AuditCommitteeRole.CHAIR)]
        for m in cd.get("committee_members") or []:
            if m.pk != cd["committee_chair"].pk:
                appointments.append((m, AuditCommitteeRole.MEMBER))
        try:
            comm = form_audit_committee(
                name=cd["name"],
                financial_year=cd["financial_year"],
                mandate=cd["mandate"],
                member_appointments=appointments,
                formed_by=request.user,
                formed_date=cd["formed_date"],
            )
            messages.success(
                request,
                f"Formed Audit Committee {comm.committee_code}. Awaiting majority member approval.",
            )
            return redirect(comm.get_absolute_url())
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
            return redirect("governance:audit_dashboard")


class AuditCommitteeDetailView(LoginRequiredMixin, DetailView):
    model = AuditCommittee
    template_name = "governance/audit_committee_detail.html"
    context_object_name = "committee"

    def get_queryset(self):
        return AuditCommittee.objects.select_related("formed_by", "approved_recorded_by", "dissolved_by").prefetch_related(
            "members__member", "approval_votes__voter_member", "audit_reports"
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        member = getattr(self.request.user, "member_profile", None)
        already_voted = (
            member is not None and self.object.approval_votes.filter(voter_member=member).exists()
        )
        context["page_title"] = f"Audit Committee — {self.object.committee_code}"
        context["active_nav"] = "governance"
        context["current_member"] = member
        context["already_voted"] = already_voted
        context["can_enact_governance"] = can_enact_governance_votes(self.request.user)
        context["can_form_audit_committee"] = can_form_audit_committee(self.request.user)
        context["member_vote_form"] = AuditCommitteeMemberVoteForm()
        context["meeting_approval_form"] = AuditCommitteeMeetingApprovalForm()
        return context


class AuditCommitteeMemberVoteView(LoginRequiredMixin, View):
    def post(self, request, pk):
        comm = get_object_or_404(AuditCommittee, pk=pk)
        member = getattr(request.user, "member_profile", None)
        if member is None:
            raise PermissionDenied("Only linked active members may vote on Audit Committee approval.")
        form = AuditCommitteeMemberVoteForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Please select Approve or Reject.")
            return redirect(comm.get_absolute_url())
        cd = form.cleaned_data
        try:
            cast_audit_committee_vote(
                committee=comm,
                voter_member=member,
                decision=cd["decision"],
                comment=cd.get("comment", ""),
                voted_by=request.user,
            )
            messages.success(request, f"Your vote on {comm.committee_code} has been recorded.")
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(comm.get_absolute_url())


class AuditCommitteeMeetingApproveView(RolePermissionRequiredMixin, View):
    required_permission = PermissionCode.MANAGE_GOVERNANCE

    def post(self, request, pk):
        comm = get_object_or_404(AuditCommittee, pk=pk)
        form = AuditCommitteeMeetingApprovalForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Please provide valid General Meeting vote counts.")
            return redirect(comm.get_absolute_url())
        cd = form.cleaned_data
        try:
            record_audit_committee_meeting_approval(
                committee=comm,
                meeting_reference=cd["meeting_reference"],
                approved_date=cd["approved_date"],
                total_eligible_members=cd["total_eligible_members"],
                votes_in_favor=cd["votes_in_favor"],
                votes_against=cd.get("votes_against") or 0,
                recorded_by=request.user,
            )
            messages.success(request, f"Audit Committee {comm.committee_code} status: {comm.get_status_display()}.")
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(comm.get_absolute_url())


class AuditCommitteeDissolveView(LoginRequiredMixin, View):
    def post(self, request, pk):
        if not can_form_audit_committee(request.user):
            raise PermissionDenied("Only the Chairperson may dissolve an Audit Committee.")
        comm = get_object_or_404(AuditCommittee, pk=pk)
        try:
            dissolve_audit_committee(committee=comm, dissolved_by=request.user)
            messages.success(request, f"Audit Committee {comm.committee_code} dissolved.")
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(comm.get_absolute_url())


class AuditReportUploadView(LoginRequiredMixin, View):
    def post(self, request):
        if not can_submit_audit_report(request.user):
            raise PermissionDenied(
                "Only the Group Auditor or an appointed member of an approved Audit Committee may upload Audit Reports."
            )
        form = AuditReportUploadForm(request.POST, request.FILES)
        if not form.is_valid():
            messages.error(request, "Please complete all Audit Report fields and attach the report document.")
            return redirect("governance:audit_dashboard")
        cd = form.cleaned_data
        try:
            report = submit_audit_report(
                committee=cd.get("committee"),
                financial_year=cd["financial_year"],
                period_start=cd["period_start"],
                period_end=cd["period_end"],
                title=cd["title"],
                opinion=cd["opinion"],
                executive_summary=cd["executive_summary"],
                report_file=cd["report_file"],
                submitted_by=request.user,
            )
            messages.success(request, f"Uploaded Audit Report {report.report_code}.")
            return redirect(report.get_absolute_url())
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
            return redirect("governance:audit_dashboard")


class AuditReportDetailView(LoginRequiredMixin, DetailView):
    model = AuditReport
    template_name = "governance/audit_report_detail.html"
    context_object_name = "report"

    def get_queryset(self):
        return AuditReport.objects.select_related("committee", "submitted_by").prefetch_related(
            "findings__responsible_officer", "findings__verified_by"
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = f"Audit Report — {self.object.report_code}"
        context["active_nav"] = "governance"
        context["can_audit"] = can_submit_audit_report(self.request.user, committee=self.object.committee)
        context["can_enact_governance"] = can_enact_governance_votes(self.request.user)
        context["finding_form"] = AuditFindingForm()
        context["finding_update_form"] = AuditFindingUpdateForm()
        return context


class AuditReportPresentAGMView(LoginRequiredMixin, View):
    def post(self, request, pk):
        if not (can_enact_governance_votes(request.user) or can_audit_books(request.user)):
            raise PermissionDenied("Only the Chairperson, Secretary, or Auditor may record AGM presentation.")
        report = get_object_or_404(AuditReport, pk=pk)
        ref = request.POST.get("agm_meeting_reference", "").strip()
        raw_date = request.POST.get("agm_presented_date", "")
        from datetime import date as dt_date
        try:
            p_date = dt_date.fromisoformat(raw_date) if raw_date else None
            if not ref or p_date is None:
                raise ValidationError("Provide AGM meeting reference and date.")
            present_audit_report_at_agm(
                report=report,
                agm_meeting_reference=ref,
                agm_presented_date=p_date,
                recorded_by=request.user,
            )
            messages.success(request, f"Recorded AGM presentation for {report.report_code}.")
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(report.get_absolute_url())


class AuditFindingAddView(LoginRequiredMixin, View):
    def post(self, request, pk):
        report = get_object_or_404(AuditReport, pk=pk)
        if not can_submit_audit_report(request.user, committee=report.committee):
            raise PermissionDenied(
                "Only the Group Auditor or an approved Audit Committee member may log audit findings."
            )
        form = AuditFindingForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Please complete all audit finding fields.")
            return redirect(report.get_absolute_url())
        cd = form.cleaned_data
        try:
            finding = add_audit_finding(
                report=report,
                area=cd["area"],
                title=cd["title"],
                severity=cd["severity"],
                description=cd["description"],
                recommendation=cd["recommendation"],
                responsible_officer=cd.get("responsible_officer"),
                due_date=cd.get("due_date"),
                created_by=request.user,
            )
            messages.success(request, f"Logged Audit Finding {finding.finding_code}.")
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(report.get_absolute_url())


class AuditFindingUpdateView(LoginRequiredMixin, View):
    def post(self, request, pk, finding_pk):
        from accounts.models import UserRole

        finding = get_object_or_404(
            AuditFinding.objects.select_related("report", "report__committee"),
            pk=finding_pk,
            report_id=pk,
        )
        is_auditor = can_submit_audit_report(request.user, committee=finding.report.committee)
        is_management = (
            finding.responsible_officer_id == request.user.id
            or can_enact_governance_votes(request.user)
            or getattr(request.user, "role", None) == UserRole.TREASURER
        )
        if not (is_auditor or is_management):
            raise PermissionDenied("You do not have permission to update this audit finding.")
        form = AuditFindingUpdateForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Invalid finding update.")
            return redirect("governance:audit_report_detail", pk=pk)
        cd = form.cleaned_data
        try:
            update_audit_finding(
                finding=finding,
                status=cd["status"],
                management_response=cd.get("management_response", ""),
                updated_by=request.user,
            )
            messages.success(request, f"Updated finding {finding.finding_code} -> {finding.get_status_display()}.")
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect("governance:audit_report_detail", pk=pk)


# =============================================================================
# 4. Constitution Amendment Tracking Views (2/3 Vote -> Registrar Submission & Approval)
# =============================================================================


class AmendmentListView(LoginRequiredMixin, ListView):
    model = ConstitutionAmendmentProposal
    template_name = "governance/amendment_list.html"
    context_object_name = "proposals"

    def get_queryset(self):
        return ConstitutionAmendmentProposal.objects.select_related(
            "target_setting", "proposed_by", "applied_history_entry"
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Constitution Amendment Tracking"
        context["active_nav"] = "governance"
        context["can_propose"] = can_amend_constitution(self.request.user) or can_enact_governance_votes(self.request.user)
        context["proposal_form"] = AmendmentProposalForm()
        return context


class AmendmentCreateView(LoginRequiredMixin, View):
    def post(self, request):
        if not (can_amend_constitution(request.user) or can_enact_governance_votes(request.user)):
            raise PermissionDenied("Only Chairperson, Secretary, or System Admin may draft amendment proposals.")
        form = AmendmentProposalForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Please check the constitutional amendment proposal fields.")
            return redirect("governance:amendment_list")
        cd = form.cleaned_data
        try:
            prop = create_amendment_proposal(
                title=cd["title"],
                clause_reference=cd["clause_reference"],
                target_setting=cd.get("target_setting"),
                current_text_or_value=cd.get("current_text_or_value", ""),
                proposed_text_or_value=cd["proposed_text_or_value"],
                rationale=cd["rationale"],
                proposed_by=request.user,
            )
            messages.success(request, f"Created amendment proposal {prop.proposal_code}. Next step: General Meeting 2/3 vote.")
            return redirect(prop.get_absolute_url())
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
            return redirect("governance:amendment_list")


class AmendmentDetailView(LoginRequiredMixin, DetailView):
    model = ConstitutionAmendmentProposal
    template_name = "governance/amendment_detail.html"
    context_object_name = "proposal"

    def get_queryset(self):
        return ConstitutionAmendmentProposal.objects.select_related(
            "target_setting", "proposed_by", "vote_recorded_by",
            "submitted_to_registrar_by", "enacted_by", "applied_history_entry",
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = f"Amendment — {self.object.proposal_code}"
        context["active_nav"] = "governance"
        context["can_enact_governance"] = can_enact_governance_votes(self.request.user)
        context["vote_form"] = AmendmentVoteForm()
        context["registrar_submission_form"] = RegistrarSubmissionForm()
        context["registrar_decision_form"] = AmendmentRegistrarDecisionForm()
        return context


class AmendmentVoteView(RolePermissionRequiredMixin, View):
    required_permission = PermissionCode.MANAGE_GOVERNANCE

    def post(self, request, pk):
        prop = get_object_or_404(ConstitutionAmendmentProposal, pk=pk)
        form = AmendmentVoteForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Please enter valid General Meeting 2/3 vote counts.")
            return redirect(prop.get_absolute_url())
        cd = form.cleaned_data
        try:
            record_amendment_vote(
                proposal=prop,
                meeting_reference=cd["meeting_reference"],
                vote_date=cd["vote_date"],
                total_eligible_members=cd["total_eligible_members"],
                votes_in_favor=cd["votes_in_favor"],
                votes_against=cd.get("votes_against") or 0,
                votes_abstained=cd.get("votes_abstained") or 0,
                recorded_by=request.user,
            )
            messages.success(request, f"Amendment vote recorded: {prop.get_status_display()}.")
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(prop.get_absolute_url())


class AmendmentSubmitRegistrarView(RolePermissionRequiredMixin, View):
    required_permission = PermissionCode.MANAGE_GOVERNANCE

    def post(self, request, pk):
        prop = get_object_or_404(ConstitutionAmendmentProposal, pk=pk)
        form = RegistrarSubmissionForm(request.POST, request.FILES)
        if not form.is_valid():
            messages.error(request, "Provide Registrar filing reference and submission date.")
            return redirect(prop.get_absolute_url())
        cd = form.cleaned_data
        try:
            submit_amendment_to_registrar(
                proposal=prop,
                registrar_submission_reference=cd["registrar_submission_reference"],
                registrar_submitted_date=cd["registrar_submitted_date"],
                registrar_submission_document=cd.get("registrar_submission_document"),
                submitted_by=request.user,
            )
            messages.success(request, f"Amendment {prop.proposal_code} submitted to Registrar of Societies.")
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(prop.get_absolute_url())


class AmendmentRegistrarDecisionView(RolePermissionRequiredMixin, View):
    required_permission = PermissionCode.MANAGE_GOVERNANCE

    def post(self, request, pk):
        prop = get_object_or_404(ConstitutionAmendmentProposal, pk=pk)
        form = AmendmentRegistrarDecisionForm(request.POST, request.FILES)
        if not form.is_valid():
            messages.error(request, "Please check Registrar decision details.")
            return redirect(prop.get_absolute_url())
        cd = form.cleaned_data
        try:
            record_amendment_registrar_decision(
                proposal=prop,
                approved=(cd["decision"] == "APPROVE"),
                registrar_approval_reference=cd.get("registrar_approval_reference", ""),
                registrar_approval_date=cd["registrar_approval_date"],
                registrar_approval_document=cd.get("registrar_approval_document"),
                registrar_remarks=cd.get("registrar_remarks", ""),
                recorded_by=request.user,
            )
            if prop.registrar_approved:
                extra = (
                    f" Live setting '{prop.target_setting.label}' updated to {prop.target_setting.formatted_value} (v{prop.target_setting.version})."
                    if prop.target_setting
                    else ""
                )
                messages.success(request, f"Registrar approval recorded ({prop.registrar_approval_reference}).{extra}")
            else:
                messages.warning(request, f"Amendment {prop.proposal_code} marked as declined by Registrar.")
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(prop.get_absolute_url())


# =============================================================================
# 5. Dissolution Workflow Enhancements (Registrar Submission & Plan Cancellation)
# =============================================================================


class DissolutionSubmitRegistrarView(RolePermissionRequiredMixin, View):
    required_permission = PermissionCode.MANAGE_GOVERNANCE

    def post(self, request, pk):
        plan = get_object_or_404(DissolutionPlan, pk=pk)
        form = RegistrarSubmissionForm(request.POST, request.FILES)
        if not form.is_valid():
            messages.error(request, "Provide Registrar filing reference and submission date.")
            return redirect(plan.get_absolute_url())
        cd = form.cleaned_data
        try:
            submit_dissolution_to_registrar(
                plan=plan,
                submitted_by=request.user,
                registrar_submission_reference=cd["registrar_submission_reference"],
                registrar_submitted_date=cd["registrar_submitted_date"],
                registrar_submission_document=cd.get("registrar_submission_document"),
            )
            messages.success(
                request,
                f"Dissolution Plan {plan.plan_code} submitted to Registrar of Societies ({plan.registrar_submission_reference}).",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(plan.get_absolute_url())


class DissolutionCancelView(RolePermissionRequiredMixin, View):
    required_permission = PermissionCode.MANAGE_GOVERNANCE

    def post(self, request, pk):
        plan = get_object_or_404(DissolutionPlan, pk=pk)
        form = DissolutionCancelForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Provide a cancellation reason.")
            return redirect(plan.get_absolute_url())
        try:
            cancel_dissolution_plan(
                plan=plan,
                cancelled_by=request.user,
                reason=form.cleaned_data["reason"],
            )
            messages.warning(request, f"Dissolution Plan {plan.plan_code} has been cancelled.")
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(plan.get_absolute_url())

