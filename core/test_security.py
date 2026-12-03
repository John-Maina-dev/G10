"""
Comprehensive Security, Immutable Audit Log, PII Encryption/Masking,
Session Hardening, Input Validation & Verified Backup Test Suite for G-10.
"""

from datetime import date
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import zipfile

from django.conf import settings
from django.contrib.admin.sites import AdminSite
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import connection
from django.test import RequestFactory, TestCase
from django.urls import reverse

from accounts.models import User, UserRole
from contributions.services import record_contribution_payment
from core.admin import AuditLogAdmin
from core.audit import record_audit_event, sanitize_metadata, verify_audit_log_chain
from core.middleware import AuditAndSessionSecurityMiddleware
from core.models import AuditCategory, AuditLog, Notification, NotificationCategory
from core.validators import (
    validate_national_id_number,
    validate_no_script_injection,
    validate_safe_document_upload,
    validate_safe_image_upload,
)
from investments.admin import InvestmentShareVestingAdmin
from investments.models import InvestmentShareVesting
from meetings.forms import MeetingMinutesForm
from members.admin import NextOfKinAdmin
from members.models import Member, MemberStatus, NextOfKin, RelationshipChoices


class G10SecurityAndComplianceTests(TestCase):
    """End-to-end verification of G-10 security controls, audit chain, PII protection & backups."""

    @classmethod
    def setUpTestData(cls):
        cls.password = "G10StrongPass!2026"
        cls.admin_user = User.objects.create_superuser(
            email="sec.admin@g10.co.ke",
            password=cls.password,
            first_name="System",
            last_name="Admin",
            phone_number="+254700001001",
            role=UserRole.SYSTEM_ADMIN,
        )
        cls.chair_user = User.objects.create_user(
            email="sec.chair@g10.co.ke",
            password=cls.password,
            first_name="Grace",
            last_name="Chair",
            phone_number="+254700001002",
            role=UserRole.CHAIRPERSON,
            account_status="ACTIVE",
        )
        cls.secretary_user = User.objects.create_user(
            email="sec.secretary@g10.co.ke",
            password=cls.password,
            first_name="Peter",
            last_name="Secretary",
            phone_number="+254700001003",
            role=UserRole.SECRETARY,
            account_status="ACTIVE",
        )
        cls.treasurer_user = User.objects.create_user(
            email="sec.treasurer@g10.co.ke",
            password=cls.password,
            first_name="Mary",
            last_name="Treasurer",
            phone_number="+254700001004",
            role=UserRole.TREASURER,
            account_status="ACTIVE",
        )
        cls.whip_user = User.objects.create_user(
            email="sec.whip@g10.co.ke",
            password=cls.password,
            first_name="David",
            last_name="Whip",
            phone_number="+254700001005",
            role=UserRole.CHIEF_WHIP,
            account_status="ACTIVE",
        )
        cls.auditor_user = User.objects.create_user(
            email="sec.auditor@g10.co.ke",
            password=cls.password,
            first_name="Anne",
            last_name="Auditor",
            phone_number="+254700001006",
            role=UserRole.AUDITOR,
            account_status="ACTIVE",
        )
        cls.member1_user = User.objects.create_user(
            email="sec.member1@g10.co.ke",
            password=cls.password,
            first_name="John",
            last_name="MemberOne",
            phone_number="+254700001007",
            role=UserRole.MEMBER,
            account_status="ACTIVE",
        )
        cls.member2_user = User.objects.create_user(
            email="sec.member2@g10.co.ke",
            password=cls.password,
            first_name="Jane",
            last_name="MemberTwo",
            phone_number="+254700001008",
            role=UserRole.MEMBER,
            account_status="ACTIVE",
        )

        cls.member1 = Member.objects.create(
            user=cls.member1_user,
            member_number="G10-SEC-01",
            full_name="John MemberOne",
            id_number="39000001",
            phone="+254700001007",
            email="sec.member1@g10.co.ke",
            date_joined=date(2024, 1, 10),
            status=MemberStatus.ACTIVE,
        )
        cls.member2 = Member.objects.create(
            user=cls.member2_user,
            member_number="G10-SEC-02",
            full_name="Jane MemberTwo",
            id_number="39000002",
            phone="+254700001008",
            email="sec.member2@g10.co.ke",
            date_joined=date(2024, 2, 15),
            status=MemberStatus.ACTIVE,
        )
        cls.nok2 = NextOfKin.objects.create(
            member=cls.member2,
            full_name="Samuel Confidential",
            relationship=RelationshipChoices.SPOUSE,
            id_number="39887766",
            phone="+254711998877",
            allocation_percentage=Decimal("100.00"),
            is_primary=True,
            notes="Confidential trustee instructions for Kitale estate",
            recorded_by=cls.secretary_user,
        )

    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    # ------------------------------------------------------------------
    # 1. Immutable SHA-256 Hash-Chained Audit Log & Tamper Detection
    # ------------------------------------------------------------------
    def test_01_immutable_audit_log_hash_chain_and_tamper_detection(self):
        # Automatic signal logging: auth login/logout, role change, financial receipt
        self.assertTrue(self.client.login(username=self.treasurer_user.email, password=self.password))
        self.assertTrue(
            AuditLog.objects.filter(category=AuditCategory.AUTH, action="LOGIN_SUCCESS").exists()
        )
        self.client.logout()
        self.assertTrue(
            AuditLog.objects.filter(category=AuditCategory.AUTH, action="LOGOUT").exists()
        )

        # Financial transaction auto-logged
        record_contribution_payment(
            member=self.member1,
            monthly_share_amount=Decimal("15000.00"),
            payment_date=date(2026, 6, 5),
            recorded_by=self.treasurer_user,
            payment_reference="SEC-RCP-001",
        )
        self.assertTrue(
            AuditLog.objects.filter(
                category=AuditCategory.FINANCIAL, action="CONTRIBUTION_RECEIPT_ISSUED"
            ).exists()
        )

        # Sensitive metadata redaction
        clean = sanitize_metadata(
            {
                "password": "my-secret-password",
                "id_number": "39000001",
                "beneficiary_id_number": "39887766",
                "token": "abc-123",
                "nested": {"secret": "xyz", "ok": "visible"},
                "safe_key": "G10",
            }
        )
        self.assertEqual(clean["password"], "[REDACTED]")
        self.assertEqual(clean["id_number"], "[REDACTED]")
        self.assertEqual(clean["beneficiary_id_number"], "[REDACTED]")
        self.assertEqual(clean["token"], "[REDACTED]")
        self.assertEqual(clean["nested"]["secret"], "[REDACTED]")
        self.assertEqual(clean["nested"]["ok"], "visible")
        self.assertEqual(clean["safe_key"], "G10")

        # Strict RBAC on Audit Log view (/constitution/audit-log/)
        audit_url = reverse("core:audit_log")
        for allowed_user in (self.auditor_user, self.chair_user, self.secretary_user, self.admin_user):
            self.client.force_login(allowed_user)
            resp = self.client.get(audit_url)
            self.assertEqual(resp.status_code, 200, f"{allowed_user.role} should access audit log")
            self.assertContains(resp, "Hash Chain Verified")

        for denied_user in (self.member1_user, self.treasurer_user, self.whip_user):
            self.client.force_login(denied_user)
            resp = self.client.get(audit_url)
            self.assertEqual(resp.status_code, 403, f"{denied_user.role} must be denied audit log")

        # Confirm HTTP 403 middleware logged PERMISSION_DENIED automatically
        self.assertTrue(
            AuditLog.objects.filter(category=AuditCategory.SECURITY, action="PERMISSION_DENIED").exists()
        )

        # Strict immutability at model and queryset level
        entry = AuditLog.objects.order_by("sequence_number").first()
        self.assertIsNotNone(entry)
        with self.assertRaises(PermissionDenied):
            entry.summary = "Attempted mutation"
            entry.save()
        with self.assertRaises(PermissionDenied):
            entry.delete()
        with self.assertRaises(PermissionDenied):
            AuditLog.objects.filter(pk=entry.pk).update(summary="Attempted queryset update")
        with self.assertRaises(PermissionDenied):
            AuditLog.objects.filter(pk=entry.pk).delete()

        # Django Admin is strictly read-only even for superuser/System Admin
        factory = RequestFactory()
        admin_req = factory.get("/admin/core/auditlog/")
        admin_req.user = self.admin_user
        log_admin = AuditLogAdmin(AuditLog, AdminSite())
        self.assertFalse(log_admin.has_add_permission(admin_req))
        self.assertFalse(log_admin.has_change_permission(admin_req, entry))
        self.assertFalse(log_admin.has_delete_permission(admin_req, entry))

        # Chain verification succeeds on untouched ledger
        status_ok = verify_audit_log_chain()
        self.assertTrue(status_ok["is_valid"])
        self.assertEqual(status_ok["broken_ids"], [])
        self.assertGreater(status_ok["checked_count"], 5)

        # Tampering directly via raw SQL breaks SHA-256 chain detection immediately
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE core_auditlog SET summary = %s WHERE id = %s",
                ["TAMPERED VIA RAW SQL", entry.pk],
            )
        status_broken = verify_audit_log_chain()
        self.assertFalse(status_broken["is_valid"])
        self.assertIn(entry.pk, status_broken["broken_ids"])

    # ------------------------------------------------------------------
    # 2. National ID Masking, Enumeration Defense & Encrypted Next of Kin
    # ------------------------------------------------------------------
    def test_02_id_number_masking_and_encrypted_next_of_kin_privacy(self):
        # Raw database check: NextOfKin id_number & notes MUST be Fernet-encrypted at rest
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT id_number, notes FROM members_nextofkin WHERE id = %s",
                [self.nok2.pk],
            )
            raw_id, raw_notes = cursor.fetchone()
        self.assertTrue(raw_id.startswith("enc:v1:"), f"Expected enc:v1: ciphertext, got {raw_id!r}")
        self.assertNotIn("39887766", raw_id)
        self.assertTrue(raw_notes.startswith("enc:v1:"))
        self.assertNotIn("Confidential trustee", raw_notes)

        # ORM transparently decrypts exact plaintext
        refreshed = NextOfKin.objects.get(pk=self.nok2.pk)
        self.assertEqual(refreshed.id_number, "39887766")
        self.assertEqual(refreshed.notes, "Confidential trustee instructions for Kitale estate")
        self.assertEqual(refreshed.masked_id_number, "••••7766")
        self.assertEqual(self.member2.masked_id_number, "••••0002")

        # MemberListView: ordinary member sees masked ID for others and CANNOT search by ID
        list_url = reverse("members:list")
        self.client.force_login(self.member1_user)
        resp = self.client.get(list_url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "39000001")  # own ID visible
        self.assertNotContains(resp, "39000002")  # other member ID hidden
        self.assertContains(resp, "••••0002")

        # Block National ID brute-force search enumeration for non-authorized roles
        enum_resp = self.client.get(list_url, {"q": "39000002"})
        self.assertEqual(enum_resp.status_code, 200)
        self.assertNotContains(enum_resp, "Jane MemberTwo")

        # Treasurer & Chief Whip also see masked IDs in member directory
        for role_user in (self.treasurer_user, self.whip_user):
            self.client.force_login(role_user)
            r = self.client.get(list_url)
            self.assertNotContains(r, "39000002")
            self.assertContains(r, "••••0002")

        # Secretary, Chairperson, Auditor & System Admin see full IDs and can search by ID
        for priv_user in (self.secretary_user, self.chair_user, self.auditor_user, self.admin_user):
            self.client.force_login(priv_user)
            r = self.client.get(list_url, {"q": "39000002"})
            self.assertEqual(r.status_code, 200)
            self.assertContains(r, "Jane MemberTwo")
            self.assertContains(r, "39000002")

        # MemberDetailView: strict Next of Kin confidentiality wall
        detail_url = reverse("members:detail", kwargs={"pk": self.member2.pk})

        # Non-Secretary / non-self (even Chairperson, Treasurer, System Admin!) CANNOT view Next of Kin
        for non_nok_user in (self.member1_user, self.chair_user, self.treasurer_user, self.admin_user):
            self.client.force_login(non_nok_user)
            r = self.client.get(detail_url)
            self.assertEqual(r.status_code, 200)
            self.assertNotContains(r, "Samuel Confidential")
            self.assertNotContains(r, "39887766")

        # Own member CAN view their own Next of Kin
        self.client.force_login(self.member2_user)
        own_r = self.client.get(detail_url)
        self.assertEqual(own_r.status_code, 200)
        self.assertContains(own_r, "Samuel Confidential")
        self.assertContains(own_r, "39887766")

        # Secretary CAN view Next of Kin AND access writes PRIVACY_NOK / NOK_VIEWED audit log
        before_nok_logs = AuditLog.objects.filter(
            category=AuditCategory.PRIVACY_NOK, action="NOK_VIEWED"
        ).count()
        self.client.force_login(self.secretary_user)
        sec_r = self.client.get(detail_url)
        self.assertEqual(sec_r.status_code, 200)
        self.assertContains(sec_r, "Samuel Confidential")
        self.assertContains(sec_r, "39887766")
        after_nok_logs = AuditLog.objects.filter(
            category=AuditCategory.PRIVACY_NOK, action="NOK_VIEWED"
        ).count()
        self.assertEqual(after_nok_logs, before_nok_logs + 1)

        # Django Admin confidentiality walls: NextOfKinAdmin & InvestmentShareVestingAdmin -> Secretary ONLY
        factory = RequestFactory()
        admin_req = factory.get("/admin/")
        admin_req.user = self.admin_user
        sec_req = factory.get("/admin/")
        sec_req.user = self.secretary_user

        nok_admin = NextOfKinAdmin(NextOfKin, AdminSite())
        self.assertFalse(nok_admin.has_module_permission(admin_req))
        self.assertFalse(nok_admin.has_view_permission(admin_req, self.nok2))
        self.assertTrue(nok_admin.has_module_permission(sec_req))
        self.assertTrue(nok_admin.has_view_permission(sec_req, self.nok2))

        vest_admin = InvestmentShareVestingAdmin(InvestmentShareVesting, AdminSite())
        self.assertFalse(vest_admin.has_module_permission(admin_req))
        self.assertFalse(vest_admin.has_view_permission(admin_req))
        self.assertTrue(vest_admin.has_module_permission(sec_req))
        self.assertTrue(vest_admin.has_view_permission(sec_req))

    # ------------------------------------------------------------------
    # 3. Session Hardening, Idle Timeout, Brute-Force Lockout & Open Redirect
    # ------------------------------------------------------------------
    def test_03_session_security_idle_timeout_bruteforce_and_open_redirect(self):
        # Verify hardened security settings
        self.assertTrue(settings.SESSION_COOKIE_HTTPONLY)
        self.assertTrue(settings.SESSION_EXPIRE_AT_BROWSER_CLOSE)
        self.assertEqual(settings.SESSION_COOKIE_SAMESITE, "Lax")
        self.assertTrue(settings.CSRF_COOKIE_HTTPONLY)
        self.assertEqual(settings.X_FRAME_OPTIONS, "DENY")
        self.assertTrue(settings.SECURE_CONTENT_TYPE_NOSNIFF)
        self.assertEqual(settings.SECURE_REFERRER_POLICY, "same-origin")

        # Anti-cache headers on sensitive authenticated routes
        self.client.force_login(self.member1_user)
        resp = self.client.get(reverse("members:list"))
        self.assertEqual(resp.status_code, 200)
        self.assertIn("no-store", resp.get("Cache-Control", ""))
        self.assertEqual(resp.get("Pragma"), "no-cache")

        # Server-side idle session timeout expires stale session and logs SESSION_EXPIRED_IDLE
        session = self.client.session
        session[AuditAndSessionSecurityMiddleware.SESSION_ACTIVITY_KEY] = int(time.time()) - 3600
        session.save()

        expired_resp = self.client.get(reverse("members:list"))
        self.assertEqual(expired_resp.status_code, 302)
        self.assertIn(reverse("login"), expired_resp["Location"])
        self.assertTrue(
            AuditLog.objects.filter(category=AuditCategory.AUTH, action="SESSION_EXPIRED_IDLE").exists()
        )

        # Brute-force login lockout (HTTP 429 after G10_LOGIN_MAX_ATTEMPTS failures)
        login_url = reverse("login")
        max_attempts = int(getattr(settings, "G10_LOGIN_MAX_ATTEMPTS", 5))
        for _ in range(max_attempts):
            r = self.client.post(
                login_url,
                {"username": self.member1_user.email, "password": "WrongPassword!"},
            )
            self.assertEqual(r.status_code, 200)
        self.assertTrue(
            AuditLog.objects.filter(category=AuditCategory.AUTH, action="LOGIN_FAILED").exists()
        )

        locked_resp = self.client.post(
            login_url,
            {"username": self.member1_user.email, "password": self.password},
        )
        self.assertEqual(locked_resp.status_code, 429)
        self.assertContains(locked_resp, "temporarily locked", status_code=429)
        self.assertTrue(
            AuditLog.objects.filter(category=AuditCategory.SECURITY, action="LOGIN_LOCKED_OUT").exists()
        )

        # Open-redirect protection on NotificationMarkReadView
        cache.clear()
        self.client.force_login(self.member1_user)
        notif = Notification.objects.create(
            recipient=self.member1_user,
            category=NotificationCategory.GENERAL,
            title="Security Test Notice",
            message="Testing external redirect block",
            link_url="https://evil.example/phish",
        )
        mark_url = reverse("core:notification_mark_read", kwargs={"pk": notif.pk})
        evil_resp = self.client.post(mark_url, {"follow": "1"})
        self.assertEqual(evil_resp.status_code, 302)
        self.assertEqual(evil_resp["Location"], reverse("core:notification_list"))

        notif2 = Notification.objects.create(
            recipient=self.member1_user,
            category=NotificationCategory.GENERAL,
            title="Safe Local Redirect",
            message="Testing relative path",
            link_url=reverse("members:list"),
        )
        safe_resp = self.client.post(
            reverse("core:notification_mark_read", kwargs={"pk": notif2.pk}),
            {"follow": "1"},
        )
        self.assertEqual(safe_resp.status_code, 302)
        self.assertEqual(safe_resp["Location"], reverse("members:list"))

    # ------------------------------------------------------------------
    # 4. Strict Input & File Upload Validation (Magic Bytes + Allowlist)
    # ------------------------------------------------------------------
    def test_04_strict_input_and_file_upload_validation(self):
        # National ID & Passport validator
        validate_national_id_number("31234567")
        validate_national_id_number("AK987654")
        for bad_id in ("12", "ID-001!", "<script>alert(1)</script>", "123 4567"):
            with self.assertRaises(ValidationError):
                validate_national_id_number(bad_id)

        # Anti-script injection validator
        validate_no_script_injection("Wanjiku O'Connor — Kitale Self Help Group")
        for bad_text in (
            "<script>alert(1)</script>",
            "javascript:alert(1)",
            "img onerror=alert(1)",
            "null\x00byte",
        ):
            with self.assertRaises(ValidationError):
                validate_no_script_injection(bad_text)

        # Document upload validator: genuine PDF & PNG accepted; executable/HTML/spoofed PDF blocked
        good_pdf = SimpleUploadedFile("minutes.pdf", b"%PDF-1.4\n%G10 test\n", content_type="application/pdf")
        validate_safe_document_upload(good_pdf)

        good_png = SimpleUploadedFile(
            "receipt.png", b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR", content_type="image/png"
        )
        validate_safe_document_upload(good_png)

        for bad_doc in (
            SimpleUploadedFile("malware.exe", b"MZ\x90\x00payload"),
            SimpleUploadedFile("xss.html", b"<html><script>alert(1)</script></html>"),
            SimpleUploadedFile("vector.svg", b"<svg onload=alert(1)></svg>"),
            SimpleUploadedFile("spoofed.pdf", b"<html>not really a pdf</html>"),
            SimpleUploadedFile("empty.pdf", b""),
        ):
            with self.assertRaises(ValidationError):
                validate_safe_document_upload(bad_doc)

        # Image upload validator: valid JPEG accepted; SVG & spoofed PNG blocked
        good_jpg = SimpleUploadedFile("photo.jpg", b"\xff\xd8\xff\xe0\x00\x10JFIF", content_type="image/jpeg")
        validate_safe_image_upload(good_jpg)

        for bad_img in (
            SimpleUploadedFile("avatar.svg", b"<svg></svg>"),
            SimpleUploadedFile("fake.png", b"not-a-real-png-header"),
        ):
            with self.assertRaises(ValidationError):
                validate_safe_image_upload(bad_img)

        # Form-level integration: MeetingMinutesForm rejects spoofed PDF upload cleanly
        form = MeetingMinutesForm(
            data={"minutes_summary": "Regular monthly meeting resolutions."},
            files={"minutes_document": SimpleUploadedFile("fake.pdf", b"<html>evil</html>")},
        )
        self.assertFalse(form.is_valid())
        self.assertIn("minutes_document", form.errors)

    # ------------------------------------------------------------------
    # 5. Verified Backup Command (`backup_g10`) + Retention Pruning + Audit
    # ------------------------------------------------------------------
    def test_05_verified_backup_g10_command_and_retention(self):
        with tempfile.TemporaryDirectory(prefix="g10_test_backups_") as tmp_dir:
            out_path = Path(tmp_dir)

            # Run 3 verified backups with --keep 2 to verify archive integrity AND pruning
            for _ in range(3):
                call_command(
                    "backup_g10",
                    output_dir=str(out_path),
                    include_json_fixture=True,
                    verify=True,
                    keep=2,
                    verbosity=0,
                )

            archives = sorted(out_path.glob("g10_backup_*.zip"))
            self.assertEqual(len(archives), 2, "Retention --keep 2 must retain only the 2 newest archives")

            latest = archives[-1]
            with zipfile.ZipFile(latest, mode="r") as zf:
                names = set(zf.namelist())
                self.assertIn("manifest.json", names)
                self.assertIn("database/database.sqlite3", names)
                self.assertIn("fixture.json", names)

                manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
                self.assertEqual(manifest["schema_version"], 1)
                self.assertTrue(manifest["audit_log_chain"]["is_valid"])
                self.assertEqual(len(manifest["files"]), 2)

                # Extract archived SQLite snapshot and verify it is a genuine readable SQLite DB
                extracted_db = out_path / "restored.sqlite3"
                extracted_db.write_bytes(zf.read("database/database.sqlite3"))

            conn = sqlite3.connect(str(extracted_db))
            try:
                count = conn.execute("SELECT COUNT(*) FROM members_member").fetchone()[0]
            finally:
                conn.close()
            self.assertEqual(count, Member.objects.count())

            # Immutable Audit Log recorded every backup event
            backup_logs = AuditLog.objects.filter(
                category=AuditCategory.BACKUP, action="BACKUP_CREATED"
            )
            self.assertGreaterEqual(backup_logs.count(), 3)
            self.assertTrue(backup_logs.order_by("-sequence_number").first().metadata["verified"])
            self.assertTrue(verify_audit_log_chain()["is_valid"])
