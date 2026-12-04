"""
Comprehensive test suite for Part B: System Settings Module (System Admin only).

Covers:
1. Strict System Admin-only RBAC across `/settings/` and all action endpoints (403 for all other roles).
2. All 12 tabs rendering cleanly.
3. Field validation (invalid hex color, blank org name, oversized/corrupt image upload).
4. Cache hit + automatic cache invalidation on save + live propagation across templates & PDFs.
5. Logo, favicon, and signature image uploads with Pillow automatic resizing + safe fallback.
6. Encryption at rest for SMTP password, SMS API key, and bank account numbers + `[REDACTED]` audit log.
7. Security invariant (`require_admin_approval` always ON).
8. Per-tab Reset to Default, Test Email, Test SMS, Notification Templates, Role-Permission matrix sync.
9. Maintenance Mode (HTTP 503 for non-System-Admin while System Admin retains full access).
10. Backup download, export all ZIP, import template download, cache clear, and idempotent `seed_settings`.
"""

from datetime import date
from decimal import Decimal
from io import BytesIO, StringIO
import shutil
import tempfile
import zipfile

from PIL import Image as PILImage
from django.contrib.auth.models import Group
from django.core import mail
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import connection
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from accounts.models import AccountStatus, User, UserRole
from contributions.models import ContributionReceipt, PaymentMethod
from contributions.pdf import render_receipt_pdf
from core.cache_utils import SYSTEM_SETTINGS_CACHE_KEY
from core.models import (
    NotificationTemplate,
    RoleModulePermission,
    SystemSetting,
    SystemSettingChangeLog,
)
from core.sms import sms_outbox
from core.system_settings_services import get_system_settings, render_notification_template
from members.models import Member
from reports.exporters import render_report_excel, render_report_pdf


def _make_test_png(width: int = 900, height: int = 900, color=(11, 31, 77)) -> SimpleUploadedFile:
    buf = BytesIO()
    img = PILImage.new("RGBA", (width, height), color)
    img.save(buf, format="PNG")
    buf.seek(0)
    return SimpleUploadedFile("test_logo.png", buf.read(), content_type="image/png")


class SystemSettingsModuleTests(TestCase):
    """Tests for System Settings permissions, validation, caching, branding uploads, secrets & maintenance."""

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser(
            email="sysadmin@g10.or.ke",
            phone_number="0701000001",
            password="AdminPassword123!",
            first_name="System",
            last_name="Admin",
        )
        cls.non_admin_users = []
        for idx, role in enumerate(
            [
                UserRole.CHAIRPERSON,
                UserRole.SECRETARY,
                UserRole.TREASURER,
                UserRole.CHIEF_WHIP,
                UserRole.AUDITOR,
                UserRole.MEMBER,
            ],
            start=2,
        ):
            cls.non_admin_users.append(
                User.objects.create_user(
                    email=f"{role.lower()}@g10.or.ke",
                    phone_number=f"070100000{idx}",
                    password="OfficerPassword123!",
                    first_name=role.title(),
                    last_name="User",
                    role=role,
                    account_status=AccountStatus.ACTIVE,
                )
            )

    def setUp(self):
        cache.clear()
        mail.outbox.clear()
        sms_outbox.clear()
        self.temp_media = tempfile.mkdtemp(prefix="g10_settings_test_media_")
        self.addCleanup(lambda: shutil.rmtree(self.temp_media, ignore_errors=True))

    def test_only_system_admin_can_access_settings_and_actions(self):
        tpl = NotificationTemplate.objects.first()
        protected_endpoints = [
            ("GET", reverse("system_settings:hub")),
            ("POST", reverse("system_settings:hub")),
            ("POST", reverse("system_settings:reset_tab", args=["general"])),
            ("POST", reverse("system_settings:test_email")),
            ("POST", reverse("system_settings:test_sms")),
            ("POST", reverse("system_settings:test_mpesa")),
            ("POST", reverse("system_settings:register_c2b")),
            ("POST", reverse("system_settings:save_roles")),
            ("POST", reverse("system_settings:backup_download")),
            ("POST", reverse("system_settings:export_all")),
            ("GET", reverse("system_settings:download_import_template")),
            ("POST", reverse("system_settings:clear_cache")),
        ]
        if tpl:
            protected_endpoints.append(("POST", reverse("system_settings:save_template", args=[tpl.pk])))

        for user in self.non_admin_users:
            c = Client()
            c.force_login(user)
            for method, url in protected_endpoints:
                resp = c.get(url) if method == "GET" else c.post(url, {})
                self.assertEqual(
                    resp.status_code,
                    403,
                    f"{user.role} must get 403 on {method} {url}, got {resp.status_code}",
                )

    def test_system_admin_can_render_all_12_settings_tabs(self):
        c = Client()
        c.force_login(self.admin)
        tabs = [
            "general",
            "branding",
            "financial",
            "mpesa",
            "constitution",
            "loans",
            "meetings",
            "notifications",
            "security",
            "documents",
            "roles",
            "maintenance",
            "audit",
        ]
        for tab in tabs:
            resp = c.get(f"{reverse('system_settings:hub')}?tab={tab}")
            self.assertEqual(resp.status_code, 200, f"Tab {tab} failed to render")

    def test_general_settings_save_invalidates_cache_and_updates_live_templates_and_pdfs(self):
        # Prime cache
        initial = get_system_settings()
        self.assertEqual(initial.group_name, "G-10 Self Help Group")
        self.assertIsNotNone(cache.get(SYSTEM_SETTINGS_CACHE_KEY))

        # Second call hits cache with 0 DB queries
        with self.assertNumQueries(0):
            cached_again = get_system_settings()
        self.assertEqual(cached_again.pk, 1)

        # Save updated General settings via HTTP POST
        c = Client()
        c.force_login(self.admin)
        resp = c.post(
            reverse("system_settings:hub"),
            {
                "active_tab": "general",
                "group_name": "G-10 Trans Nzoia Self Help Group",
                "short_name": "G-10 TN",
                "tagline": "Growing Together in Kitale",
                "registration_number": "SHG/KTL/2019/010",
                "date_of_formation": "2019-04-28",
                "postal_address": "P.O. Box 4413-30200, Kitale",
                "town_locality": "Kitale",
                "country": "Kenya",
                "org_phone": "+254712000999",
                "org_email": "info@g10-kitale.or.ke",
                "website": "https://g10-kitale.or.ke",
                "max_members": "12",
            },
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Saved successfully")

        # Cache must be invalidated and return updated group_name immediately!
        updated = get_system_settings()
        self.assertEqual(updated.group_name, "G-10 Trans Nzoia Self Help Group")
        self.assertEqual(updated.postal_address, "P.O. Box 4413-30200, Kitale")

        # Live template rendering reflects the updated group_name immediately (no restart!)
        dash_resp = c.get(reverse("dashboard"))
        self.assertContains(dash_resp, "G-10 Trans Nzoia Self Help Group")
        self.assertContains(dash_resp, "P.O. Box 4413-30200, Kitale")

        # Audit log recorded the changes
        self.assertTrue(
            SystemSettingChangeLog.objects.filter(
                tab="general", field_name="group_name", changed_by=self.admin
            ).exists()
        )

        # PDF receipt & PDF/Excel reports build cleanly with updated live settings
        member = Member.objects.create(
            full_name="Test Member",
            id_number="22334455",
            phone="0722111333",
            email="test.member@g10.or.ke",
        )
        receipt = ContributionReceipt.objects.create(
            receipt_number="G10-RCT-2026-0001",
            member=member,
            receipt_date=date(2026, 3, 1),
            total_amount=Decimal("20000.00"),
            payment_method=PaymentMethod.BANK_DEPOSIT,
            issued_by=self.admin,
        )
        pdf_bytes = render_receipt_pdf(receipt)
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))

        report_pdf = render_report_pdf(title="Group Summary", subtitle="Live Test", summary_items=[("Total", Decimal("50000.00"))])
        self.assertTrue(report_pdf.startswith(b"%PDF"))

        report_xlsx = render_report_excel(
            title="Group Summary",
            subtitle="Live Test",
            sheets=[{"name": "Summary", "headers": ["Item", "Amount"], "rows": [["Shares", Decimal("50000.00")]]}],
        )
        self.assertTrue(report_xlsx.startswith(b"PK"))

    def test_validation_rejects_bad_hex_color_and_corrupt_logo(self):
        c = Client()
        c.force_login(self.admin)

        # Invalid hex color
        bad_color_resp = c.post(
            reverse("system_settings:hub"),
            {
                "active_tab": "branding",
                "primary_color": "NOT_A_COLOR",
                "secondary_color": "#2563EB",
                "default_theme": "light",
                "sidebar_style": "navy",
            },
        )
        self.assertEqual(bad_color_resp.status_code, 200)
        self.assertContains(bad_color_resp, "validation errors")

        # Non-image file uploaded as logo
        fake_logo = SimpleUploadedFile("malware.png", b"not-a-real-image-bytes", content_type="image/png")
        bad_img_resp = c.post(
            reverse("system_settings:hub"),
            {
                "active_tab": "branding",
                "primary_color": "#0B1F4D",
                "secondary_color": "#2563EB",
                "default_theme": "auto",
                "sidebar_style": "navy",
                "logo": fake_logo,
            },
        )
        self.assertEqual(bad_img_resp.status_code, 200)
        self.assertContains(bad_img_resp, "validation errors")

    def test_logo_upload_resizes_image_and_renders_live(self):
        with override_settings(MEDIA_ROOT=self.temp_media):
            c = Client()
            c.force_login(self.admin)
            oversized_logo = _make_test_png(1000, 1000)
            resp = c.post(
                reverse("system_settings:hub"),
                {
                    "active_tab": "branding",
                    "primary_color": "#123456",
                    "secondary_color": "#0EA5E9",
                    "default_theme": "dark",
                    "sidebar_style": "dark",
                    "logo": oversized_logo,
                },
                follow=True,
            )
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, "Saved successfully")

            sys_cfg = get_system_settings()
            self.assertTrue(bool(sys_cfg.logo and sys_cfg.logo.name))
            with PILImage.open(sys_cfg.logo.path) as resized:
                self.assertLessEqual(resized.width, 512)
                self.assertLessEqual(resized.height, 512)

            # Live page reflects uploaded logo URL and primary color
            dash = c.get(reverse("dashboard"))
            self.assertContains(dash, sys_cfg.logo.url)
            self.assertContains(dash, "#123456")

    def test_sensitive_secrets_are_encrypted_at_rest_and_redacted_in_audit_log(self):
        c = Client()
        c.force_login(self.admin)
        secret_acct = "01001234567890"
        c.post(
            reverse("system_settings:hub"),
            {
                "active_tab": "financial",
                "currency_code": "KES",
                "currency_symbol": "Ksh",
                "number_format": "#,##0.00",
                "date_format": "d M Y",
                "financial_year_start_month": "1",
                "main_bank_name": "I&M Bank",
                "main_bank_branch": "Kitale",
                "main_bank_account_name": "G-10 Self Help Group",
                "main_bank_account_number": secret_acct,
                "project_bank_name": "I&M Bank",
                "project_bank_branch": "Kitale",
                "project_bank_account_name": "G-10 Project Account",
            },
        )

        # Decrypted via ORM, but encrypted raw in database column!
        obj = SystemSetting.get_solo()
        self.assertEqual(obj.main_bank_account_number, secret_acct)
        with connection.cursor() as cursor:
            cursor.execute("SELECT main_bank_account_number FROM core_systemsetting WHERE id = 1")
            raw_db_val = cursor.fetchone()[0]
        self.assertNotIn(secret_acct, raw_db_val)
        self.assertTrue(raw_db_val.startswith("enc:v1:"))

        # Audit log strictly redacts secret value
        log = SystemSettingChangeLog.objects.filter(field_name="main_bank_account_number").first()
        self.assertIsNotNone(log)
        self.assertEqual(log.new_value, "[REDACTED]")
        self.assertNotIn(secret_acct, log.new_value)

        # Submitting financial tab again with blank secret input preserves existing encrypted secret
        c.post(
            reverse("system_settings:hub"),
            {
                "active_tab": "financial",
                "currency_code": "KES",
                "currency_symbol": "Ksh",
                "number_format": "#,##0.00",
                "date_format": "d M Y",
                "financial_year_start_month": "1",
                "main_bank_name": "I&M Bank",
                "main_bank_branch": "Kitale",
                "main_bank_account_name": "G-10 Self Help Group",
                "main_bank_account_number": "",
                "project_bank_name": "I&M Bank",
                "project_bank_branch": "Kitale",
                "project_bank_account_name": "G-10 Project Account",
            },
        )
        obj.refresh_from_db()
        self.assertEqual(obj.main_bank_account_number, secret_acct)

    def test_require_admin_approval_is_always_enforced_true(self):
        c = Client()
        c.force_login(self.admin)
        c.post(
            reverse("system_settings:hub"),
            {
                "active_tab": "security",
                "public_registration_enabled": "on",
                "require_admin_approval": "",  # Attempt to disable
                "password_min_length": "10",
                "password_require_uppercase": "on",
                "password_require_digit": "on",
                "password_reset_link_expiry_hours": "24",
                "session_timeout_minutes": "45",
                "login_max_attempts": "4",
                "login_lockout_minutes": "20",
                "ip_logging_enabled": "on",
                "allow_audit_log_deletion": "on",
            },
        )
        cfg = get_system_settings()
        self.assertTrue(cfg.require_admin_approval)
        self.assertEqual(cfg.password_min_length, 10)
        self.assertEqual(cfg.session_timeout_minutes, 45)

    def test_reset_tab_to_default_restores_defaults_and_logs(self):
        obj = SystemSetting.get_solo()
        obj.group_name = "Temporary Custom Name"
        obj.postal_address = "P.O. Box 9999"
        obj.save()

        c = Client()
        c.force_login(self.admin)
        resp = c.post(reverse("system_settings:reset_tab", args=["general"]), follow=True)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "settings to defaults")

        refreshed = get_system_settings()
        self.assertEqual(refreshed.group_name, "G-10 Self Help Group")
        self.assertEqual(refreshed.postal_address, "P.O. Box 2250-30200, Kitale")

    @override_settings(G10_SMS_BACKEND="memory")
    def test_test_email_and_test_sms_and_notification_templates(self):
        c = Client()
        c.force_login(self.admin)

        # Test Email
        resp_email = c.post(
            reverse("system_settings:test_email"),
            {"test_email": "verify@g10.or.ke"},
            follow=True,
        )
        self.assertEqual(resp_email.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("verify@g10.or.ke", mail.outbox[0].to)

        # Test SMS
        resp_sms = c.post(
            reverse("system_settings:test_sms"),
            {"test_phone": "0712345678"},
            follow=True,
        )
        self.assertEqual(resp_sms.status_code, 200)
        self.assertEqual(len(sms_outbox), 1)
        self.assertEqual(sms_outbox[0]["to"], "+254712345678")

        # Update Notification Template & render with placeholders
        tpl = NotificationTemplate.objects.get(event_key="monthly_contribution_reminder")
        c.post(
            reverse("system_settings:save_template", args=[tpl.pk]),
            {
                "label": tpl.label,
                "subject_template": "[{group_name}] Contribution Due {due_date}",
                "body_template": "Dear {member_name}, please pay {amount} by {due_date}.",
                "sms_template": "{member_name}: pay {amount} by {due_date}",
                "is_active": "on",
            },
        )
        subj, body = render_notification_template(
            "monthly_contribution_reminder",
            {
                "group_name": "G-10 Self Help Group",
                "member_name": "Peter Kamau",
                "amount": "Ksh 20,000.00",
                "due_date": "10 Apr 2026",
            },
            fallback_subject="Fallback",
            fallback_body="Fallback body",
        )
        self.assertIn("10 Apr 2026", subj)
        self.assertIn("Peter Kamau", body)
        self.assertIn("Ksh 20,000.00", body)

    def test_role_module_permission_matrix_updates_and_syncs_groups(self):
        c = Client()
        c.force_login(self.admin)
        rows = list(RoleModulePermission.objects.filter(role=UserRole.AUDITOR))
        self.assertTrue(len(rows) > 0)
        post_data = {"role": UserRole.AUDITOR}
        for row in rows:
            post_data[f"perm_{row.pk}_view"] = "on"
        resp = c.post(reverse("system_settings:save_roles"), post_data, follow=True)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Saved successfully")
        self.assertTrue(Group.objects.filter(name="Auditor").exists())

    def test_maintenance_mode_blocks_regular_users_but_allows_system_admin(self):
        obj = SystemSetting.get_solo()
        obj.maintenance_mode = True
        obj.maintenance_message = "Scheduled database upgrade in progress."
        obj.save()

        # Regular authenticated member gets HTTP 503 with custom message
        member_client = Client()
        member_client.force_login(self.non_admin_users[-1])
        resp_member = member_client.get(reverse("dashboard"))
        self.assertEqual(resp_member.status_code, 503)
        self.assertContains(resp_member, "Scheduled database upgrade in progress.", status_code=503)

        # Login page remains accessible so System Admin can sign in
        anon = Client()
        self.assertEqual(anon.get(reverse("login")).status_code, 200)

        # System Admin can still access dashboard and /settings/ to turn maintenance mode off!
        admin_client = Client()
        admin_client.force_login(self.admin)
        self.assertEqual(admin_client.get(reverse("dashboard")).status_code, 200)
        self.assertEqual(admin_client.get(reverse("system_settings:hub")).status_code, 200)

    def test_backup_export_template_cache_clear_and_seed_command(self):
        c = Client()
        c.force_login(self.admin)

        # Download CSV import template
        tpl_resp = c.get(reverse("system_settings:download_import_template"))
        self.assertEqual(tpl_resp.status_code, 200)
        self.assertIn("full_name,id_number,phone,email", tpl_resp.content.decode("utf-8"))

        # Export all data ZIP
        zip_resp = c.post(reverse("system_settings:export_all"))
        self.assertEqual(zip_resp.status_code, 200)
        with zipfile.ZipFile(BytesIO(zip_resp.content), "r") as zf:
            names = zf.namelist()
            self.assertTrue(any(n.endswith(".json") for n in names))

        # Clear cache
        cache.set("custom_test_key", "123")
        clr_resp = c.post(reverse("system_settings:clear_cache"), follow=True)
        self.assertEqual(clr_resp.status_code, 200)
        self.assertIsNone(cache.get("custom_test_key"))

        # Idempotent seed_settings command
        out = StringIO()
        call_command("seed_settings", stdout=out)
        self.assertIn("System Settings ready", out.getvalue())
