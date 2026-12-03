"""Management command to seed all default G-10 constitutional settings."""

from django.core.management.base import BaseCommand

from core.services import seed_constitution_settings


class Command(BaseCommand):
    help = "Seed default G-10 constitutional settings without overwriting amended values."

    def handle(self, *args, **options):
        created, total = seed_constitution_settings()
        self.stdout.write(
            self.style.SUCCESS(
                f"Constitution settings ready ({total} total, {created} newly seeded)."
            )
        )

