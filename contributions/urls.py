"""URL configuration for the contributions application."""

from django.urls import path

from contributions import views

app_name = "contributions"

urlpatterns = [
    path("", views.ContributionsOverviewView.as_view(), name="overview"),
    path("record/", views.RecordContributionPaymentView.as_view(), name="record_payment"),
    path(
        "generate-obligations/",
        views.GenerateMonthlyObligationsView.as_view(),
        name="generate_obligations",
    ),
    path(
        "assess-defaults/",
        views.AssessDefaultsView.as_view(),
        name="assess_defaults",
    ),
    path("arrears/", views.ArrearsDashboardView.as_view(), name="arrears"),
    path("receipts/", views.ReceiptListView.as_view(), name="receipt_list"),
    path("receipts/<int:pk>/", views.ReceiptDetailView.as_view(), name="receipt_detail"),
    path("receipts/<int:pk>/pdf/", views.ReceiptPDFView.as_view(), name="receipt_pdf"),
    path(
        "members/<int:member_pk>/ledger/",
        views.MemberLedgerView.as_view(),
        name="member_ledger",
    ),
    path(
        "monthly/<int:pk>/excuse/",
        views.ExcuseMonthlyShareView.as_view(),
        name="excuse_monthly",
    ),
]

