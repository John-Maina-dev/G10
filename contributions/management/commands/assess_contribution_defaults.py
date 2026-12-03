"""Management command to assess month-end default penalties and 3-month missed flags."""

from datetime import date

from django.core.management.base import BaseCommand
from django.utils import timezone

from contributions.services import process_month_end_defaults


class Command(BaseCommand):
    help = (
        "Apply constitutional monthly share default penalties after month end "
        "and raise automatic 3-month missed membership flags."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--as-of",
            type=str,
            default="",
            help="Optional ISO date (YYYY-MM-DD) to evaluate defaults as of.",
        )

    def handle(self, *args, **options):
        as_of_raw = (options.get("as_of") or "").strip()
        as_of = date.fromisoformat(as_of_raw) if as_of_raw else timezone.localdate()
        result = process_month_end_defaults(as_of_date=as_of)
        self.stdout.write(
            self.style.SUCCESS(
                f"Default check as of {as_of}: "
                f"{result['penalties_applied']} penalty(ies) applied, "
                f"{result['welfare_marked_overdue']} welfare overdue, "
                f"{result['active_default_flags']} active 3-month flag(s)."
            )
        )

