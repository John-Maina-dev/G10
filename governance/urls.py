"""URL routing for G-10 Governance (Exits, Officers, AGM Elections, Handovers, Audits, Amendments, Dissolution & Certificates)."""

from django.urls import path

from governance import leadership_views, views

app_name = "governance"

urlpatterns = [
    path("", views.GovernanceHubView.as_view(), name="dashboard"),
    path("refund-calculator/", views.RefundCalculatorView.as_view(), name="refund_calculator"),
    path("roll-call/record/", views.RecordRollCallView.as_view(), name="roll_call_record"),
    path("exits/scan-triggers/", views.ScanAutoTriggersView.as_view(), name="scan_auto_triggers"),
    path("exits/resignation/", views.ResignationCreateView.as_view(), name="resignation_create"),
    path("exits/expulsion/", views.ExpulsionExitCreateView.as_view(), name="expulsion_create"),
    path("exits/death/", views.DeathExitCreateView.as_view(), name="death_create"),
    path("exits/<int:pk>/", views.ExitDetailView.as_view(), name="exit_detail"),
    path(
        "exits/<int:pk>/acknowledge/",
        views.AcknowledgeResignationView.as_view(),
        name="exit_acknowledge",
    ),
    path("exits/<int:pk>/finalize/", views.FinalizeExitView.as_view(), name="exit_finalize"),
    path("exits/<int:pk>/dismiss/", views.DismissExitView.as_view(), name="exit_dismiss"),
    path(
        "exits/<int:pk>/vest-investments/",
        views.VestDeathExitInvestmentsView.as_view(),
        name="exit_vest_investments",
    ),
    path("exits/<int:pk>/settle/", views.SettleExitView.as_view(), name="exit_settle"),
    # Dissolution Workflow
    path(
        "dissolution/",
        views.DissolutionCalculatorView.as_view(),
        name="dissolution_calculator",
    ),
    path(
        "dissolution/<int:pk>/",
        views.DissolutionDetailView.as_view(),
        name="dissolution_detail",
    ),
    path(
        "dissolution/<int:pk>/agm-vote/",
        views.DissolutionAGMVoteView.as_view(),
        name="dissolution_agm_vote",
    ),
    path(
        "dissolution/<int:pk>/submit-registrar/",
        leadership_views.DissolutionSubmitRegistrarView.as_view(),
        name="dissolution_submit_registrar",
    ),
    path(
        "dissolution/<int:pk>/registrar/",
        views.DissolutionRegistrarApprovalView.as_view(),
        name="dissolution_registrar",
    ),
    path(
        "dissolution/<int:pk>/cancel/",
        leadership_views.DissolutionCancelView.as_view(),
        name="dissolution_cancel",
    ),
    path(
        "dissolution/<int:pk>/execute/",
        views.DissolutionExecuteView.as_view(),
        name="dissolution_execute",
    ),
    # Member Certificates
    path("certificates/", views.CertificateListView.as_view(), name="certificate_list"),
    path("certificates/add/", views.CertificateCreateView.as_view(), name="certificate_create"),
    path("certificates/<int:pk>/", views.CertificateDetailView.as_view(), name="certificate_detail"),
    path("certificates/<int:pk>/sign/", views.CertificateSignView.as_view(), name="certificate_sign"),
    path("certificates/<int:pk>/pdf/", views.CertificatePDFView.as_view(), name="certificate_pdf"),
    # Office Bearers (2-Year Tenure) & Handovers
    path(
        "officers/",
        leadership_views.OfficersAndHandoversView.as_view(),
        name="officers_dashboard",
    ),
    path(
        "officers/terms/add/",
        leadership_views.CreateOfficeBearerTermView.as_view(),
        name="term_create",
    ),
    path(
        "officers/terms/<int:pk>/end/",
        leadership_views.EndOfficeBearerTermView.as_view(),
        name="term_end",
    ),
    path(
        "handovers/add/",
        leadership_views.CreateOfficerHandoverView.as_view(),
        name="handover_create",
    ),
    path(
        "handovers/<int:pk>/",
        leadership_views.HandoverDetailView.as_view(),
        name="handover_detail",
    ),
    path(
        "handovers/<int:pk>/items/<int:item_pk>/verify/",
        leadership_views.HandoverVerifyItemView.as_view(),
        name="handover_verify_item",
    ),
    path(
        "handovers/<int:pk>/<str:action>/",
        leadership_views.HandoverActionView.as_view(),
        name="handover_action",
    ),
    # AGM Elections
    path("elections/", leadership_views.ElectionListView.as_view(), name="election_list"),
    path("elections/add/", leadership_views.ElectionCreateView.as_view(), name="election_create"),
    path("elections/<int:pk>/", leadership_views.ElectionDetailView.as_view(), name="election_detail"),
    path(
        "elections/<int:pk>/nominate/",
        leadership_views.ElectionNominateView.as_view(),
        name="election_nominate",
    ),
    path(
        "elections/<int:pk>/vote/<int:candidate_pk>/",
        leadership_views.ElectionVoteView.as_view(),
        name="election_vote",
    ),
    path(
        "elections/<int:pk>/action/<str:action>/",
        leadership_views.ElectionStageActionView.as_view(),
        name="election_action",
    ),
    # Audit Committees (Chairperson Formed, Member Approved) & Audit Reports/Findings
    path("audits/", leadership_views.AuditDashboardView.as_view(), name="audit_dashboard"),
    path(
        "audits/committees/add/",
        leadership_views.AuditCommitteeCreateView.as_view(),
        name="audit_committee_create",
    ),
    path(
        "audits/committees/<int:pk>/",
        leadership_views.AuditCommitteeDetailView.as_view(),
        name="audit_committee_detail",
    ),
    path(
        "audits/committees/<int:pk>/vote/",
        leadership_views.AuditCommitteeMemberVoteView.as_view(),
        name="audit_committee_vote",
    ),
    path(
        "audits/committees/<int:pk>/meeting-approve/",
        leadership_views.AuditCommitteeMeetingApproveView.as_view(),
        name="audit_committee_meeting_approve",
    ),
    path(
        "audits/committees/<int:pk>/dissolve/",
        leadership_views.AuditCommitteeDissolveView.as_view(),
        name="audit_committee_dissolve",
    ),
    path(
        "audits/reports/upload/",
        leadership_views.AuditReportUploadView.as_view(),
        name="audit_report_upload",
    ),
    path(
        "audits/reports/<int:pk>/",
        leadership_views.AuditReportDetailView.as_view(),
        name="audit_report_detail",
    ),
    path(
        "audits/reports/<int:pk>/present-agm/",
        leadership_views.AuditReportPresentAGMView.as_view(),
        name="audit_report_present_agm",
    ),
    path(
        "audits/reports/<int:pk>/findings/add/",
        leadership_views.AuditFindingAddView.as_view(),
        name="audit_finding_add",
    ),
    path(
        "audits/reports/<int:pk>/findings/<int:finding_pk>/update/",
        leadership_views.AuditFindingUpdateView.as_view(),
        name="audit_finding_update",
    ),
    # Constitution Amendment Tracking (2/3 Vote -> Registrar Submission -> Approval)
    path("amendments/", leadership_views.AmendmentListView.as_view(), name="amendment_list"),
    path("amendments/add/", leadership_views.AmendmentCreateView.as_view(), name="amendment_create"),
    path("amendments/<int:pk>/", leadership_views.AmendmentDetailView.as_view(), name="amendment_detail"),
    path("amendments/<int:pk>/vote/", leadership_views.AmendmentVoteView.as_view(), name="amendment_vote"),
    path(
        "amendments/<int:pk>/submit-registrar/",
        leadership_views.AmendmentSubmitRegistrarView.as_view(),
        name="amendment_submit_registrar",
    ),
    path(
        "amendments/<int:pk>/registrar-decision/",
        leadership_views.AmendmentRegistrarDecisionView.as_view(),
        name="amendment_registrar_decision",
    ),
]
