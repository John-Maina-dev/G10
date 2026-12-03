"""Management command to idempotently seed the G-10 Chart of Accounts."""

from django.core.management.base import BaseCommand

from finance.accounting import seed_chart_of_accounts


class Command(BaseCommand):
    help = "Seed the default G-10 Chart of Accounts (I&M Bank Kitale, Project Account, Welfare, Loans, Income & Expenses)."

    def handle(self, *args, **options):
        created, total = seed_chart_of_accounts()
        self.stdout.write(
            self.style.SUCCESS(
                f"Chart of Accounts ready: {created} account(s) created ({total} total canonical accounts)."
            )
        )

