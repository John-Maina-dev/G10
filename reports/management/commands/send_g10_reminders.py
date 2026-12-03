"""Management command to dispatch G-10 constitutional reminders (contributions, loans, meetings & AGM deadline)."""

from datetime import date

from django.core.management.base import BaseCommand

from reports.reminders import run_all_constitutional_reminders


class Command(BaseCommand):
    help = (
        "Dispatch idempotent G-10 reminders (In-App + Email + SMS-ready) for monthly contributions, "
        "loan installments, upcoming meetings, and the AGM 30-day advance notice deadline."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--date",
            dest="as_of_date",
            default="",
            help="Optional ISO date (YYYY-MM-DD) for backtesting or scheduled runs.",
        )
        parser.add_argument(
            "--no-sms",
            action="store_true",
            help="Disable SMS-ready dispatch for this run.",
        )

    def handle(self, *args, **options):
        raw_date = (options.get("as_of_date") or "").strip()
        target_date = date.fromisoformat(raw_date) if raw_date else None
        result = run_all_constitutional_reminders(
            as_of_date=target_date,
            send_email=True,
            send_sms=not bool(options.get("no_sms")),
        )
        self.stdout.write(
            self.style.SUCCESS(
                f"Dispatched {result['total_sent']} reminder(s): "
                f"Contributions={result['monthly_contributions']}, "
                f"Loan Installments={result['loan_installments']}, "
                f"Meetings={result['upcoming_meetings']}, "
                f"AGM Notice Deadline={result['agm_notice_deadline']}."
            )
        )

