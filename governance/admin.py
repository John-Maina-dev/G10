"""Django Admin registrations for G-10 Governance."""

from django.contrib import admin

from governance.models import (
    AGMElection,
    AuditCommittee,
    AuditCommitteeApprovalVote,
    AuditCommitteeMember,
    AuditFinding,
    AuditReport,
    ConstitutionAmendmentProposal,
    DissolutionMemberPayout,
    DissolutionPlan,
    DissolutionProjectPool,
    ElectionBallot,
    ElectionCandidate,
    HandoverChecklistItem,
    MemberCertificate,
    MembershipExit,
    OfficeBearerTerm,
    OfficerHandover,
    RegularMeetingRollCall,
)


@admin.register(RegularMeetingRollCall)
class RegularMeetingRollCallAdmin(admin.ModelAdmin):
    list_display = ("member", "meeting_date", "meeting_reference", "status", "recorded_by")
    list_filter = ("status", "meeting_date")
    search_fields = ("member__full_name", "member__member_number", "meeting_reference")


@admin.register(MembershipExit)
class MembershipExitAdmin(admin.ModelAdmin):
    list_display = (
        "exit_code",
        "member",
        "exit_type",
        "status",
        "effective_date",
        "gross_shares",
        "exit_deduction_amount",
        "total_obligations",
        "net_refund_payable",
    )
    list_filter = ("exit_type", "status")
    search_fields = ("exit_code", "member__full_name", "member__member_number", "payee_name")
    readonly_fields = ("exit_code", "created_at", "updated_at")


class DissolutionProjectPoolInline(admin.TabularInline):
    model = DissolutionProjectPool
    extra = 0


class DissolutionMemberPayoutInline(admin.TabularInline):
    model = DissolutionMemberPayout
    extra = 0
    readonly_fields = (
        "member",
        "recipient_label",
        "member_shares_basis",
        "proportional_share_refund",
        "member_investments_basis",
        "proportional_investment_refund",
        "obligations_deducted",
        "net_dissolution_payout",
        "is_paid",
    )


@admin.register(DissolutionPlan)
class DissolutionPlanAdmin(admin.ModelAdmin):
    list_display = (
        "plan_code",
        "title",
        "as_of_date",
        "distributable_share_pool",
        "distributable_investments_pool",
        "total_net_payout",
        "registrar_approved",
        "status",
    )
    list_filter = ("status", "registrar_approved", "is_agm")
    search_fields = ("plan_code", "title", "agm_meeting_reference", "registrar_reference")
    inlines = [DissolutionProjectPoolInline, DissolutionMemberPayoutInline]


@admin.register(MemberCertificate)
class MemberCertificateAdmin(admin.ModelAdmin):
    list_display = (
        "certificate_number",
        "member",
        "issue_date",
        "shares_snapshot",
        "chairperson_name",
        "secretary_name",
        "status",
    )
    list_filter = ("status", "issue_date")
    search_fields = ("certificate_number", "member__full_name", "member__member_number")
    readonly_fields = ("certificate_number", "chairperson_signed_at", "secretary_signed_at", "created_at")


# --- Corporate Governance: Office Bearers, Elections, Handovers, Audits & Amendments ---


class ElectionCandidateInline(admin.TabularInline):
    model = ElectionCandidate
    extra = 0


@admin.register(AGMElection)
class AGMElectionAdmin(admin.ModelAdmin):
    list_display = ("election_code", "title", "financial_year", "agm_date", "term_years", "status")
    list_filter = ("status", "financial_year")
    search_fields = ("election_code", "title", "agm_meeting_reference")
    inlines = [ElectionCandidateInline]


@admin.register(ElectionBallot)
class ElectionBallotAdmin(admin.ModelAdmin):
    list_display = ("election", "office", "voter_member", "candidate", "cast_at")
    list_filter = ("office", "election")


@admin.register(OfficeBearerTerm)
class OfficeBearerTermAdmin(admin.ModelAdmin):
    list_display = ("term_code", "office", "member", "term_number", "term_years", "start_date", "expected_end_date", "status")
    list_filter = ("office", "status", "is_reelected")
    search_fields = ("term_code", "member__full_name", "member__member_number")


class HandoverChecklistInline(admin.TabularInline):
    model = HandoverChecklistItem
    extra = 0


@admin.register(OfficerHandover)
class OfficerHandoverAdmin(admin.ModelAdmin):
    list_display = ("handover_code", "office", "outgoing_member", "incoming_member", "handover_date", "status")
    list_filter = ("office", "status")
    search_fields = ("handover_code", "outgoing_member__full_name", "incoming_member__full_name")
    inlines = [HandoverChecklistInline]


class AuditCommitteeMemberInline(admin.TabularInline):
    model = AuditCommitteeMember
    extra = 0


class AuditCommitteeVoteInline(admin.TabularInline):
    model = AuditCommitteeApprovalVote
    extra = 0


@admin.register(AuditCommittee)
class AuditCommitteeAdmin(admin.ModelAdmin):
    list_display = ("committee_code", "name", "financial_year", "formed_by", "formed_date", "status")
    list_filter = ("status", "financial_year")
    search_fields = ("committee_code", "name")
    inlines = [AuditCommitteeMemberInline, AuditCommitteeVoteInline]


class AuditFindingInline(admin.TabularInline):
    model = AuditFinding
    extra = 0


@admin.register(AuditReport)
class AuditReportAdmin(admin.ModelAdmin):
    list_display = ("report_code", "title", "financial_year", "opinion", "submitted_by", "submitted_date", "status")
    list_filter = ("status", "opinion", "financial_year")
    search_fields = ("report_code", "title")
    inlines = [AuditFindingInline]


@admin.register(ConstitutionAmendmentProposal)
class ConstitutionAmendmentProposalAdmin(admin.ModelAdmin):
    list_display = (
        "proposal_code",
        "title",
        "clause_reference",
        "target_setting",
        "votes_in_favor",
        "total_eligible_members",
        "registrar_approved",
        "status",
    )
    list_filter = ("status", "registrar_approved")
    search_fields = ("proposal_code", "title", "clause_reference", "registrar_approval_reference")
