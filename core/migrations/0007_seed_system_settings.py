"""Data migration: seed singleton SystemSetting (pk=1), notification templates, and role permission matrix."""

from django.db import migrations


def seed_initial_system_settings(apps, schema_editor):
    SystemSetting = apps.get_model("core", "SystemSetting")
    NotificationTemplate = apps.get_model("core", "NotificationTemplate")
    RoleModulePermission = apps.get_model("core", "RoleModulePermission")

    SystemSetting.objects.get_or_create(pk=1)

    from core.system_settings_services import (
        DEFAULT_NOTIFICATION_TEMPLATES,
        DEFAULT_ROLE_MODULE_PERMISSIONS,
    )

    for tpl in DEFAULT_NOTIFICATION_TEMPLATES:
        NotificationTemplate.objects.get_or_create(
            event_key=tpl["event_key"],
            defaults={
                "label": tpl["label"],
                "subject_template": tpl["subject_template"],
                "body_template": tpl["body_template"],
                "sms_template": tpl["sms_template"],
                "available_placeholders": tpl["available_placeholders"],
                "is_active": True,
            },
        )

    for role_code, modules in DEFAULT_ROLE_MODULE_PERMISSIONS.items():
        for module_key, (can_view, can_add, can_edit, can_approve, can_delete) in modules.items():
            RoleModulePermission.objects.get_or_create(
                role=role_code,
                module_key=module_key,
                defaults={
                    "can_view": can_view,
                    "can_add": can_add,
                    "can_edit": can_edit,
                    "can_approve": can_approve,
                    "can_delete": can_delete,
                },
            )


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0006_notificationtemplate_rolemodulepermission_and_more"),
    ]

    operations = [
        migrations.RunPython(seed_initial_system_settings, noop_reverse),
    ]
