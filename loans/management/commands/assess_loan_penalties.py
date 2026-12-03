"""Management command to assess 5% compounded monthly late loan penalties."""

from datetime import date

from django.core.management.base import BaseCommand
from django.utils import timezone

from loans.services import assess_late_loan_penalties


class Command(BaseCommand):
    help = "Apply 5% compounded monthly late penalties to all overdue unpaid loan installments."

    def add_arguments(self, parser):
        parser.add_argument(
            "--as-of",
            type=str,
            default="",
            help="Optional ISO date (YYYY-MM-DD) to evaluate overdue installments as of.",
        )

    def handle(self, *args, **options):
        as_of_raw = (options.get("as_of") or "").strip()
        as_of = date.fromisoformat(as_of_raw) if as_of_raw else timezone.localdate()
        result = assess_late_loan_penalties(as_of_date=as_of)
        self.stdout.write(
            self.style.SUCCESS(
                f"Loan penalty assessment as of {as_of}: "
                f"{result['penalties_created']} entry(ies), "
                f"total Ksh {result['total_penalty_amount']:,.2f}."
            )
        )

