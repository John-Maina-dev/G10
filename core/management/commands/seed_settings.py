"""Management command to seed G-10 System Settings, Constitution Rules, Templates & Role Permissions."""

from django.core.management.base import BaseCommand

from core.system_settings_services import seed_all_system_settings


class Command(BaseCommand):
    help = (
        "Idempotently seed SystemSetting defaults from the G-10 Constitution, "
        "all 50 ConstitutionSetting rules, NotificationTemplates, and RoleModulePermissions."
    )

    def handle(self, *args, **options):
        res = seed_all_system_settings()
        self.stdout.write(
            self.style.SUCCESS(
                f"System Settings ready (pk={res['system_setting_pk']}) | "
                f"Constitution rules: +{res['constitution_created']} ({res['constitution_total']} total) | "
                f"Notification templates: +{res['templates_created']} | "
                f"Role-module permissions: +{res['role_permissions_created']}."
            )
        )

