"""
Views for Member 'Pay with M-Pesa' (HTMX live status), Public Daraja STK/C2B Webhooks,
and Treasurer/System Admin M-Pesa Register, Unallocated C2B Queue & I&M Bank Reconciliation.
"""

import csv
from datetime import datetime
from decimal import Decimal
import hmac
import json

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncDate
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt
from django.views.generic import ListView, TemplateView

from accounts.models import AccountStatus
from accounts.permissions import can_manage_users, can_record_money
from mpesa.daraja import get_mpesa_config
from mpesa.forms import AllocateC2BPaymentForm, MemberMpesaPayForm, MpesaReconcileForm
from mpesa.models import MpesaChannel, MpesaPurpose, MpesaStatus, MpesaTransaction
from mpesa.pdf import render_mpesa_receipt_pdf
from mpesa.services import (
    allocate_unallocated_mpesa_payment,
    check_pending_stk_transaction,
    get_member_payment_suggestions,
    get_mpesa_clearing_summary,
    process_c2b_confirmation,
    process_stk_callback,
    reconcile_mpesa_to_main_bank,
    start_member_stk_push,
)

ZERO = Decimal("0.00")


def _client_ip(request) -> str | None:
    xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if xff:
        return xff.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR")


def _can_manage_mpesa_admin(user) -> bool:
    return bool(
        user
        and user.is_authenticated
        and getattr(user, "account_status", None) == AccountStatus.ACTIVE
        and (can_record_money(user) or can_manage_users(user))
    )


class TreasurerOrAdminRequiredMixin(LoginRequiredMixin):
    """Restricts M-Pesa administration, C2B allocation, and I&M Bank reconciliation to Treasurer & System Admin."""

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not _can_manage_mpesa_admin(request.user):
            raise PermissionDenied(
                "Only the Treasurer or System Admin may manage M-Pesa transactions and bank reconciliation."
            )
        return super().dispatch(request, *args, **kwargs)


# =============================================================================
# 1. Member Self-Service: "Pay with M-Pesa" + Live HTMX Status Polling + PDF Receipt
# =============================================================================


class MemberMpesaPayView(LoginRequiredMixin, View):
    """Member 'Pay with M-Pesa' page showing live amount suggestions and sending STK Push."""

    template_name = "mpesa/pay.html"

    def _get_active_member(self, request):
        if getattr(request.user, "account_status", None) != AccountStatus.ACTIVE:
            raise PermissionDenied("Only active approved accounts may make M-Pesa payments.")
        member = getattr(request.user, "member_profile", None)
        return member

    def get(self, request):
        member = self._get_active_member(request)
        cfg = get_mpesa_config()
        if member is None:
            return render(
                request,
                self.template_name,
                {
                    "page_title": "Pay with M-Pesa",
                    "active_nav": "mpesa_pay",
                    "no_member_profile": True,
                    "mpesa_cfg": cfg,
                },
            )
        suggestions = get_member_payment_suggestions(member)
        form = MemberMpesaPayForm(member=member, default_amount=suggestions["monthly_share_due"])
        recent_txs = list(
            MpesaTransaction.objects.filter(member=member)
            .select_related("loan", "fine", "project", "contribution_receipt")[:10]
        )
        return render(
            request,
            self.template_name,
            {
                "page_title": "Pay with M-Pesa",
                "active_nav": "mpesa_pay",
                "member": member,
                "form": form,
                "suggestions": suggestions,
                "suggestions_json": json.dumps(
                    {
                        "MONTHLY_SHARE": str(suggestions["monthly_share_due"]),
                        "WELFARE": str(suggestions["welfare_due"]),
                        "ENTRY_SHARE": str(suggestions["entry_share_due"]),
                        "loans": {str(x["id"]): str(x["outstanding"]) for x in suggestions["active_loans"]},
                        "fines": {str(x["id"]): str(x["outstanding"]) for x in suggestions["unpaid_fines"]},
                        "projects": {str(x["id"]): str(x["suggested"]) for x in suggestions["active_projects"]},
                    }
                ),
                "recent_txs": recent_txs,
                "mpesa_cfg": cfg,
            },
        )

    def post(self, request):
        member = self._get_active_member(request)
        if member is None:
            messages.error(request, "Your login account is not yet linked to a Member profile.")
            return redirect("mpesa:pay")

        cfg = get_mpesa_config()
        suggestions = get_member_payment_suggestions(member)
        form = MemberMpesaPayForm(request.POST, member=member)
        if form.is_valid():
            cd = form.cleaned_data
            try:
                tx = start_member_stk_push(
                    user=request.user,
                    member=member,
                    purpose=cd["purpose"],
                    amount=cd["amount"],
                    phone_number=cd["phone_number"],
                    loan=cd.get("loan"),
                    fine=cd.get("fine"),
                    project=cd.get("project"),
                    period_year=suggestions["period_year"],
                    period_month=suggestions["period_month"],
                    request=request,
                    ip_address=_client_ip(request),
                )
                messages.info(
                    request,
                    "M-Pesa prompt sent! Check your phone and enter your M-Pesa PIN to complete payment.",
                )
                return redirect("mpesa:status", pk=tx.pk)
            except (ValidationError, PermissionDenied) as exc:
                err_msg = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
                form.add_error(None, err_msg)

        recent_txs = list(MpesaTransaction.objects.filter(member=member)[:10])
        return render(
            request,
            self.template_name,
            {
                "page_title": "Pay with M-Pesa",
                "active_nav": "mpesa_pay",
                "member": member,
                "form": form,
                "suggestions": suggestions,
                "suggestions_json": json.dumps(
                    {
                        "MONTHLY_SHARE": str(suggestions["monthly_share_due"]),
                        "WELFARE": str(suggestions["welfare_due"]),
                        "ENTRY_SHARE": str(suggestions["entry_share_due"]),
                        "loans": {str(x["id"]): str(x["outstanding"]) for x in suggestions["active_loans"]},
                        "fines": {str(x["id"]): str(x["outstanding"]) for x in suggestions["unpaid_fines"]},
                        "projects": {str(x["id"]): str(x["suggested"]) for x in suggestions["active_projects"]},
                    }
                ),
                "recent_txs": recent_txs,
                "mpesa_cfg": cfg,
            },
        )


def _get_tx_for_viewer(request, pk: int) -> MpesaTransaction:
    tx = get_object_or_404(
        MpesaTransaction.objects.select_related(
            "member", "loan", "fine", "project", "contribution_receipt", "loan_repayment", "fine_payment"
        ),
        pk=pk,
    )
    if _can_manage_mpesa_admin(request.user):
        return tx
    if tx.member_id and tx.member.user_id == request.user.pk:
        return tx
    raise PermissionDenied("You do not have permission to view this M-Pesa transaction.")


class MpesaPaymentStatusView(LoginRequiredMixin, View):
    """Live M-Pesa transaction status page with HTMX auto-polling until completion."""

    def get(self, request, pk):
        tx = _get_tx_for_viewer(request, pk)
        return render(
            request,
            "mpesa/payment_status.html",
            {
                "page_title": f"M-Pesa Payment Status #{tx.pk}",
                "active_nav": "mpesa_pay",
                "tx": tx,
                "mpesa_cfg": get_mpesa_config(),
            },
        )


class MpesaPaymentStatusPollView(LoginRequiredMixin, View):
    """HTMX partial polled every 3 seconds until the STK Push reaches a terminal status."""

    def get(self, request, pk):
        tx = _get_tx_for_viewer(request, pk)
        return render(
            request,
            "mpesa/partials/payment_status_card.html",
            {"tx": tx},
        )


class MpesaCheckStatusView(LoginRequiredMixin, View):
    """Fallback 'Check Status' button triggering Daraja STK Push Query API."""

    def post(self, request, pk):
        tx = _get_tx_for_viewer(request, pk)
        updated = check_pending_stk_transaction(tx.pk)
        if updated.status == MpesaStatus.SUCCESS:
            messages.success(
                request,
                f"Payment confirmed! M-Pesa Receipt: {updated.mpesa_receipt_number}.",
            )
        elif updated.status in {MpesaStatus.FAILED, MpesaStatus.CANCELLED, MpesaStatus.TIMEOUT}:
            messages.warning(
                request,
                f"Payment status updated: {updated.get_status_display()} — {updated.result_description}",
            )
        else:
            messages.info(request, "Transaction is still awaiting M-Pesa confirmation on your phone.")

        next_url = request.POST.get("next") or reverse("mpesa:status", args=[updated.pk])
        return redirect(next_url)


class MpesaReceiptPDFView(LoginRequiredMixin, View):
    """Stream official numbered PDF receipt for a confirmed M-Pesa payment."""

    def get(self, request, pk):
        tx = _get_tx_for_viewer(request, pk)
        if tx.status != MpesaStatus.SUCCESS:
            raise PermissionDenied("PDF receipts are only available for confirmed successful payments.")
        pdf_bytes = render_mpesa_receipt_pdf(tx)
        resp = HttpResponse(pdf_bytes, content_type="application/pdf")
        safe_code = (tx.official_receipt_code or f"MPESA-{tx.pk}").replace("/", "-")
        resp["Content-Disposition"] = f'inline; filename="{safe_code}.pdf"'
        return resp


# =============================================================================
# 2. Public Daraja HTTPS Webhook Endpoints (Secret URL Token + Optional IP Allow-List)
# =============================================================================


def _verify_webhook_security(request, secret: str) -> JsonResponse | None:
    """Validate secret URL token and optional Safaricom IP allow-list."""
    cfg = get_mpesa_config()
    expected_secret = cfg["callback_secret"]
    if not expected_secret or not secret or not hmac.compare_digest(secret, expected_secret):
        return JsonResponse({"ResultCode": 1, "ResultDesc": "Forbidden"}, status=403)

    allowed_ips = cfg["allowed_ips"]
    if allowed_ips:
        client_ip = _client_ip(request) or ""
        if client_ip not in allowed_ips:
            return JsonResponse({"ResultCode": 1, "ResultDesc": "IP not allowed"}, status=403)
    return None


@method_decorator(csrf_exempt, name="dispatch")
class MpesaSTKCallbackView(View):
    """Public HTTPS callback endpoint receiving Safaricom Daraja STK Push results."""

    def post(self, request, secret):
        denied = _verify_webhook_security(request, secret)
        if denied is not None:
            return denied

        try:
            payload = json.loads(request.body.decode("utf-8"))
        except Exception:
            return JsonResponse({"ResultCode": 1, "ResultDesc": "Invalid JSON"}, status=400)

        try:
            process_stk_callback(payload, ip_address=_client_ip(request))
        except ValidationError as exc:
            return JsonResponse(
                {"ResultCode": 1, "ResultDesc": "; ".join(exc.messages)},
                status=400,
            )
        except Exception:
            # Always acknowledge Daraja quickly so Safaricom doesn't hammer retries endlessly;
            # errors are already persisted on `tx.recording_error` and emailed to System Admin.
            return JsonResponse({"ResultCode": 0, "ResultDesc": "Accepted"})

        return JsonResponse({"ResultCode": 0, "ResultDesc": "Accepted"})


@method_decorator(csrf_exempt, name="dispatch")
class MpesaC2BValidationView(View):
    """Public Daraja C2B Validation endpoint (verifies positive amount & valid payload)."""

    def post(self, request, secret):
        denied = _verify_webhook_security(request, secret)
        if denied is not None:
            return denied
        try:
            payload = json.loads(request.body.decode("utf-8"))
            amt = Decimal(str(payload.get("TransAmount", "0")))
            if amt <= ZERO:
                return JsonResponse({"ResultCode": "C2B00013", "ResultDesc": "Invalid Amount"})
        except Exception:
            return JsonResponse({"ResultCode": "C2B00016", "ResultDesc": "Invalid Payload"})
        return JsonResponse({"ResultCode": 0, "ResultDesc": "Accepted"})


@method_decorator(csrf_exempt, name="dispatch")
class MpesaC2BConfirmationView(View):
    """Public Daraja C2B Confirmation endpoint (auto-matches member number or queues Unallocated)."""

    def post(self, request, secret):
        denied = _verify_webhook_security(request, secret)
        if denied is not None:
            return denied
        try:
            payload = json.loads(request.body.decode("utf-8"))
        except Exception:
            return JsonResponse({"ResultCode": 1, "ResultDesc": "Invalid JSON"}, status=400)

        try:
            process_c2b_confirmation(payload, ip_address=_client_ip(request))
        except ValidationError as exc:
            return JsonResponse({"ResultCode": 1, "ResultDesc": "; ".join(exc.messages)}, status=400)
        except Exception:
            return JsonResponse({"ResultCode": 0, "ResultDesc": "Accepted"})

        return JsonResponse({"ResultCode": 0, "ResultDesc": "Accepted"})


# =============================================================================
# 3. Treasurer / System Admin Screens: Register, Export, Unallocated Queue & Reconcile
# =============================================================================


def _filter_admin_transactions(params):
    qs = MpesaTransaction.objects.select_related(
        "member", "loan", "fine", "project", "contribution_receipt", "reconciled_by"
    ).all()
    q = (params.get("q") or "").strip()
    status = (params.get("status") or "").strip().upper()
    channel = (params.get("channel") or "").strip().upper()
    purpose = (params.get("purpose") or "").strip().upper()
    reconciled = (params.get("reconciled") or "").strip().lower()
    date_from = parse_date((params.get("date_from") or "").strip())
    date_to = parse_date((params.get("date_to") or "").strip())

    if status in MpesaStatus.values:
        qs = qs.filter(status=status)
    if channel in MpesaChannel.values:
        qs = qs.filter(channel=channel)
    if purpose in MpesaPurpose.values:
        qs = qs.filter(purpose=purpose)
    if reconciled == "yes":
        qs = qs.filter(is_reconciled=True)
    elif reconciled == "no":
        qs = qs.filter(is_reconciled=False)
    if date_from:
        qs = qs.filter(created_at__gte=timezone.make_aware(datetime.combine(date_from, datetime.min.time())))
    if date_to:
        qs = qs.filter(created_at__lte=timezone.make_aware(datetime.combine(date_to, datetime.max.time())))
    if q:
        qs = qs.filter(
            Q(mpesa_receipt_number__icontains=q)
            | Q(checkout_request_id__icontains=q)
            | Q(phone_number__icontains=q)
            | Q(account_reference__icontains=q)
            | Q(payer_name__icontains=q)
            | Q(member__full_name__icontains=q)
            | Q(member__member_number__icontains=q)
        )
    return qs


class MpesaAdminTransactionListView(TreasurerOrAdminRequiredMixin, ListView):
    """Treasurer & System Admin M-Pesa transactions register with filters, daily totals & export."""

    model = MpesaTransaction
    template_name = "mpesa/transaction_list.html"
    context_object_name = "transactions"
    paginate_by = 30

    def get_queryset(self):
        return _filter_admin_transactions(self.request.GET)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        filtered = self.get_queryset()
        success_qs = filtered.filter(status=MpesaStatus.SUCCESS)
        daily_totals = list(
            success_qs.annotate(day=TruncDate("created_at"))
            .values("day")
            .annotate(tx_count=Count("id"), total_amount=Sum("amount_received"))
            .order_by("-day")[:14]
        )
        context["page_title"] = "M-Pesa Transactions"
        context["active_nav"] = "mpesa_admin"
        context["mpesa_cfg"] = get_mpesa_config()
        context["clearing_summary"] = get_mpesa_clearing_summary()
        context["daily_totals"] = daily_totals
        context["status_choices"] = MpesaStatus.choices
        context["channel_choices"] = MpesaChannel.choices
        context["purpose_choices"] = MpesaPurpose.choices
        context["current_q"] = self.request.GET.get("q", "").strip()
        context["current_status"] = self.request.GET.get("status", "").strip().upper()
        context["current_channel"] = self.request.GET.get("channel", "").strip().upper()
        context["current_purpose"] = self.request.GET.get("purpose", "").strip().upper()
        context["current_reconciled"] = self.request.GET.get("reconciled", "").strip().lower()
        context["current_date_from"] = self.request.GET.get("date_from", "").strip()
        context["current_date_to"] = self.request.GET.get("date_to", "").strip()
        context["filtered_success_total"] = success_qs.aggregate(t=Sum("amount_received"))["t"] or ZERO
        context["filtered_count"] = filtered.count()
        return context


class MpesaExportView(TreasurerOrAdminRequiredMixin, View):
    """Export filtered M-Pesa transactions to CSV or Excel (.xlsx)."""

    def get(self, request):
        fmt = (request.GET.get("format") or "csv").strip().lower()
        rows = list(_filter_admin_transactions(request.GET)[:10000])
        ts_label = timezone.localtime(timezone.now()).strftime("%Y%m%d_%H%M%S")
        headers = [
            "Date",
            "M-Pesa Receipt",
            "Channel",
            "Member",
            "Account Ref",
            "Phone",
            "Purpose",
            "Requested (KES)",
            "Received (KES)",
            "Advance (KES)",
            "Status",
            "Recorded?",
            "Reconciled?",
            "Bank Sweep Ref",
            "Sandbox?",
        ]

        if fmt == "xlsx":
            from reports.exporters import render_report_excel

            data = [
                [
                    timezone.localtime(t.created_at),
                    t.mpesa_receipt_number or "",
                    t.get_channel_display(),
                    f"{t.member.member_number} — {t.member.full_name}" if t.member_id else (t.payer_name or "Unallocated"),
                    t.account_reference,
                    t.phone_number,
                    t.get_purpose_display(),
                    t.amount,
                    t.amount_received if t.amount_received is not None else ZERO,
                    t.advance_amount,
                    t.get_status_display(),
                    "Yes" if t.is_recorded else "No",
                    "Yes" if t.is_reconciled else "No",
                    t.bank_transfer_reference,
                    "Sandbox" if t.is_sandbox else "Live",
                ]
                for t in rows
            ]
            xlsx_bytes = render_report_excel(
                title="M-Pesa Transactions Register",
                subtitle=f"{len(rows)} transactions exported",
                sheets=[{"name": "M-Pesa Register", "headers": headers, "rows": data}],
            )
            resp = HttpResponse(
                xlsx_bytes,
                content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
            resp["Content-Disposition"] = f'attachment; filename="g10_mpesa_{ts_label}.xlsx"'
            return resp

        resp = HttpResponse(content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = f'attachment; filename="g10_mpesa_{ts_label}.csv"'
        writer = csv.writer(resp)
        writer.writerow(headers)
        for t in rows:
            writer.writerow(
                [
                    timezone.localtime(t.created_at).strftime("%Y-%m-%d %H:%M:%S"),
                    t.mpesa_receipt_number or "",
                    t.get_channel_display(),
                    f"{t.member.member_number} - {t.member.full_name}" if t.member_id else (t.payer_name or "Unallocated"),
                    t.account_reference,
                    t.phone_number,
                    t.get_purpose_display(),
                    f"{t.amount:.2f}",
                    f"{t.effective_amount:.2f}" if t.amount_received is not None else "",
                    f"{t.advance_amount:.2f}",
                    t.get_status_display(),
                    "Yes" if t.is_recorded else "No",
                    "Yes" if t.is_reconciled else "No",
                    t.bank_transfer_reference,
                    "Sandbox" if t.is_sandbox else "Live",
                ]
            )
        return resp


class MpesaUnallocatedListView(TreasurerOrAdminRequiredMixin, TemplateView):
    """Unallocated direct C2B Paybill payments awaiting Treasurer/Admin member assignment."""

    template_name = "mpesa/unallocated_list.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Unallocated M-Pesa Payments"
        context["active_nav"] = "mpesa_admin"
        context["mpesa_cfg"] = get_mpesa_config()
        context["unallocated_txs"] = list(
            MpesaTransaction.objects.filter(is_unallocated=True).order_by("-created_at")
        )
        context["alloc_form"] = AllocateC2BPaymentForm()
        return context


class MpesaAllocateC2BView(TreasurerOrAdminRequiredMixin, View):
    """POST action to assign an unmatched C2B payment to a member & purpose."""

    def post(self, request, pk):
        tx = get_object_or_404(MpesaTransaction, pk=pk, is_unallocated=True)
        form = AllocateC2BPaymentForm(request.POST)
        if form.is_valid():
            cd = form.cleaned_data
            try:
                recorded = allocate_unallocated_mpesa_payment(
                    tx=tx,
                    member=cd["member"],
                    purpose=cd["purpose"],
                    actor=request.user,
                    loan=cd.get("loan"),
                    fine=cd.get("fine"),
                    project=cd.get("project"),
                    ip_address=_client_ip(request),
                )
                messages.success(
                    request,
                    f"Allocated {recorded.mpesa_receipt_number} (Ksh {recorded.effective_amount:,.2f}) "
                    f"to {recorded.member.full_name} and auto-recorded ({recorded.official_receipt_code}).",
                )
            except (ValidationError, PermissionDenied) as exc:
                msg = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
                messages.error(request, msg)
        else:
            messages.error(request, "Please select a valid member and payment purpose.")
        return redirect("mpesa:unallocated_list")


class MpesaReconcileView(TreasurerOrAdminRequiredMixin, View):
    """Reconcile confirmed M-Pesa Clearing transactions into the Main I&M Bank Kitale Account."""

    template_name = "mpesa/reconcile.html"

    def get(self, request):
        unreconciled = list(
            MpesaTransaction.objects.filter(
                status=MpesaStatus.SUCCESS,
                is_reconciled=False,
            )
            .select_related("member")
            .order_by("created_at")
        )
        recently_reconciled = list(
            MpesaTransaction.objects.filter(is_reconciled=True)
            .select_related("member", "reconciled_by", "reconciliation_journal")
            .order_by("-reconciled_at")[:25]
        )
        return render(
            request,
            self.template_name,
            {
                "page_title": "M-Pesa to I&M Bank Reconciliation",
                "active_nav": "mpesa_admin",
                "mpesa_cfg": get_mpesa_config(),
                "clearing_summary": get_mpesa_clearing_summary(),
                "unreconciled": unreconciled,
                "recently_reconciled": recently_reconciled,
                "form": MpesaReconcileForm(),
            },
        )

    def post(self, request):
        raw_ids = request.POST.getlist("tx_ids")
        tx_ids = [int(i) for i in raw_ids if str(i).isdigit()]
        if not tx_ids:
            messages.warning(request, "Select at least one confirmed M-Pesa transaction to reconcile.")
            return redirect("mpesa:reconcile")

        form = MpesaReconcileForm(request.POST)
        if form.is_valid():
            cd = form.cleaned_data
            try:
                journal, count, total = reconcile_mpesa_to_main_bank(
                    tx_ids=tx_ids,
                    bank_transfer_reference=cd["bank_transfer_reference"],
                    reconciliation_date=cd["reconciliation_date"],
                    actor=request.user,
                    notes=cd.get("notes", ""),
                    ip_address=_client_ip(request),
                )
                messages.success(
                    request,
                    f"Reconciled {count} M-Pesa payment(s) totaling Ksh {total:,.2f} to I&M Bank Kitale "
                    f"(Journal {journal.entry_number}).",
                )
                return redirect("mpesa:reconcile")
            except (ValidationError, PermissionDenied) as exc:
                msg = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
                messages.error(request, msg)
        else:
            messages.error(request, "Please provide a valid I&M Bank transfer reference and date.")
        return redirect("mpesa:reconcile")


class MpesaMarkSingleReconciledView(TreasurerOrAdminRequiredMixin, View):
    """Quick 'Mark as Reconciled' action from the M-Pesa transactions register."""

    def post(self, request, pk):
        tx = get_object_or_404(MpesaTransaction, pk=pk, status=MpesaStatus.SUCCESS, is_reconciled=False)
        ref = (request.POST.get("bank_transfer_reference") or f"IM-MANUAL-{tx.mpesa_receipt_number or tx.pk}").strip()
        try:
            journal, _, total = reconcile_mpesa_to_main_bank(
                tx_ids=[tx.pk],
                bank_transfer_reference=ref,
                reconciliation_date=timezone.localdate(),
                actor=request.user,
                notes="Marked reconciled from M-Pesa register",
                ip_address=_client_ip(request),
            )
            messages.success(
                request,
                f"Marked {tx.mpesa_receipt_number} (Ksh {total:,.2f}) reconciled to I&M Bank ({journal.entry_number}).",
            )
        except (ValidationError, PermissionDenied) as exc:
            msg = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
            messages.error(request, msg)
        return redirect("mpesa:admin_list")

