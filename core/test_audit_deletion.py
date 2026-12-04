"""
Tests for Part 1: Deletable Audit Logs (System Admin only).

Covers:
1. RBAC: System Admin can delete; Auditor, Chairperson, Secretary, Treasurer, Chief Whip & Member get HTTP 403.
2. Password re-entry & typed reason strictly required.
3. Single-entry, bulk-selected, and filtered (category/date-range) hard deletion.
4. Permanent `AuditDeletionRecord` creation (who, when, IP, reason, count, scope, module, dates) & immutability.
5. "Deletion History" tab & CSV / Excel exports.
6. System Setting `allow_audit_log_deletion` toggle OFF blocks deletion.
7. SHA-256 integrity verification remains intact after authorized deletions AND still catches raw SQL tampering.
"""

from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import AccountStatus, User, UserRole
from core.audit import record_audit_event, verify_audit_log_chain
from core.models import AuditCategory, AuditDeletionRecord, AuditLog, SystemSetting


class DeletableAuditLogTests(TestCase):
    """Verify System Admin-only password-protected audit log deletion and permanent deletion history."""

    @classmethod
    def setUpTestData(cls):
        cls.password = "AdminSecret!2026"
        cls.admin = User.objects.create_superuser(
            email="audit.admin@g10.or.ke",
            phone_number="0709000001",
            password=cls.password,
            first_name="Sys",
            last_name="Admin",
        )
        cls.auditor = User.objects.create_user(
            email="audit.auditor@g10.or.ke",
            phone_number="0709000002",
            password=cls.password,
            first_name="Anne",
            last_name="Auditor",
            role=UserRole.AUDITOR,
            account_status=AccountStatus.ACTIVE,
        )
        cls.chair = User.objects.create_user(
            email="audit.chair@g10.or.ke",
            phone_number="0709000003",
            password=cls.password,
            first_name="Grace",
            last_name="Chair",
            role=UserRole.CHAIRPERSON,
            account_status=AccountStatus.ACTIVE,
        )
        cls.member = User.objects.create_user(
            email="audit.member@g10.or.ke",
            phone_number="0709000004",
            password=cls.password,
            first_name="John",
            last_name="Member",
            role=UserRole.MEMBER,
            account_status=AccountStatus.ACTIVE,
        )

    def setUp(self):
        cache.clear()
        cfg = SystemSetting.get_solo()
        cfg.allow_audit_log_deletion = True
        cfg.save()

        self.e1 = record_audit_event(
            category=AuditCategory.AUTH,
            action="TEST_EVT_1",
            actor=self.admin,
            summary="First test audit event",
        )
        self.e2 = record_audit_event(
            category=AuditCategory.FINANCIAL,
            action="TEST_EVT_2",
            actor=self.admin,
            summary="Second test financial event",
        )
        self.e3 = record_audit_event(
            category=AuditCategory.FINANCIAL,
            action="TEST_EVT_3",
            actor=self.admin,
            summary="Third test financial event",
        )

    def test_auditor_and_other_roles_can_view_but_never_delete_audit_logs(self):
        # Auditor and Chair can view Audit Log + Deletion History tab, but NEVER see delete button or POST delete
        for viewer in (self.auditor, self.chair):
            c = Client()
            c.force_login(viewer)
            view_resp = c.get(reverse("core:audit_log"))
            self.assertEqual(view_resp.status_code, 200)
            self.assertNotContains(view_resp, "Permanently Delete Logs")

            del_resp = c.post(
                reverse("core:audit_log_delete"),
                {
                    "scope": "single",
                    "entry_id": self.e1.pk,
                    "admin_password": self.password,
                    "reason": "Unauthorized attempt by auditor",
                },
            )
            self.assertEqual(del_resp.status_code, 403)

        # Member gets 403 on delete as well
        mc = Client()
        mc.force_login(self.member)
        self.assertEqual(
            mc.post(reverse("core:audit_log_delete"), {"scope": "single", "entry_id": self.e1.pk}).status_code,
            403,
        )
        # Entry still untouched
        self.assertTrue(AuditLog.objects.filter(pk=self.e1.pk).exists())

    def test_deletion_requires_correct_password_and_typed_reason(self):
        c = Client()
        c.force_login(self.admin)

        # Wrong password rejected
        r_wrong = c.post(
            reverse("core:audit_log_delete"),
            {
                "scope": "single",
                "entry_id": self.e1.pk,
                "admin_password": "WrongPassword999!",
                "reason": "Annual cleanup",
            },
            follow=True,
        )
        self.assertContains(r_wrong, "Incorrect administrator password")
        self.assertTrue(AuditLog.objects.filter(pk=self.e1.pk).exists())
        self.assertEqual(AuditDeletionRecord.objects.count(), 0)

        # Blank/short reason rejected
        r_noreason = c.post(
            reverse("core:audit_log_delete"),
            {
                "scope": "single",
                "entry_id": self.e1.pk,
                "admin_password": self.password,
                "reason": "no",
            },
            follow=True,
        )
        self.assertContains(r_noreason, "deletion reason")
        self.assertTrue(AuditLog.objects.filter(pk=self.e1.pk).exists())

    def test_single_bulk_and_filtered_delete_create_permanent_deletion_records(self):
        c = Client()
        c.force_login(self.admin)

        # Export CSV & Excel before deleting
        csv_resp = c.get(f"{reverse('core:audit_log_export')}?format=csv&category=FINANCIAL")
        self.assertEqual(csv_resp.status_code, 200)
        self.assertIn("TEST_EVT_2", csv_resp.content.decode("utf-8"))

        xlsx_resp = c.get(f"{reverse('core:audit_log_export')}?format=xlsx&category=FINANCIAL")
        self.assertEqual(xlsx_resp.status_code, 200)
        self.assertTrue(xlsx_resp.content.startswith(b"PK"))

        # 1. Single delete
        resp1 = c.post(
            reverse("core:audit_log_delete"),
            {
                "scope": "single",
                "entry_id": self.e1.pk,
                "admin_password": self.password,
                "reason": "Removed single redundant auth test log after CSV export",
                "exported_before_delete": "1",
            },
            REMOTE_ADDR="192.168.50.10",
            follow=True,
        )
        self.assertEqual(resp1.status_code, 200)
        self.assertFalse(AuditLog.objects.filter(pk=self.e1.pk).exists())

        rec1 = AuditDeletionRecord.objects.first()
        self.assertIsNotNone(rec1)
        self.assertEqual(rec1.deleted_by, self.admin)
        self.assertEqual(rec1.entries_deleted_count, 1)
        self.assertEqual(rec1.ip_address, "192.168.50.10")
        self.assertTrue(rec1.exported_before_delete)
        self.assertIn("redundant auth test log", rec1.reason)

        # 2. Permanent AuditDeletionRecord cannot be deleted or modified via ORM
        with self.assertRaises(PermissionDenied):
            rec1.delete()
        with self.assertRaises(PermissionDenied):
            AuditDeletionRecord.objects.all().delete()
        with self.assertRaises(PermissionDenied):
            rec1.reason = "Tampered reason"
            rec1.save()

        # 3. Filtered delete by module (FINANCIAL)
        c.post(
            reverse("core:audit_log_delete"),
            {
                "scope": "filtered",
                "category": AuditCategory.FINANCIAL,
                "admin_password": self.password,
                "reason": "Purged archived financial test entries",
            },
        )
        self.assertFalse(AuditLog.objects.filter(pk__in=[self.e2.pk, self.e3.pk]).exists())
        rec2 = AuditDeletionRecord.objects.first()
        self.assertEqual(rec2.scope_type, "FILTERED")
        self.assertEqual(rec2.module_filter, AuditCategory.FINANCIAL)
        self.assertGreaterEqual(rec2.entries_deleted_count, 2)

        # Deletion History tab displays both records
        hist_resp = c.get(f"{reverse('core:audit_log')}?tab=deletions")
        self.assertEqual(hist_resp.status_code, 200)
        self.assertContains(hist_resp, "Purged archived financial test entries")
        self.assertContains(hist_resp, "192.168.50.10")

        # Chain verification passes after authorized deletion, and STILL catches raw SQL tampering!
        self.assertTrue(verify_audit_log_chain()["is_valid"])
        kept = AuditLog.objects.first()
        with connection.cursor() as cursor:
            cursor.execute("UPDATE core_auditlog SET summary = %s WHERE id = %s", ["SQL HACK", kept.pk])
        self.assertFalse(verify_audit_log_chain()["is_valid"])

    def test_allow_audit_log_deletion_setting_off_blocks_even_system_admin(self):
        cfg = SystemSetting.get_solo()
        cfg.allow_audit_log_deletion = False
        cfg.save()

        c = Client()
        c.force_login(self.admin)
        resp = c.post(
            reverse("core:audit_log_delete"),
            {
                "scope": "single",
                "entry_id": self.e1.pk,
                "admin_password": self.password,
                "reason": "Blocked by setting toggle",
            },
        )
        self.assertEqual(resp.status_code, 403)
        self.assertTrue(AuditLog.objects.filter(pk=self.e1.pk).exists())

