"""
cPanel-cron-friendly management command to calculate & generate the Annual Dividend Schedule.

Runs heavy AGM >6-month arrears scanning, annual pool calculation (loan interest + penalties),
and member-by-member share-weighted allocation outside web requests.

Example cPanel Cron (1 Nov at 02:00 EAT):
    0 2 1 11 * /home/CPANEL_USER/virtualenv/g10/3.12/bin/python /home/CPANEL_USER/g10/manage.py generate_annual_dividends --settings=g10_system.settings_prod
"""

from datetime import date

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from accounts.models import User, UserRole
from finance.dividends import compute_annual_dividend_pool, generate_annual_dividend_schedule
from finance.models import DividendCycle, DividendCycleStatus


class Command(BaseCommand):
    help = (
        "Compute the annual dividend pool (penalties + loan interest) and generate a DRAFT "
        "Annual Dividend Schedule for AGM approval (safe for cPanel cron execution)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--year",
            type=int,
            default=timezone.localdate().year,
            help="Financial year to compute dividends for (defaults to current year).",
        )
        parser.add_argument(
            "--as-of",
            dest="as_of",
            default=None,
            help="Optional cutoff date YYYY-MM-DD (defaults to today in Africa/Nairobi).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Preview the annual dividend pool totals without creating a database schedule.",
        )

    def handle(self, *args, **options):
        year = options["year"]
        raw_as_of = options.get("as_of")
        as_of = date.fromisoformat(raw_as_of) if raw_as_of else timezone.localdate()

        pool = compute_annual_dividend_pool(year, as_of_date=as_of)
        self.stdout.write(
            f"FY {year} Dividend Pool (as of {pool['as_of_date']}): "
            f"Loan Interest=Ksh {pool['loan_interest_pool']:,.2f} | "
            f"Penalties=Ksh {pool['total_penalties_pool']:,.2f} | "
            f"Total Pool=Ksh {pool['total_dividend_pool']:,.2f}"
        )

        if options["dry_run"]:
            self.stdout.write(self.style.WARNING("[DRY-RUN] No DividendCycle created."))
            return

        existing = (
            DividendCycle.objects.filter(financial_year=year)
            .exclude(status=DividendCycleStatus.CANCELLED)
            .first()
        )
        if existing is not None:
            self.stdout.write(
                self.style.WARNING(
                    f"Active dividend cycle {existing.cycle_code} already exists for FY {year} "
                    f"(status={existing.get_status_display()}). Skipping creation."
                )
            )
            return

        officer = (
            User.objects.filter(
                role__in=[UserRole.TREASURER, UserRole.CHAIRPERSON, UserRole.SECRETARY],
                is_active=True,
            )
            .order_by("id")
            .first()
        )
        if officer is None:
            raise CommandError(
                "No active Treasurer, Chairperson, or Secretary account found to attribute the draft schedule."
            )

        try:
            cycle = generate_annual_dividend_schedule(
                financial_year=year,
                generated_by=officer,
                as_of_date=as_of,
            )
        except ValidationError as exc:
            self.stdout.write(self.style.WARNING(f"Skipped FY {year}: {'; '.join(exc.messages)}"))
            return

        self.stdout.write(
            self.style.SUCCESS(
                f"Generated DRAFT schedule {cycle.cycle_code} for FY {year}: "
                f"Pool=Ksh {cycle.total_dividend_pool:,.2f} | "
                f"Loan Offsets=Ksh {cycle.total_loan_arrears_offset:,.2f} | "
                f"Share Offsets=Ksh {cycle.total_share_arrears_offset:,.2f} | "
                f"Net Payout=Ksh {cycle.total_net_payout:,.2f}"
            )
        )

