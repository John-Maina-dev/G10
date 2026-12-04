"""
cPanel cron management command: query Safaricom Daraja STK Push Query API for pending
M-Pesa transactions whose callback never arrived, and mark stale ones TIMEOUT.

Recommended cPanel cron schedule (every 5 minutes):
    */5 * * * * /path/to/venv/bin/python /path/to/G10/manage.py check_pending_mpesa
"""

from django.core.management.base import BaseCommand

from mpesa.services import check_all_pending_mpesa_transactions


class Command(BaseCommand):
    help = "Poll Daraja STK Push Query API for pending M-Pesa transactions and time out stale ones."

    def handle(self, *args, **options):
        stats = check_all_pending_mpesa_transactions()
        self.stdout.write(
            self.style.SUCCESS(
                f"Checked {stats['checked']} pending M-Pesa transaction(s): "
                f"succeeded={stats['succeeded']}, failed/cancelled={stats['failed_or_cancelled']}, "
                f"timed_out={stats['timed_out']}, still_pending={stats['still_pending']}."
            )
        )

