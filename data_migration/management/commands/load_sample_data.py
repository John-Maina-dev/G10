"""
Management command `load_sample_data` seeding a small, realistic G-10 fake dataset
for testing the Existing Records / Data Migration workflow, reconciliation, and reports.

Usage:
    python manage.py load_sample_data
    python manage.py load_sample_data --go-live-date 2025-12-31
"""

import csv
from datetime import date
from io import StringIO

from django.core.management.base import BaseCommand

from accounts.models import AccountStatus, User, UserRole
from core.system_settings_models import SystemSetting
from data_migration.importers import execute_migration_import
from data_migration.models import MigrationDataType
from data_migration.reconciliation import save_control_totals
from members.models import Member


def _csv_bytes(headers: list[str], rows: list[list]) -> bytes:
    buf = StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    writer.writerows(rows)
    return buf.getvalue().encode("utf-8")


class Command(BaseCommand):
    help = "Load a small realistic fake G-10 migration dataset (members, opening balances, contributions, legacy loan, fines, meeting) for safe testing."

    def add_arguments(self, parser):
        parser.add_argument(
            "--go-live-date",
            default="2025-12-31",
            help="Cut-over / Go-Live date in YYYY-MM-DD format (default: 2025-12-31).",
        )

    def handle(self, *args, **options):
        go_live = date.fromisoformat(options["go_live_date"])

        # Ensure an active System Admin actor exists
        actor = (
            User.objects.filter(
                account_status=AccountStatus.ACTIVE,
                role=UserRole.SYSTEM_ADMIN,
            ).first()
            or User.objects.filter(is_superuser=True).first()
        )
        if actor is None:
            actor = User.objects.create_superuser(
                email="sample.admin@g10kitale.org",
                phone_number="+254799000001",
                password="SampleAdmin!2026",
                first_name="Sample",
                last_name="Admin",
            )

        # Turn on Data Migration Mode safely while seeding sample records
        cfg = SystemSetting.get_solo()
        prev_mode = cfg.data_migration_mode
        cfg.data_migration_mode = True
        cfg.migration_go_live_date = go_live
        cfg.save(update_fields=["data_migration_mode", "migration_go_live_date"])

        if Member.objects.filter(member_number="G10-S01").exists():
            self.stdout.write(
                self.style.WARNING(
                    "Sample dataset (G10-S01..G10-S03) already exists — skipping duplicate seed."
                )
            )
            return

        datasets = [
            (
                MigrationDataType.MEMBERS,
                "sample_01_members.csv",
                _csv_bytes(
                    ["member_number", "full_name", "id_number", "phone", "email", "membership_type", "date_joined", "status"],
                    [
                        ["G10-S01", "Samuel Kiprop Sample", "91000001", "0791000001", "samuel.sample@g10.test", "FOUNDING", "2019-04-28", "ACTIVE"],
                        ["G10-S02", "Beatrice Nekesa Sample", "91000002", "0791000002", "beatrice.sample@g10.test", "FOUNDING", "2019-04-28", "ACTIVE"],
                        ["G10-S03", "Daniel Wafula Sample", "91000003", "0791000003", "daniel.sample@g10.test", "JOINING", "2023-06-01", "ACTIVE"],
                    ],
                ),
            ),
            (
                MigrationDataType.NEXT_OF_KIN,
                "sample_02_nok.csv",
                _csv_bytes(
                    ["member_number", "full_name", "relationship", "phone", "id_number", "allocation_percentage", "is_primary", "is_trustee"],
                    [
                        ["G10-S01", "Ruth Kiprop", "SPOUSE", "0791000101", "91000101", "100.00", "YES", "NO"],
                        ["G10-S02", "Peter Nekesa", "SPOUSE", "0791000102", "91000102", "100.00", "YES", "YES"],
                    ],
                ),
            ),
            (
                MigrationDataType.ACCOUNT_OPENING_BALANCES,
                "sample_03_account_balances.csv",
                _csv_bytes(
                    ["account_type", "as_of_date", "balance", "reference", "notes"],
                    [
                        ["MAIN_BANK", go_live.isoformat(), "1250000.00", "IM-SAMPLE-2025", "Sample I&M Bank opening balance"],
                        ["MPESA_CLEARING", go_live.isoformat(), "45000.00", "MPESA-SAMPLE-2025", "Sample M-Pesa opening balance"],
                    ],
                ),
            ),
            (
                MigrationDataType.OPENING_BALANCES,
                "sample_04_opening_balances.csv",
                _csv_bytes(
                    ["member_number", "as_of_date", "shares_balance", "welfare_balance", "fines_owed", "notes"],
                    [
                        ["G10-S01", go_live.isoformat(), "500000.00", "36000.00", "0.00", "Sample 2025 closing balance"],
                        ["G10-S02", go_live.isoformat(), "500000.00", "36000.00", "500.00", "Sample 2025 closing balance + 1 lateness fine"],
                        ["G10-S03", go_live.isoformat(), "300000.00", "18000.00", "0.00", "Sample 2025 closing balance"],
                    ],
                ),
            ),
            (
                MigrationDataType.LOANS,
                "sample_05_loans.csv",
                _csv_bytes(
                    [
                        "loan_number", "member_number", "loan_type", "amount", "rate_pct",
                        "term_months", "start_date", "processing_fee", "status", "collateral_note",
                        "interest_method", "legacy_terms", "legacy_installment_amount",
                        "opening_balance_only", "opening_principal", "opening_interest",
                        "opening_penalty", "next_due_date", "remaining_installments",
                    ],
                    [
                        [
                            "G10-LN-S-001", "G10-S01", "LONG_TERM_SECURED", "300000.00", "12.00",
                            "24", "2025-07-01", "1500.00", "ACTIVE", "Sample Vehicle Logbook KDA 001A",
                            "REDUCING_BALANCE_EQUAL_PRINCIPAL", "YES", "15000.00",
                            "YES", "180000.00", "18000.00", "0.00", "2026-01-31", "12",
                        ],
                    ],
                ),
            ),
            (
                MigrationDataType.MEETINGS,
                "sample_06_meetings.csv",
                _csv_bytes(
                    ["meeting_date", "meeting_type", "title", "venue", "minutes_summary", "member_number", "attendance_status", "apology_reason"],
                    [
                        ["2025-11-23", "AGM", "Sample 2025 Annual General Meeting", "Kitale", "Approved 2025 accounts and go-live cut-over.", "G10-S01", "PRESENT_ON_TIME", ""],
                        ["2025-11-23", "AGM", "Sample 2025 Annual General Meeting", "Kitale", "Approved 2025 accounts and go-live cut-over.", "G10-S02", "LATE", ""],
                    ],
                ),
            ),
            (
                MigrationDataType.OFFICE_BEARERS,
                "sample_07_office_bearers.csv",
                _csv_bytes(
                    ["office", "member_number", "start_date", "end_date", "term_status", "notes"],
                    [
                        ["CHAIRPERSON", "G10-S01", "2025-01-01", "2026-12-31", "ACTIVE", "Sample Chairperson term"],
                        ["TREASURER", "G10-S02", "2025-01-01", "2026-12-31", "ACTIVE", "Sample Treasurer term"],
                    ],
                ),
            ),
        ]

        created_batches = []
        for dtype, fname, payload in datasets:
            batch, val = execute_migration_import(
                data_type=dtype,
                file_bytes=payload,
                filename=fname,
                actor=actor,
                dry_run=False,
                notes="Seeded by load_sample_data",
            )
            if not val.is_valid:
                self.stderr.write(self.style.ERROR(f"Failed seeding {dtype}: {val.errors}"))
                continue
            created_batches.append(f"{batch.batch_code} ({dtype}: {batch.rows_created} rows)")

        # Seed matching Control Totals so Reconciliation starts ready to inspect
        from data_migration.reconciliation import compute_system_control_totals

        live = compute_system_control_totals(as_of_date=go_live)
        save_control_totals(
            as_of_date=go_live,
            control_total_shares=live["system_total_shares"],
            control_welfare_fund=live["system_welfare_fund"],
            control_loans_outstanding=live["system_loans_outstanding"],
            control_fines_owed=live["system_fines_owed"],
            control_main_bank_balance=live["system_main_bank_balance"],
            control_project_bank_balance=live["system_project_bank_balance"],
            control_mpesa_balance=live["system_mpesa_balance"],
            actor=actor,
            notes="Sample Control Totals seeded by load_sample_data",
        )

        # Keep Data Migration Mode ON if requested/previously off so tester can preview & finalize
        self.stdout.write(
            self.style.SUCCESS(
                f"Loaded G-10 sample migration dataset ({len(created_batches)} batches, Go-Live Date: {go_live}):\n  - "
                + "\n  - ".join(created_batches)
            )
        )

