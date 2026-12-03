"""URL configuration for the finance (fines & discipline) application."""

from django.urls import path

from finance import accounting_views, views

app_name = "finance"

urlpatterns = [
    path("", views.FineListView.as_view(), name="fine_list"),
    path("raise/", views.FineRaiseView.as_view(), name="fine_raise"),
    path("<int:pk>/", views.FineDetailView.as_view(), name="fine_detail"),
    path("<int:pk>/collect/", views.FineCollectView.as_view(), name="fine_collect"),
    path("discipline/", views.DisciplineDashboardView.as_view(), name="discipline_dashboard"),
    path("discipline/scan-agm-arrears/", views.ScanAGMArrearsView.as_view(), name="scan_agm_arrears"),
    path(
        "discipline/agm-arrears/<int:pk>/deduct/",
        views.ExecuteAGMDeductionView.as_view(),
        name="execute_agm_deduction",
    ),
    path("discipline/suspensions/add/", views.IssueSuspensionView.as_view(), name="suspension_add"),
    path(
        "discipline/suspensions/<int:pk>/lift/",
        views.LiftSuspensionView.as_view(),
        name="suspension_lift",
    ),
    path("discipline/expulsions/add/", views.RecommendExpulsionView.as_view(), name="expulsion_add"),
    path("discipline/expulsions/<int:pk>/", views.ExpulsionDetailView.as_view(), name="expulsion_detail"),
    path(
        "discipline/expulsions/<int:pk>/vote/",
        views.RecordExpulsionVoteView.as_view(),
        name="expulsion_vote",
    ),
    path(
        "discipline/expulsions/<int:pk>/enact/",
        views.EnactExpulsionView.as_view(),
        name="expulsion_enact",
    ),
    path("dividends/", views.DividendCycleListView.as_view(), name="dividend_list"),
    path(
        "dividends/generate/",
        views.GenerateDividendScheduleView.as_view(),
        name="dividend_generate",
    ),
    path(
        "dividends/<int:pk>/",
        views.DividendCycleDetailView.as_view(),
        name="dividend_detail",
    ),
    path(
        "dividends/<int:pk>/approve/",
        views.ApproveDividendScheduleView.as_view(),
        name="dividend_approve",
    ),
    path(
        "dividends/<int:pk>/payout/",
        views.ExecuteDividendPayoutView.as_view(),
        name="dividend_execute_payout",
    ),
    path(
        "dividends/<int:pk>/cancel/",
        views.CancelDividendCycleView.as_view(),
        name="dividend_cancel",
    ),
    # Banking, General Ledger, 3-of-4 Signatories, Petty Cash, Reconciliation & Annual Report
    path(
        "banking/",
        accounting_views.BankingAndGLDashboardView.as_view(),
        name="banking_dashboard",
    ),
    path(
        "banking/signatories/appoint/",
        accounting_views.AppointMainSignatoryView.as_view(),
        name="signatory_appoint",
    ),
    path(
        "banking/signatories/<int:pk>/remove/",
        accounting_views.RemoveMainSignatoryView.as_view(),
        name="signatory_remove",
    ),
    path(
        "banking/vouchers/",
        accounting_views.PaymentVoucherListView.as_view(),
        name="voucher_list",
    ),
    path(
        "banking/vouchers/add/",
        accounting_views.PaymentVoucherCreateView.as_view(),
        name="voucher_create",
    ),
    path(
        "banking/vouchers/<int:pk>/",
        accounting_views.PaymentVoucherDetailView.as_view(),
        name="voucher_detail",
    ),
    path(
        "banking/vouchers/<int:pk>/sign/",
        accounting_views.PaymentVoucherSignView.as_view(),
        name="voucher_sign",
    ),
    path(
        "banking/vouchers/<int:pk>/execute/",
        accounting_views.PaymentVoucherExecuteView.as_view(),
        name="voucher_execute",
    ),
    path(
        "banking/petty-cash/",
        accounting_views.PettyCashView.as_view(),
        name="petty_cash",
    ),
    path(
        "banking/operating/",
        accounting_views.OperatingTransactionsView.as_view(),
        name="operating_list",
    ),
    path(
        "banking/reconciliation/",
        accounting_views.BankReconciliationListView.as_view(),
        name="reconciliation_list",
    ),
    path(
        "banking/reconciliation/<int:pk>/",
        accounting_views.BankReconciliationDetailView.as_view(),
        name="reconciliation_detail",
    ),
    path(
        "banking/reconciliation/<int:pk>/add-item/",
        accounting_views.BankReconciliationAddItemView.as_view(),
        name="reconciliation_add_item",
    ),
    path(
        "banking/annual-report/",
        accounting_views.AnnualFinancialReportView.as_view(),
        name="annual_report",
    ),
]

