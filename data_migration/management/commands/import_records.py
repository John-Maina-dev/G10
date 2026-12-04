"""
Management command `import_records` for large Excel/CSV existing-records migration files on cPanel CLI.

Usage:
    python manage.py import_records members path/to/members.xlsx --dry-run
    python manage.py import_records monthly_contributions path/to/contribs.csv --chunk-size 200 --user admin@g10.or.ke
"""

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from accounts.models import AccountStatus, User, UserRole
from data_migration.importers import execute_migration_import
from data_migration.models import MigrationDataType


class Command(BaseCommand):
    help = "Validate and atomically import large Excel/CSV historical records in memory-safe chunks."

    def add_arguments(self, parser):
        parser.add_argument(
            "data_type",
            choices=list(MigrationDataType.values),
            help="Target migration data type.",
        )
        parser.add_argument(
            "file_path",
            help="Path to the .xlsx or .csv file to import.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Validate and preview rows without saving anything to the database.",
        )
        parser.add_argument(
            "--chunk-size",
            type=int,
            default=200,
            help="Rows processed per chunk inside the transaction (default: 200).",
        )
        parser.add_argument(
            "--user",
            dest="user_email",
            default="",
            help="Email of the System Admin or Treasurer attributed to this import batch.",
        )
        parser.add_argument(
            "--notes",
            default="",
            help="Optional batch notes recorded in the ImportBatch & AuditLog.",
        )

    def handle(self, *args, **options):
        data_type = options["data_type"]
        file_path = Path(options["file_path"])
        if not file_path.exists() or not file_path.is_file():
            raise CommandError(f"File not found: {file_path}")

        email = (options.get("user_email") or "").strip().lower()
        if email:
            actor = User.objects.filter(email=email).first()
            if actor is None:
                raise CommandError(f"User '{email}' not found.")
        else:
            actor = (
                User.objects.filter(
                    account_status=AccountStatus.ACTIVE,
                    role__in=[UserRole.SYSTEM_ADMIN, UserRole.TREASURER],
                )
                .order_by("-is_superuser", "id")
                .first()
            )
            if actor is None:
                raise CommandError(
                    "No active System Admin or Treasurer user found. Pass --user <email>."
                )

        file_bytes = file_path.read_bytes()
        try:
            batch, validation = execute_migration_import(
                data_type=data_type,
                file_bytes=file_bytes,
                filename=file_path.name,
                actor=actor,
                dry_run=bool(options["dry_run"]),
                chunk_size=int(options["chunk_size"] or 200),
                notes=options.get("notes") or f"CLI import_records ({file_path.name})",
            )
        except Exception as exc:
            raise CommandError(str(exc)) from exc

        if not validation.is_valid:
            self.stderr.write(
                self.style.ERROR(
                    f"[{batch.batch_code}] Validation FAILED ({len(validation.errors)} error(s) across {validation.rows_rejected} row(s)):"
                )
            )
            for err in validation.errors[:25]:
                self.stderr.write(
                    f"  Row {err['row']} | {err['column']}='{err['value']}' -> {err['reason']}"
                )
            if len(validation.errors) > 25:
                self.stderr.write(f"  ... and {len(validation.errors) - 25} more error(s).")
            raise CommandError("Import aborted due to validation errors.")

        if options["dry_run"]:
            self.stdout.write(
                self.style.SUCCESS(
                    f"[DRY-RUN | {batch.batch_code}] Validated {validation.rows_valid}/{validation.total_rows} row(s) "
                    f"for '{data_type}'. Total monetary preview: Ksh {validation.preview_summary.get('total_monetary', '0.00')}."
                )
            )
            return

        self.stdout.write(
            self.style.SUCCESS(
                f"[IMPORTED | {batch.batch_code}] Created {batch.rows_created} row(s) "
                f"({batch.total_created_objects} database object(s)) for '{data_type}'."
            )
        )

