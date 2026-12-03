"""URL routing for the G-10 Investments & Project Accounts module."""

from django.urls import path

from investments import views

app_name = "investments"

urlpatterns = [
    path("", views.InvestmentDashboardView.as_view(), name="dashboard"),
    path("projects/add/", views.ProjectCreateView.as_view(), name="project_create"),
    path("projects/<int:pk>/", views.ProjectDetailView.as_view(), name="project_detail"),
    path("projects/<int:pk>/edit/", views.ProjectUpdateView.as_view(), name="project_edit"),
    path(
        "projects/<int:pk>/signatories/add/",
        views.AppointSignatoryView.as_view(),
        name="signatory_add",
    ),
    path(
        "signatories/<int:pk>/remove/",
        views.RemoveSignatoryView.as_view(),
        name="signatory_remove",
    ),
    path(
        "projects/<int:pk>/contributions/record/",
        views.RecordProjectContributionView.as_view(),
        name="record_contribution",
    ),
    path(
        "projects/<int:pk>/transfers/execute/",
        views.MainToProjectTransferView.as_view(),
        name="execute_transfer",
    ),
    path(
        "projects/<int:pk>/commence/",
        views.CommenceProjectView.as_view(),
        name="project_commence",
    ),
    path(
        "projects/<int:pk>/complete/",
        views.CompleteProjectView.as_view(),
        name="project_complete",
    ),
    path(
        "projects/<int:pk>/cashflows/record/",
        views.RecordProjectCashflowView.as_view(),
        name="record_cashflow",
    ),
    path(
        "projects/<int:pk>/profits/distribute/",
        views.DistributeProfitView.as_view(),
        name="distribute_profit",
    ),
    path(
        "holdings/<int:pk>/vest/",
        views.VestDeceasedSharesView.as_view(),
        name="vest_shares",
    ),
]

