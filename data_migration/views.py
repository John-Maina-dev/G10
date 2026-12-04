"""
Views for the G-10 Existing Records / Data Migration workspace:
- Migration Hub & Batch History (System Admin, Treasurer, Auditor, Chairperson)
- Step-by-Step Excel/CSV Import Wizard with Dry-Run Preview & Error Report Export (Admin & Treasurer)
- Batch Detail & Full Transactional Rollback (Admin & Treasurer; Auditor read-only)
- Fast Spreadsheet Bulk-Entry Grid supporting Tab navigation & direct Paste from Excel
- Control Totals Reconciliation, Dual-Approved Adjustments (Treasurer + Chairperson), Excel/PDF Export & Finalize Lock
- Pre-Go-Live Member Statement Previews with Member Confirm / Dispute & Treasurer Dispute Resolution
- Interactive In-App Guide & Recommended Order Checklist
"""

from decimal import Decimal
import json

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import DetailView, TemplateView

from accounts.models import UserRole
from accounts.permissions import (
    can_manage_migration,
    can_manage_users,
    can_record_money,
    can_view_migration,
)
from contributions.models import PaymentMethod
from core.system_settings_services import get_system_settings
from data_migration.forms import (
    MigrationUploadForm,
    ReconciliationAdjustmentForm,
    ReconciliationControlTotalsForm,
)
from data_migration.importers import (
    execute_migration_import,
    import_bulk_contribution_grid,
    rollback_import_batch,
)
from data_migration.models import (
    ImportBatch,
    ImportBatchStatus,
    MemberStatementConfirmation,
    MigrationDataType,
    MigrationReconciliation,
    ReconciliationAdjustment,
    StatementConfirmationStatus,
)
from data_migration.reconciliation import (
    approve_reconciliation_adjustment,
    build_reconciliation_report,
    compute_per_member_reconciliation_rows,
    compute_system_control_totals,
    create_reconciliation_adjustment,
    export_reconciliation_pdf,
    export_reconciliation_xlsx,
    finalize_migration,
    resolve_member_statement_dispute,
    save_control_totals,
    submit_member_statement_response,
    sync_member_statement_confirmations,
)
from data_migration.templates_xlsx import (
    TEMPLATE_SPECS,
    build_error_report_xlsx,
    build_template_xlsx,
)
from members.models import Member, MemberStatus


def _client_ip(request) -> str | None:
    xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if xff:
        return xff.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR")


class MigrationViewMixin(LoginRequiredMixin):
    """Allow System Admin, Treasurer, Chairperson, and Auditor read access to migration screens."""

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not can_view_migration(request.user):
            raise PermissionDenied(
                "Only System Admin, Treasurer, Chairperson, or Auditor may access the Data Migration workspace."
            )
        return super().dispatch(request, *args, **kwargs)


class MigrationManageMixin(LoginRequiredMixin):
    """Strictly allow ONLY System Admin and Treasurer to execute imports, rollbacks, or bulk grid posts."""

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not can_manage_migration(request.user):
            raise PermissionDenied(
                "Only the System Admin and Treasurer are permitted to import, modify, or roll back migration data."
            )
        return super().dispatch(request, *args, **kwargs)


class MigrationHubView(MigrationViewMixin, TemplateView):
    """Overview hub showing Migration Mode state, 14 templates, live system totals, and recent batches."""

    template_name = "data_migration/hub.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        cfg = get_system_settings()
        context["page_title"] = "Existing Records & Data Migration"
        context["active_nav"] = "data_migration"
        context["sys_cfg"] = cfg
        context["can_manage"] = can_manage_migration(self.request.user)
        context["templates_list"] = list(TEMPLATE_SPECS.values())
        context["batches"] = ImportBatch.objects.select_related("uploaded_by", "rolled_back_by")[:30]
        context["live_totals"] = compute_system_control_totals(as_of_date=cfg.migration_go_live_date)
        context["latest_reconciliation"] = MigrationReconciliation.objects.order_by("-created_at", "-id").first()
        context["confirmation_counts"] = {
            "total": Member.objects.exclude(status=MemberStatus.ARCHIVED).count(),
            "confirmed": MemberStatementConfirmation.objects.filter(status=StatementConfirmationStatus.CONFIRMED).count(),
            "disputed": MemberStatementConfirmation.objects.filter(status=StatementConfirmationStatus.DISPUTED).count(),
        }
        return context


class DownloadTemplateView(MigrationViewMixin, View):
    """Download any of the 14 styled Excel (.xlsx) migration templates with dropdowns & instructions."""

    def get(self, request, data_type):
        if data_type not in TEMPLATE_SPECS:
            raise Http404("Unknown migration template.")
        filename, content = build_template_xlsx(data_type)
        resp = HttpResponse(
            content,
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        resp["Content-Disposition"] = f'attachment; filename="{filename}"'
        return resp


class ImportWizardView(MigrationManageMixin, TemplateView):
    """Step-by-step Excel/CSV import wizard: Choose type -> Template -> Upload -> Dry-Run Preview -> Commit."""

    template_name = "data_migration/wizard.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        selected = (self.request.GET.get("type") or MigrationDataType.MEMBERS).strip()
        if selected not in TEMPLATE_SPECS:
            selected = MigrationDataType.MEMBERS
        context["page_title"] = "Data Migration Import Wizard"
        context["active_nav"] = "data_migration"
        context["form"] = kwargs.get("form") or MigrationUploadForm(initial={"data_type": selected})
        context["templates_list"] = list(TEMPLATE_SPECS.values())
        context["selected_spec"] = TEMPLATE_SPECS[selected]
        context["batch"] = kwargs.get("batch")
        context["validation"] = kwargs.get("validation")
        context["was_dry_run"] = kwargs.get("was_dry_run", False)
        return context

    def post(self, request, *args, **kwargs):
        form = MigrationUploadForm(request.POST, request.FILES)
        mode = (request.POST.get("submit_mode") or "dry_run").strip().lower()
        dry_run = mode != "commit"

        if not form.is_valid():
            return self.render_to_response(self.get_context_data(form=form))

        cd = form.cleaned_data
        uploaded = cd["upload_file"]
        file_bytes = uploaded.read()
        filename = getattr(uploaded, "name", "upload.xlsx")

        try:
            batch, validation = execute_migration_import(
                data_type=cd["data_type"],
                file_bytes=file_bytes,
                filename=filename,
                actor=request.user,
                dry_run=dry_run,
                chunk_size=cd.get("chunk_size") or 200,
                notes=cd.get("notes", ""),
                ip_address=_client_ip(request),
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
            return self.render_to_response(self.get_context_data(form=form))

        if not validation.is_valid:
            messages.error(
                request,
                f"Validation found {len(validation.errors)} error(s) across {validation.rows_rejected} row(s). "
                f"Download the Excel error report, fix the cells, and re-upload.",
            )
        elif dry_run:
            messages.info(
                request,
                f"Dry-run passed ({validation.rows_valid} valid row(s)). Review the preview below, then click 'Confirm & Import'.",
            )
        else:
            messages.success(
                request,
                f"Successfully imported batch {batch.batch_code}: {batch.rows_created} row(s) created and posted to ledger.",
            )
            return redirect("data_migration:batch_detail", pk=batch.pk)

        return self.render_to_response(
            self.get_context_data(
                form=form,
                batch=batch,
                validation=validation,
                was_dry_run=dry_run,
            )
        )


class ImportBatchDetailView(MigrationViewMixin, DetailView):
    """Detailed audit view for an ImportBatch, showing created object counts, errors, and Rollback control."""

    model = ImportBatch
    template_name = "data_migration/batch_detail.html"
    context_object_name = "batch"

    def get_queryset(self):
        return ImportBatch.objects.select_related("uploaded_by", "rolled_back_by")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        batch = self.object
        context["page_title"] = f"Import Batch — {batch.batch_code}"
        context["active_nav"] = "data_migration"
        context["can_manage"] = can_manage_migration(self.request.user)
        context["manifest_summary"] = [
            {"model": key, "count": len(ids)}
            for key, ids in (batch.created_objects_manifest or {}).items()
            if ids
        ]
        return context


class DownloadBatchErrorReportView(MigrationViewMixin, View):
    """Download an Excel (.xlsx) error report for any failed validation ImportBatch."""

    def get(self, request, pk):
        batch = get_object_or_404(ImportBatch, pk=pk)
        xlsx_bytes = build_error_report_xlsx(
            data_type=batch.get_data_type_display(),
            errors=batch.validation_errors_json or [],
            source_filename=batch.source_filename,
        )
        resp = HttpResponse(
            xlsx_bytes,
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        resp["Content-Disposition"] = f'attachment; filename="{batch.batch_code}_errors.xlsx"'
        return resp


class ImportBatchRollbackView(MigrationManageMixin, View):
    """Atomically roll back every object created by an ImportBatch (blocked after finalization)."""

    def post(self, request, pk):
        batch = get_object_or_404(ImportBatch, pk=pk)
        reason = request.POST.get("reason") or ""
        try:
            res = rollback_import_batch(
                batch=batch,
                actor=request.user,
                reason=reason,
                ip_address=_client_ip(request),
            )
            messages.warning(
                request,
                f"Rolled back batch {res['batch_code']}: removed {res['total_deleted']} object(s).",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect("data_migration:batch_detail", pk=batch.pk)


class BulkEntryGridView(MigrationManageMixin, TemplateView):
    """
    Fast spreadsheet-like Bulk-Entry Grid for typing or pasting many monthly contributions
    from Excel at once (Tab navigation, Add Row, Paste TSV from Excel, Dry Run & Atomic Post).
    """

    template_name = "data_migration/bulk_entry.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Fast Bulk-Entry Contributions Grid"
        context["active_nav"] = "data_migration"
        context["members"] = list(
            Member.objects.exclude(status=MemberStatus.ARCHIVED)
            .only("id", "member_number", "full_name")
            .order_by("member_number")
        )
        context["payment_methods"] = PaymentMethod.choices
        context["today_iso"] = timezone.localdate().isoformat()
        context["default_month"] = timezone.localdate().strftime("%Y-%m")
        context["validation"] = kwargs.get("validation")
        context["batch"] = kwargs.get("batch")
        return context

    def post(self, request, *args, **kwargs):
        raw_json = request.POST.get("rows_json") or "[]"
        dry_run = (request.POST.get("submit_mode") or "commit").strip().lower() == "dry_run"
        notes = (request.POST.get("batch_notes") or "").strip()

        try:
            parsed = json.loads(raw_json)
            if not isinstance(parsed, list):
                raise ValueError("Invalid grid payload.")
        except Exception:
            messages.error(request, "Could not read bulk grid rows. Please retry.")
            return self.render_to_response(self.get_context_data())

        raw_rows: list[tuple[int, dict]] = []
        for idx, item in enumerate(parsed, start=1):
            if not isinstance(item, dict):
                continue
            if not any(str(v or "").strip() for v in item.values()):
                continue
            raw_rows.append((idx, item))

        try:
            batch, validation = import_bulk_contribution_grid(
                raw_rows=raw_rows,
                actor=request.user,
                dry_run=dry_run,
                notes=notes,
                ip_address=_client_ip(request),
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
            return self.render_to_response(self.get_context_data())

        if not validation.is_valid:
            messages.error(
                request,
                f"Grid validation found {len(validation.errors)} error(s). Review and fix highlighted rows.",
            )
            return self.render_to_response(
                self.get_context_data(batch=batch, validation=validation)
            )
        if dry_run:
            messages.info(request, f"Dry-run passed for {validation.rows_valid} row(s). Click 'Post All Rows' to save.")
            return self.render_to_response(
                self.get_context_data(batch=batch, validation=validation)
            )

        messages.success(
            request,
            f"Bulk grid posted as batch {batch.batch_code} ({batch.rows_created} contribution row(s) recorded).",
        )
        return redirect("data_migration:batch_detail", pk=batch.pk)


class ReconciliationView(MigrationViewMixin, TemplateView):
    """
    Pre-Go-Live Reconciliation workspace:
    - Treasurer enters Control Totals from group's paper/Excel books
    - Live comparison & per-member breakdown with variance highlights
    - Adjustment entries requiring dual Treasurer + Chairperson approval
    - Finalize Migration button (enabled strictly when every difference is 0.00)
    """

    template_name = "data_migration/reconciliation.html"

    def _get_latest_reconciliation(self):
        return MigrationReconciliation.objects.order_by("-created_at", "-id").first()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        cfg = get_system_settings()
        rec = kwargs.get("reconciliation") or self._get_latest_reconciliation()
        user = self.request.user
        role = getattr(user, "role", None)

        context["page_title"] = "Migration Reconciliation & Finalization"
        context["active_nav"] = "data_migration"
        context["sys_cfg"] = cfg
        context["can_manage"] = can_manage_migration(user)
        context["can_approve_as_treasurer"] = role == UserRole.TREASURER
        context["can_approve_as_chairperson"] = role == UserRole.CHAIRPERSON
        context["can_finalize"] = bool(can_manage_users(user) or can_record_money(user))

        if rec is not None:
            report = build_reconciliation_report(rec)
            initial = {
                "as_of_date": rec.as_of_date,
                "control_total_shares": rec.control_total_shares,
                "control_welfare_fund": rec.control_welfare_fund,
                "control_loans_outstanding": rec.control_loans_outstanding,
                "control_fines_owed": rec.control_fines_owed,
                "control_main_bank_balance": rec.control_main_bank_balance,
                "control_project_bank_balance": rec.control_project_bank_balance,
                "control_mpesa_balance": rec.control_mpesa_balance,
                "notes": rec.notes,
            }
            context["report"] = report
            context["reconciliation"] = rec
        else:
            live = compute_system_control_totals(as_of_date=cfg.migration_go_live_date)
            initial = {
                "as_of_date": cfg.migration_go_live_date or timezone.localdate(),
                "control_total_shares": live["system_total_shares"],
                "control_welfare_fund": live["system_welfare_fund"],
                "control_loans_outstanding": live["system_loans_outstanding"],
                "control_fines_owed": live["system_fines_owed"],
                "control_main_bank_balance": live["system_main_bank_balance"],
                "control_project_bank_balance": live["system_project_bank_balance"],
                "control_mpesa_balance": live["system_mpesa_balance"],
            }
            context["report"] = None
            context["reconciliation"] = None
            context["live_totals"] = live
            context["member_rows_preview"] = compute_per_member_reconciliation_rows(
                as_of_date=cfg.migration_go_live_date
            )

        context["control_form"] = kwargs.get("control_form") or ReconciliationControlTotalsForm(initial=initial)
        context["adjustment_form"] = kwargs.get("adjustment_form") or ReconciliationAdjustmentForm()
        return context

    def post(self, request, *args, **kwargs):
        if not can_manage_migration(request.user):
            raise PermissionDenied("Only the Treasurer or System Admin may enter Control Totals.")
        form = ReconciliationControlTotalsForm(request.POST)
        if not form.is_valid():
            return self.render_to_response(self.get_context_data(control_form=form))

        cd = form.cleaned_data
        latest = self._get_latest_reconciliation()
        rec = save_control_totals(
            as_of_date=cd["as_of_date"],
            control_total_shares=cd["control_total_shares"],
            control_welfare_fund=cd["control_welfare_fund"],
            control_loans_outstanding=cd["control_loans_outstanding"],
            control_fines_owed=cd["control_fines_owed"],
            control_main_bank_balance=cd["control_main_bank_balance"],
            control_project_bank_balance=cd["control_project_bank_balance"],
            control_mpesa_balance=cd["control_mpesa_balance"],
            actor=request.user,
            notes=cd.get("notes", ""),
            reconciliation=latest,
            ip_address=_client_ip(request),
        )
        messages.success(
            request,
            f"Saved Control Totals ({rec.reconciliation_code}) — Current status: {rec.get_status_display()}.",
        )
        return redirect("data_migration:reconciliation")


class ReconciliationAdjustmentCreateView(MigrationManageMixin, View):
    """Create a variance explanation/adjustment proposal requiring dual Treasurer + Chairperson sign-off."""

    def post(self, request):
        rec = MigrationReconciliation.objects.order_by("-created_at", "-id").first()
        if rec is None:
            messages.error(request, "Save Control Totals before adding an adjustment.")
            return redirect("data_migration:reconciliation")
        form = ReconciliationAdjustmentForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Check the adjustment amount and explanation fields.")
            return redirect("data_migration:reconciliation")
        cd = form.cleaned_data
        try:
            adj = create_reconciliation_adjustment(
                reconciliation=rec,
                category=cd["category"],
                amount=cd["amount"],
                explanation=cd["explanation"],
                member=cd.get("member"),
                actor=request.user,
                ip_address=_client_ip(request),
            )
            messages.success(
                request,
                f"Recorded adjustment ({adj.get_category_display()}: Ksh {adj.amount:,.2f}). "
                f"Requires BOTH Treasurer and Chairperson approval to take effect.",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect("data_migration:reconciliation")


class ReconciliationAdjustmentApproveView(LoginRequiredMixin, View):
    """Approve a reconciliation adjustment as Treasurer OR Chairperson."""

    def post(self, request, pk):
        adj = get_object_or_404(ReconciliationAdjustment, pk=pk)
        try:
            approve_reconciliation_adjustment(
                adjustment=adj,
                actor=request.user,
                ip_address=_client_ip(request),
            )
            if adj.is_fully_approved:
                messages.success(
                    request,
                    f"Adjustment #{adj.pk} is now fully approved by both Treasurer and Chairperson and posted to the GL.",
                )
            else:
                messages.info(
                    request,
                    f"Your approval on adjustment #{adj.pk} was recorded. Awaiting the other officer's co-approval.",
                )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect("data_migration:reconciliation")


class FinalizeMigrationView(LoginRequiredMixin, View):
    """Finalize migration, turn off Data Migration Mode, and lock pre-go-live period read-only."""

    def post(self, request):
        if not (can_manage_users(request.user) or can_record_money(request.user)):
            raise PermissionDenied("Only the System Admin or Treasurer may finalize migration.")
        rec = MigrationReconciliation.objects.order_by("-created_at", "-id").first()
        if rec is None:
            messages.error(request, "Enter and balance Control Totals before finalizing migration.")
            return redirect("data_migration:reconciliation")
        try:
            finalize_migration(
                reconciliation=rec,
                actor=request.user,
                ip_address=_client_ip(request),
            )
            messages.success(
                request,
                f"Data Migration finalized ({rec.reconciliation_code})! Migration Mode is now OFF and "
                f"historical records on or before the Go-Live Date are locked read-only (reversals only).",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect("data_migration:reconciliation")


class ReconciliationExportView(MigrationViewMixin, View):
    """Export Reconciliation Report to Excel (?format=xlsx) or PDF (?format=pdf)."""

    def get(self, request):
        rec = MigrationReconciliation.objects.order_by("-created_at", "-id").first()
        if rec is None:
            messages.warning(request, "Save Control Totals first to export a Reconciliation Report.")
            return redirect("data_migration:reconciliation")
        fmt = (request.GET.get("format") or "xlsx").strip().lower()
        if fmt == "pdf":
            pdf_bytes = export_reconciliation_pdf(rec)
            resp = HttpResponse(pdf_bytes, content_type="application/pdf")
            resp["Content-Disposition"] = f'attachment; filename="{rec.reconciliation_code}_reconciliation.pdf"'
            return resp
        xlsx_bytes = export_reconciliation_xlsx(rec)
        resp = HttpResponse(
            xlsx_bytes,
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        resp["Content-Disposition"] = f'attachment; filename="{rec.reconciliation_code}_reconciliation.xlsx"'
        return resp


class MemberStatementConfirmationsListView(MigrationViewMixin, TemplateView):
    """Tracker showing every member's pre-go-live statement preview, confirmation status & disputes."""

    template_name = "data_migration/member_statements.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        rec = MigrationReconciliation.objects.order_by("-created_at", "-id").first()
        sync_member_statement_confirmations(rec)
        context["page_title"] = "Member Statement Previews & Confirmations"
        context["active_nav"] = "data_migration"
        context["reconciliation"] = rec
        context["can_manage"] = can_manage_migration(self.request.user)
        context["confirmations"] = MemberStatementConfirmation.objects.select_related(
            "member", "member__user", "responded_by", "resolved_by"
        ).order_by("member__member_number")
        return context


class MemberStatementPreviewView(LoginRequiredMixin, TemplateView):
    """Pre-go-live Member Statement Preview with Member 'Confirm my statement' and 'Dispute' buttons."""

    template_name = "data_migration/member_statement_preview.html"

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        self.member = get_object_or_404(Member.objects.select_related("user"), pk=kwargs["member_pk"])
        is_owner = bool(self.member.user_id and self.member.user_id == request.user.pk)
        if not (is_owner or can_view_migration(request.user)):
            raise PermissionDenied("You may only preview your own pre-go-live statement.")
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        rec = MigrationReconciliation.objects.order_by("-created_at", "-id").first()
        as_of = rec.as_of_date if rec else (get_system_settings().migration_go_live_date or timezone.localdate())
        rows = [
            r
            for r in compute_per_member_reconciliation_rows(as_of_date=as_of)
            if r["member"].pk == self.member.pk
        ]
        summary = rows[0] if rows else None
        conf = MemberStatementConfirmation.objects.filter(member=self.member).first()
        context["page_title"] = f"Pre-Go-Live Statement Preview — {self.member.full_name}"
        context["active_nav"] = "data_migration"
        context["member"] = self.member
        context["as_of_date"] = as_of
        context["summary"] = summary
        context["confirmation"] = conf
        context["is_own_member"] = bool(self.member.user_id and self.member.user_id == self.request.user.pk)
        context["can_manage"] = can_manage_migration(self.request.user)
        context["recent_ledger"] = self.member.ledger_entries.order_by("-transaction_date", "-id")[:30]
        context["active_loans"] = self.member.loans.prefetch_related("installments").all()[:10]
        return context


class MemberStatementRespondView(LoginRequiredMixin, View):
    """Member POST action to Confirm or Dispute their pre-go-live statement figures."""

    def post(self, request, member_pk):
        member = get_object_or_404(Member, pk=member_pk)
        action = request.POST.get("action") or ""
        comment = request.POST.get("comment") or ""
        try:
            conf = submit_member_statement_response(
                member=member,
                action=action,
                actor=request.user,
                comment=comment,
                ip_address=_client_ip(request),
            )
            if conf.status == StatementConfirmationStatus.CONFIRMED:
                messages.success(request, "Thank you! You have confirmed your pre-go-live statement figures.")
            else:
                messages.warning(
                    request,
                    "Your dispute has been logged and assigned to the Treasurer for review.",
                )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect("data_migration:member_statement_preview", member_pk=member.pk)


class ResolveStatementDisputeView(MigrationManageMixin, View):
    """Treasurer / System Admin POST action to resolve a member's disputed statement."""

    def post(self, request, pk):
        conf = get_object_or_404(MemberStatementConfirmation.objects.select_related("member"), pk=pk)
        note = request.POST.get("resolution_note") or ""
        try:
            resolve_member_statement_dispute(
                confirmation=conf,
                resolution_note=note,
                actor=request.user,
                ip_address=_client_ip(request),
            )
            messages.success(
                request,
                f"Marked statement dispute for {conf.member.full_name} as resolved.",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect("data_migration:member_statements")


class MigrationGuideView(MigrationViewMixin, TemplateView):
    """In-app 'How to Enter Existing Records' playbook, recommended order & interactive checklist."""

    template_name = "data_migration/guide.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "How to Enter Existing Records — Migration Guide"
        context["active_nav"] = "data_migration"
        context["templates_list"] = list(TEMPLATE_SPECS.values())
        return context

