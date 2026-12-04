"""URL routes for Member M-Pesa STK Push, Public Daraja Callbacks, and Treasurer/Admin Reconciliation."""

from django.urls import path

from mpesa import views

app_name = "mpesa"

urlpatterns = [
    # Member self-service STK Push & receipt PDF
    path("pay/", views.MemberMpesaPayView.as_view(), name="pay"),
    path("status/<int:pk>/", views.MpesaPaymentStatusView.as_view(), name="status"),
    path("status/<int:pk>/poll/", views.MpesaPaymentStatusPollView.as_view(), name="status_poll"),
    path("status/<int:pk>/check/", views.MpesaCheckStatusView.as_view(), name="check_status"),
    path("receipt/<int:pk>/pdf/", views.MpesaReceiptPDFView.as_view(), name="receipt_pdf"),
    # Public Daraja HTTPS Webhook endpoints (secret token protected)
    path("callback/<str:secret>/", views.MpesaSTKCallbackView.as_view(), name="stk_callback"),
    path("c2b/validate/<str:secret>/", views.MpesaC2BValidationView.as_view(), name="c2b_validation"),
    path("c2b/confirm/<str:secret>/", views.MpesaC2BConfirmationView.as_view(), name="c2b_confirmation"),
    # Treasurer & System Admin screens
    path("transactions/", views.MpesaAdminTransactionListView.as_view(), name="admin_list"),
    path("transactions/export/", views.MpesaExportView.as_view(), name="export"),
    path(
        "transactions/<int:pk>/reconcile/",
        views.MpesaMarkSingleReconciledView.as_view(),
        name="mark_reconciled",
    ),
    path("unallocated/", views.MpesaUnallocatedListView.as_view(), name="unallocated_list"),
    path(
        "unallocated/<int:pk>/allocate/",
        views.MpesaAllocateC2BView.as_view(),
        name="allocate_c2b",
    ),
    path("reconcile/", views.MpesaReconcileView.as_view(), name="reconcile"),
]

