"""URL routing for the G-10 Welfare module."""

from django.urls import path

from welfare import views

app_name = "welfare"

urlpatterns = [
    path("", views.WelfareDashboardView.as_view(), name="dashboard"),
    path(
        "contributions/record/",
        views.RecordMonthlyWelfareView.as_view(),
        name="record_monthly",
    ),
    path("claims/add/", views.WelfareClaimCreateView.as_view(), name="claim_create"),
    path("claims/<int:pk>/", views.WelfareClaimDetailView.as_view(), name="claim_detail"),
    path(
        "claims/<int:pk>/assign-committee/",
        views.AssignCommitteeView.as_view(),
        name="claim_assign_committee",
    ),
    path(
        "claims/<int:pk>/decision/",
        views.WelfareClaimDecisionView.as_view(),
        name="claim_decision",
    ),
    path(
        "claims/<int:pk>/disburse/",
        views.DisburseWelfareClaimView.as_view(),
        name="claim_disburse",
    ),
    path(
        "claims/<int:pk>/refund/",
        views.RecordWelfareRefundView.as_view(),
        name="claim_refund",
    ),
    path("committees/", views.CommitteeListView.as_view(), name="committee_list"),
    path(
        "committees/add/",
        views.CommitteeCreateView.as_view(),
        name="committee_create",
    ),
    path(
        "committees/<int:pk>/",
        views.CommitteeDetailView.as_view(),
        name="committee_detail",
    ),
    path(
        "committees/<int:pk>/dissolve/",
        views.CommitteeDissolveView.as_view(),
        name="committee_dissolve",
    ),
    path("report/", views.WelfareFundReportView.as_view(), name="fund_report"),
]

