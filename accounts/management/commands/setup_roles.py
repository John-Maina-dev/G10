"""Management command to seed all 7 constitutional role Groups and sync users."""

from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand

from accounts.models import User, UserRole
from accounts.signals import sync_user_role_group


class Command(BaseCommand):
    help = "Create Django auth Groups for all G-10 constitutional roles and sync users."

    def handle(self, *args, **options):
        created_count = 0
        for _, label in UserRole.choices:
            _, created = Group.objects.get_or_create(name=label)
            if created:
                created_count += 1

        synced_users = 0
        for user in User.objects.all():
            sync_user_role_group(user)
            synced_users += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"Roles ready ({len(UserRole.choices)} total, {created_count} newly created). "
                f"Synced {synced_users} user(s)."
            )
        )

