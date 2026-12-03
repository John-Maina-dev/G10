"""Data migration: mark existing active users ACTIVE and inactive users DEACTIVATED."""

from django.db import migrations


def backfill_existing_user_statuses(apps, schema_editor):
    User = apps.get_model("accounts", "User")
    # Existing superusers and active accounts remain ACTIVE so upgrades never lock out admins/members
    User.objects.filter(is_superuser=True).update(account_status="ACTIVE", is_active=True)
    User.objects.filter(is_active=True).update(account_status="ACTIVE")
    User.objects.filter(is_active=False, is_superuser=False).update(account_status="DEACTIVATED")


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0002_accountapprovallog_user_account_status_and_more"),
    ]

    operations = [
        migrations.RunPython(backfill_existing_user_statuses, noop_reverse),
    ]

