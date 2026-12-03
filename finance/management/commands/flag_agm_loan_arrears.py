"""Management command to scan & flag >6-month loan arrears for AGM share deduction."""

from datetime import date

from django.core.management.base import BaseCommand
from django.utils import timezone

from finance.services import scan_and_flag_agm_loan_arrears


class Command(BaseCommand):
    help = "Flag loans exceeding 6 months in arrears for AGM deduction from member shares."

    def add_arguments(self, parser):
        parser.add_argument("--as-of", type=str, default="")

    def handle(self, *args, **options):
        raw = (options.get("as_of") or "").strip()
        as_of = date.fromisoformat(raw) if raw else timezone.localdate()
        res = scan_and_flag_agm_loan_arrears(as_of_date=as_of)
        self.stdout.write(
            self.style.SUCCESS(
                f"AGM Arrears Scan ({as_of}): {res['flagged_new']} newly flagged, "
                f"{res['flagged_updated']} updated, {res['resolved_count']} resolved."
            )
        )

