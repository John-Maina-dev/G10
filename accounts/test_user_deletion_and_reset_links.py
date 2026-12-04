"""
Comprehensive tests for Part 2 (System Admin Delete / Archive Users)
and Part 3 (Admin-Sent Single-Use Password Reset Links).
"""

from datetime import date, timedelta
from decimal import Decimal

from django.core import mail
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import (
    AccountStatus,
    AdminPasswordResetLink,
    ResetLinkStatus,
    User,
    UserRole,
)
from contributions.services import record_contribution_payment
from core.models import AuditLog, SystemSetting
from core.sms import sms_outbox
from members.models import Member, MemberStatus


class UserDeletionAndArchiveTests(TestCase):
    """Verify every Part 2 rule: financial history guard, archive/restore, self & last-admin blocks, password + reason."""

    @classmethod
    def setUpTestData(cls):
        cls.password = "SysAdmin!2026"
        cls.admin1 = User.objects.create_superuser(
            email="del.admin1@g10.or.ke",
            phone_number="0708000001",
            password=cls.password,
            first_name="Primary",
            last_name="Admin",
        )
        cls.treasurer = User.objects.create_user(
            email="del.treasurer@g10.or.ke",
            phone_number="0708000002",
            password=cls.password,
            first_name="Grace",
            last_name="Treasurer",
            role=UserRole.TREASURER,
            account_status=AccountStatus.ACTIVE,
        )

    def setUp(self):
        cache.clear()
        self.clean_user = User.objects.create_user(
            email="clean.user@g10.or.ke",
            phone_number="0708111001",
            password="UserPass123!",
            first_name="Clean",
            last_name="NoHistory",
            role=UserRole.MEMBER,
            account_status=AccountStatus.ACTIVE,
        )
        self.financial_user = User.objects.create_user(
            email="fin.user@g10.or.ke",
            phone_number="0708111002",
            password="UserPass123!",
            first_name="Peter",
            last_name="Contributor",
            role=UserRole.MEMBER,
            account_status=AccountStatus.ACTIVE,
        )
        self.fin_member = Member.objects.create(
            user=self.financial_user,
            full_name="Peter Contributor",
            id_number="32000111",
            phone="0708111002",
            email="fin.user@g10.or.ke",
            date_joined=date(2024, 1, 1),
            status=MemberStatus.ACTIVE,
        )
        record_contribution_payment(
            member=self.fin_member,
            recorded_by=self.treasurer,
            payment_date=date(2026, 2, 10),
            monthly_share_amount=Decimal("15000.00"),
            payment_reference="DEL-TEST-001",
        )

    def test_hard_delete_allowed_when_no_financial_history_and_creates_audit_log(self):
        c = Client()
        c.force_login(self.admin1)
        uid = self.clean_user.pk

        # Wrong password rejected
        bad = c.post(
            reverse("accounts:user_delete", args=[uid]),
            {"admin_password": "WrongPassword!", "reason": "Duplicate test user"},
            follow=True,
        )
        self.assertContains(bad, "Incorrect administrator password")
        self.assertTrue(User.objects.filter(pk=uid).exists())

        # Valid password & reason hard-deletes permanently
        ok = c.post(
            reverse("accounts:user_delete", args=[uid]),
            {"admin_password": self.password, "reason": "Duplicate account with zero financial activity"},
            follow=True,
        )
        self.assertRedirects(ok, reverse("accounts:user_list"))
        self.assertFalse(User.objects.filter(pk=uid).exists())
        self.assertTrue(
            AuditLog.objects.filter(
                action="USER_ACCOUNT_HARD_DELETED",
                summary__icontains="clean.user@g10.or.ke",
            ).exists()
        )

    def test_hard_delete_blocked_for_user_with_financial_history_and_archive_restore_works(self):
        c = Client()
        c.force_login(self.admin1)

        # Hard delete must be blocked with clear explanation
        blocked = c.post(
            reverse("accounts:user_delete", args=[self.financial_user.pk]),
            {"admin_password": self.password, "reason": "Trying to delete contributor"},
            follow=True,
        )
        self.assertTrue(User.objects.filter(pk=self.financial_user.pk).exists())
        self.assertContains(blocked, "financial history exists")
        self.assertContains(blocked, "Archive User")

        # Log in financial_user to verify archiving also kicks out active session
        user_client = Client()
        self.assertRedirects(
            user_client.post(
                reverse("login"),
                {"username": self.financial_user.email, "password": "UserPass123!"},
            ),
            reverse("dashboard"),
        )

        # Archive user instead
        arch = c.post(
            reverse("accounts:user_archive", args=[self.financial_user.pk]),
            {"admin_password": self.password, "reason": "Member exited group; preserving ledger"},
            follow=True,
        )
        self.assertContains(arch, "Archived")
        self.financial_user.refresh_from_db()
        self.assertEqual(self.financial_user.account_status, AccountStatus.ARCHIVED)
        self.assertFalse(self.financial_user.is_active)

        # Active session immediately kicked out & cannot log back in
        kicked = user_client.get(reverse("dashboard"), follow=True)
        self.assertRedirects(kicked, reverse("login"))
        self.assertContains(kicked, "archived")

        # Hidden from default active User List, visible under status=ARCHIVED
        active_list = c.get(reverse("accounts:user_list"))
        self.assertNotContains(active_list, self.financial_user.email)
        archived_list = c.get(f"{reverse('accounts:user_list')}?status=ARCHIVED")
        self.assertContains(archived_list, self.financial_user.email)

        # Restore from archive re-enables login!
        c.post(
            reverse("accounts:user_restore", args=[self.financial_user.pk]),
            {"reason": "Reinstated by AGM resolution"},
        )
        self.financial_user.refresh_from_db()
        self.assertEqual(self.financial_user.account_status, AccountStatus.ACTIVE)
        self.assertTrue(self.financial_user.is_active)

    def test_cannot_delete_self_or_last_remaining_system_admin(self):
        c = Client()
        c.force_login(self.admin1)

        # Cannot delete own account
        self_resp = c.post(
            reverse("accounts:user_delete", args=[self.admin1.pk]),
            {"admin_password": self.password, "reason": "Self delete attempt"},
            follow=True,
        )
        self.assertContains(self_resp, "cannot delete or archive your own")
        self.assertTrue(User.objects.filter(pk=self.admin1.pk).exists())

        # Create second System Admin, then ensure we CAN delete one only while another active admin remains
        admin2 = User.objects.create_user(
            email="del.admin2@g10.or.ke",
            phone_number="0708999002",
            password=self.password,
            first_name="Second",
            last_name="Admin",
            role=UserRole.SYSTEM_ADMIN,
            account_status=AccountStatus.ACTIVE,
        )
        # Deactivate admin1 via DB? Better: test via service that deleting last active admin raises ValidationError
        from accounts.services import delete_user_account
        from django.core.exceptions import ValidationError

        # Deleting admin2 while admin1 is ACTIVE works cleanly
        delete_user_account(
            user=admin2,
            actor=self.admin1,
            password=self.password,
            reason="Removing redundant secondary admin",
        )
        self.assertFalse(User.objects.filter(pk=admin2.pk).exists())

        # If a sole remaining active System Admin is targeted (even via service call with a bypassed actor),
        # the last-active-System-Admin guard MUST block deletion!
        sole_admin = User.objects.create_user(
            email="del.soleadmin@g10.or.ke",
            phone_number="0708999003",
            password=self.password,
            first_name="Sole",
            last_name="Admin",
            role=UserRole.SYSTEM_ADMIN,
            account_status=AccountStatus.ACTIVE,
        )
        # Deactivate admin1 so sole_admin is the ONLY active SYSTEM_ADMIN in the system;
        # use an in-memory active SYSTEM_ADMIN actor with a different pk to directly hit the last-admin check
        self.admin1.account_status = AccountStatus.SUSPENDED
        self.admin1.save()
        ghost_actor = User(
            pk=999999,
            email="ghost.admin@g10.or.ke",
            phone_number="+254708999999",
            role=UserRole.SYSTEM_ADMIN,
            account_status=AccountStatus.ACTIVE,
            is_active=True,
        )
        ghost_actor.set_password(self.password)
        with self.assertRaises(ValidationError) as ctx:
            delete_user_account(
                user=sole_admin,
                actor=ghost_actor,
                password=self.password,
                reason="Attempting to delete last system admin",
            )
        self.assertIn("last remaining active System Admin", str(ctx.exception))

    def test_bulk_delete_handles_mixed_clean_and_financial_users(self):
        c = Client()
        c.force_login(self.admin1)
        resp = c.post(
            reverse("accounts:user_bulk_delete"),
            {
                "user_ids": [self.clean_user.pk, self.financial_user.pk],
                "admin_password": self.password,
                "reason": "Quarterly user directory cleanup",
                "archive_if_history": "1",
            },
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(User.objects.filter(pk=self.clean_user.pk).exists())
        self.financial_user.refresh_from_db()
        self.assertEqual(self.financial_user.account_status, AccountStatus.ARCHIVED)


class AdminPasswordResetLinkTests(TestCase):
    """Verify Part 3: single-use reset links, email+SMS, copy/WhatsApp, invalidation, expiry, rate limit & status checks."""

    @classmethod
    def setUpTestData(cls):
        cls.password = "SysAdmin!2026"
        cls.admin = User.objects.create_superuser(
            email="rst.admin@g10.or.ke",
            phone_number="0707000001",
            password=cls.password,
            first_name="System",
            last_name="Admin",
        )
        cls.active_user = User.objects.create_user(
            email="rst.member@g10.or.ke",
            phone_number="0707000002",
            password="OldPassword123!",
            first_name="Alice",
            last_name="Reset",
            role=UserRole.MEMBER,
            account_status=AccountStatus.ACTIVE,
        )
        cls.pending_user = User.objects.create_user(
            email="rst.pending@g10.or.ke",
            phone_number="0707000003",
            password="PendingPassword123!",
            first_name="Pending",
            last_name="Person",
            role=UserRole.MEMBER,
            account_status=AccountStatus.PENDING,
        )

    def setUp(self):
        cache.clear()
        mail.outbox.clear()
        sms_outbox.clear()
        cfg = SystemSetting.get_solo()
        cfg.password_reset_link_expiry_hours = 24
        cfg.sms_enabled = True
        cfg.save()
        self.active_user.refresh_from_db()

    @override_settings(G10_SMS_BACKEND="memory")
    def test_send_link_email_sms_whatsapp_open_and_single_use_completion(self):
        c = Client()
        c.force_login(self.admin)

        resp = c.post(
            reverse("accounts:user_send_reset_link", args=[self.active_user.pk]),
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        # Copy link + WhatsApp wa.me share button shown on page
        self.assertContains(resp, "Copy Reset Link")
        self.assertContains(resp, "https://wa.me/254707000002?text=")

        # Email and SMS both dispatched
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(self.active_user.email, mail.outbox[0].to)
        self.assertEqual(len(sms_outbox), 1)

        link = AdminPasswordResetLink.objects.filter(user=self.active_user).first()
        self.assertIsNotNone(link)
        self.assertEqual(link.status, ResetLinkStatus.SENT)

        # Extract raw reset URL from email body
        reset_url = None
        for line in mail.outbox[0].body.splitlines():
            if "/accounts/reset-link/" in line:
                reset_url = line.strip()
                break
        self.assertIsNotNone(reset_url)
        # Raw token is NOT stored in DB (only SHA-256 hash)
        raw_token = reset_url.rstrip("/").split("/")[-1]
        self.assertNotEqual(link.token_hash, raw_token)

        # Anonymous user opens the link -> status transitions to OPENED
        anon = Client()
        get_resp = anon.get(reset_url)
        self.assertEqual(get_resp.status_code, 200)
        self.assertContains(get_resp, "Set Your New Password")
        link.refresh_from_db()
        self.assertEqual(link.status, ResetLinkStatus.OPENED)
        self.assertIsNotNone(link.opened_at)

        # User sets own new password following strength rules -> link becomes USED
        post_resp = anon.post(
            reset_url,
            {
                "new_password1": "BrandNewSecure2026!",
                "new_password2": "BrandNewSecure2026!",
            },
        )
        self.assertRedirects(post_resp, reverse("login"))
        link.refresh_from_db()
        self.assertEqual(link.status, ResetLinkStatus.USED)
        self.assertIsNotNone(link.used_at)

        # Reopening the used link is strictly rejected (single-use)
        reuse_resp = anon.get(reset_url)
        self.assertEqual(reuse_resp.status_code, 400)
        self.assertContains(reuse_resp, "already been used", status_code=400)

        # User can now sign in with the new password
        login_resp = anon.post(
            reverse("login"),
            {"username": self.active_user.email, "password": "BrandNewSecure2026!"},
        )
        self.assertRedirects(login_resp, reverse("dashboard"))

        # Audit trail logged SENT, OPENED, and USED
        self.assertTrue(AuditLog.objects.filter(action="ADMIN_PASSWORD_RESET_LINK_SENT").exists())
        self.assertTrue(AuditLog.objects.filter(action="PASSWORD_RESET_LINK_OPENED").exists())
        self.assertTrue(AuditLog.objects.filter(action="PASSWORD_RESET_LINK_USED").exists())

    def test_new_link_invalidates_old_link_and_explicit_invalidate_works(self):
        from accounts.services import create_admin_password_reset_link

        res1 = create_admin_password_reset_link(
            user=self.active_user,
            actor=self.admin,
            base_url="http://testserver",
            skip_cooldown=True,
        )
        link1 = res1["link"]
        self.assertEqual(link1.status, ResetLinkStatus.SENT)

        # Issuing a second link automatically invalidates link1
        res2 = create_admin_password_reset_link(
            user=self.active_user,
            actor=self.admin,
            base_url="http://testserver",
            skip_cooldown=True,
        )
        link1.refresh_from_db()
        self.assertEqual(link1.status, ResetLinkStatus.INVALIDATED)

        anon = Client()
        self.assertEqual(anon.get(res1["reset_url"]).status_code, 400)

        # Explicit "Invalidate previous links" button revokes link2 too
        c = Client()
        c.force_login(self.admin)
        c.post(reverse("accounts:user_invalidate_reset_links", args=[self.active_user.pk]))
        res2["link"].refresh_from_db()
        self.assertEqual(res2["link"].status, ResetLinkStatus.INVALIDATED)
        self.assertEqual(anon.get(res2["reset_url"]).status_code, 400)

    def test_expired_link_and_rate_limiting_and_non_active_blocked(self):
        from accounts.services import create_admin_password_reset_link

        # Pending user cannot receive admin reset link
        c = Client()
        c.force_login(self.admin)
        resp_p = c.post(
            reverse("accounts:user_send_reset_link", args=[self.pending_user.pk]),
            follow=True,
        )
        self.assertContains(resp_p, "Only ACTIVE accounts")
        self.assertEqual(AdminPasswordResetLink.objects.filter(user=self.pending_user).count(), 0)

        # Create a valid link then backdate expiry -> rejected as EXPIRED
        res = create_admin_password_reset_link(
            user=self.active_user,
            actor=self.admin,
            base_url="http://testserver",
            skip_cooldown=True,
        )
        AdminPasswordResetLink.objects.filter(pk=res["link"].pk).update(
            expires_at=timezone.now() - timedelta(hours=1)
        )
        anon = Client()
        exp_resp = anon.get(res["reset_url"])
        self.assertEqual(exp_resp.status_code, 400)
        self.assertContains(exp_resp, "expired", status_code=400)

        # Immediate resend hits cooldown rate limit
        spam_resp = c.post(
            reverse("accounts:user_send_reset_link", args=[self.active_user.pk]),
            follow=True,
        )
        self.assertContains(spam_resp, "wait")


@override_settings(
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"]
)
class AccountApprovalLogDeletionTests(TestCase):
    """Verify deletable Account Approval & Status Audit Trail (single, bulk, clear-all, password, permissions)."""

    @classmethod
    def setUpTestData(cls):
        cls.password = "SysAdmin!2026"
        cls.admin = User.objects.create_superuser(
            email="trail.admin@g10.or.ke",
            phone_number="0707900001",
            password=cls.password,
            first_name="Trail",
            last_name="Admin",
        )
        cls.auditor = User.objects.create_user(
            email="trail.auditor@g10.or.ke",
            phone_number="0707900002",
            password=cls.password,
            first_name="Trail",
            last_name="Auditor",
            role=UserRole.AUDITOR,
            account_status=AccountStatus.ACTIVE,
        )
        cls.chair = User.objects.create_user(
            email="trail.chair@g10.or.ke",
            phone_number="0707900003",
            password=cls.password,
            first_name="Trail",
            last_name="Chair",
            role=UserRole.CHAIRPERSON,
            account_status=AccountStatus.ACTIVE,
        )

    def setUp(self):
        from accounts.models import AccountApprovalAction, AccountApprovalLog

        cache.clear()
        self.target = User.objects.create_user(
            email="trail.target@g10.or.ke",
            phone_number="0707911001",
            password="TargetPass123!",
            first_name="Target",
            last_name="User",
            role=UserRole.MEMBER,
            account_status=AccountStatus.ACTIVE,
        )
        self.log1 = AccountApprovalLog.objects.create(
            user=self.target,
            action=AccountApprovalAction.REGISTERED,
            from_status="",
            to_status=AccountStatus.PENDING,
            reason="Initial registration",
        )
        self.log2 = AccountApprovalLog.objects.create(
            user=self.target,
            action=AccountApprovalAction.APPROVED,
            from_status=AccountStatus.PENDING,
            to_status=AccountStatus.ACTIVE,
            performed_by=self.admin,
            reason="Verified applicant",
        )
        self.log3 = AccountApprovalLog.objects.create(
            user=self.target,
            action=AccountApprovalAction.SUSPENDED,
            from_status=AccountStatus.ACTIVE,
            to_status=AccountStatus.SUSPENDED,
            performed_by=self.admin,
            reason="Temporary review",
        )
        self.log4 = AccountApprovalLog.objects.create(
            user=self.target,
            action=AccountApprovalAction.REACTIVATED,
            from_status=AccountStatus.SUSPENDED,
            to_status=AccountStatus.ACTIVE,
            performed_by=self.admin,
            reason="Review cleared",
        )

    def test_single_bulk_and_clear_all_approval_log_deletion_with_audit_record(self):
        from accounts.models import AccountApprovalLog
        from core.models import AuditDeletionRecord

        c = Client()
        c.force_login(self.admin)
        url = reverse("accounts:user_delete_approval_logs", args=[self.target.pk])

        # Detail page displays deletion controls
        detail = c.get(reverse("accounts:user_detail", args=[self.target.pk]))
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "Delete Selected")
        self.assertContains(detail, "Clear All Trail")

        # Wrong password rejected
        bad = c.post(
            url,
            {
                "scope": "single",
                "log_id": self.log1.pk,
                "admin_password": "WrongPassword!",
                "reason": "Testing bad password",
            },
            follow=True,
        )
        self.assertContains(bad, "Incorrect administrator password")
        self.assertEqual(AccountApprovalLog.objects.filter(user=self.target).count(), 4)

        # Short reason rejected
        short_r = c.post(
            url,
            {
                "scope": "single",
                "log_id": self.log1.pk,
                "admin_password": self.password,
                "reason": "no",
            },
            follow=True,
        )
        self.assertContains(short_r, "at least 5 characters")
        self.assertEqual(AccountApprovalLog.objects.filter(user=self.target).count(), 4)

        # 1. Single entry deletion succeeds & creates AuditDeletionRecord + AuditLog
        single = c.post(
            url,
            {
                "scope": "single",
                "log_id": self.log1.pk,
                "admin_password": self.password,
                "reason": "Removing obsolete initial test trail entry",
            },
            follow=True,
        )
        self.assertContains(single, "Deleted 1 entry/entries")
        self.assertFalse(AccountApprovalLog.objects.filter(pk=self.log1.pk).exists())
        self.assertEqual(AccountApprovalLog.objects.filter(user=self.target).count(), 3)
        self.assertTrue(
            AuditDeletionRecord.objects.filter(
                module_filter="ACCOUNT_APPROVAL_LOG",
                entries_deleted_count=1,
            ).exists()
        )
        self.assertTrue(
            AuditLog.objects.filter(
                action="ACCOUNT_APPROVAL_LOG_DELETED",
                summary__icontains=self.target.email,
            ).exists()
        )

        # 2. Bulk selected deletion succeeds
        bulk = c.post(
            url,
            {
                "scope": "bulk",
                "log_ids": [self.log2.pk, self.log3.pk],
                "admin_password": self.password,
                "reason": "Bulk clearing test approval transitions",
            },
            follow=True,
        )
        self.assertContains(bulk, "Deleted 2 entry/entries")
        self.assertEqual(AccountApprovalLog.objects.filter(user=self.target).count(), 1)
        self.assertTrue(AccountApprovalLog.objects.filter(pk=self.log4.pk).exists())

        # 3. Clear All Trail removes remaining entry cleanly (and does NOT re-add one)
        clear_all = c.post(
            url,
            {
                "scope": "all",
                "admin_password": self.password,
                "reason": "Clearing full test approval trail",
            },
            follow=True,
        )
        self.assertContains(clear_all, "Deleted 1 entry/entries")
        self.assertEqual(AccountApprovalLog.objects.filter(user=self.target).count(), 0)

    def test_non_admin_and_disabled_setting_block_approval_log_deletion(self):
        from accounts.models import AccountApprovalLog

        url = reverse("accounts:user_delete_approval_logs", args=[self.target.pk])

        # Auditor & Chairperson receive HTTP 403
        for actor in (self.auditor, self.chair):
            c = Client()
            c.force_login(actor)
            resp = c.post(
                url,
                {
                    "scope": "all",
                    "admin_password": self.password,
                    "reason": "Unauthorized trail deletion attempt",
                },
            )
            self.assertEqual(resp.status_code, 403)
        self.assertEqual(AccountApprovalLog.objects.filter(user=self.target).count(), 4)

        # Disabling `allow_audit_log_deletion` in System Settings blocks even System Admin (403)
        cfg = SystemSetting.get_solo()
        cfg.allow_audit_log_deletion = False
        cfg.save(update_fields=["allow_audit_log_deletion"])

        admin_client = Client()
        admin_client.force_login(self.admin)
        denied = admin_client.post(
            url,
            {
                "scope": "single",
                "log_id": self.log1.pk,
                "admin_password": self.password,
                "reason": "Attempt while disabled in settings",
            },
        )
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(AccountApprovalLog.objects.filter(user=self.target).count(), 4)

    def test_global_approval_log_screen_date_range_per_user_export_auditor_setting_and_permanent_history(self):
        from datetime import datetime, timedelta
        from django.core.exceptions import PermissionDenied
        from django.utils import timezone as dj_tz
        from accounts.models import AccountApprovalAction, AccountApprovalLog
        from core.models import AuditDeletionRecord

        # Default setting check
        cfg = SystemSetting.get_solo()
        self.assertTrue(cfg.allow_approval_log_deletion)

        # Add a second target user and backdate log1/log2 to an earlier month for date-range test
        other_user = User.objects.create_user(
            email="trail.other@g10.or.ke",
            phone_number="0707911099",
            password="OtherPass123!",
            first_name="Other",
            last_name="Person",
            role=UserRole.MEMBER,
            account_status=AccountStatus.PENDING,
        )
        other_log = AccountApprovalLog.objects.create(
            user=other_user,
            action=AccountApprovalAction.REGISTERED,
            from_status="",
            to_status=AccountStatus.PENDING,
            reason="Self registered for date-range test",
        )
        old_dt = dj_tz.make_aware(datetime(2025, 6, 15, 10, 0, 0))
        AccountApprovalLog.objects.filter(pk__in=[self.log1.pk, self.log2.pk]).update(created_at=old_dt)

        screen_url = reverse("accounts:approval_log_list")
        export_url = reverse("accounts:approval_log_export")
        delete_url = reverse("accounts:approval_log_delete")

        # 1. Auditor CAN view global screen, Deletion History tab, and export CSV/Excel — CANNOT delete (403)
        aud = Client()
        aud.force_login(self.auditor)
        aud_list = aud.get(screen_url)
        self.assertEqual(aud_list.status_code, 200)
        self.assertContains(aud_list, self.target.email)
        self.assertNotContains(aud_list, "Delete Selected")
        self.assertNotContains(aud_list, "btn-single-delete-approval")
        self.assertEqual(aud.get(f"{screen_url}?tab=deletions").status_code, 200)
        self.assertEqual(aud.get(f"{export_url}?format=csv").status_code, 200)
        self.assertEqual(aud.get(f"{export_url}?format=xlsx").status_code, 200)
        self.assertEqual(
            aud.post(
                delete_url,
                {
                    "scope": "single",
                    "log_id": self.log1.pk,
                    "admin_password": self.password,
                    "reason": "Auditor attempting delete",
                },
            ).status_code,
            403,
        )
        # Non-audit roles (Member / Treasurer) cannot even view the screen
        member_c = Client()
        member_c.force_login(self.target)
        self.assertEqual(member_c.get(screen_url).status_code, 403)

        # 2. System Admin exports to CSV & Excel first, then deletes date-range (2025-06-01 -> 2025-06-30)
        admin_c = Client()
        admin_c.force_login(self.admin)
        admin_page = admin_c.get(screen_url)
        self.assertEqual(admin_page.status_code, 200)
        self.assertContains(admin_page, "Delete Selected")
        self.assertContains(admin_page, "Export CSV")
        self.assertContains(admin_page, "Export Excel")

        csv_resp = admin_c.get(f"{export_url}?format=csv&date_from=2025-06-01&date_to=2025-06-30")
        self.assertEqual(csv_resp.status_code, 200)
        self.assertIn("text/csv", csv_resp["Content-Type"])
        xlsx_resp = admin_c.get(f"{export_url}?format=xlsx&date_from=2025-06-01&date_to=2025-06-30")
        self.assertEqual(xlsx_resp.status_code, 200)
        self.assertTrue(xlsx_resp.content.startswith(b"PK"))

        # Confirm unfiltered mass-delete without filter/user is safely rejected
        unfiltered = admin_c.post(
            delete_url,
            {
                "scope": "filtered",
                "admin_password": self.password,
                "reason": "Should fail with no filters",
            },
            follow=True,
        )
        self.assertContains(unfiltered, "Apply at least one filter")

        # Delete strictly the June 2025 date range
        range_del = admin_c.post(
            delete_url,
            {
                "scope": "date_range",
                "date_from": "2025-06-01",
                "date_to": "2025-06-30",
                "exported_before_delete": "1",
                "admin_password": self.password,
                "reason": "Purging June 2025 onboarding trail after CSV/Excel export",
            },
            follow=True,
        )
        self.assertEqual(range_del.status_code, 200)
        self.assertFalse(AccountApprovalLog.objects.filter(pk__in=[self.log1.pk, self.log2.pk]).exists())
        self.assertTrue(AccountApprovalLog.objects.filter(pk=self.log3.pk).exists())
        self.assertTrue(AccountApprovalLog.objects.filter(pk=other_log.pk).exists())

        rec = AuditDeletionRecord.objects.filter(
            module_filter="ACCOUNT_APPROVAL_LOG",
            exported_before_delete=True,
        ).first()
        self.assertIsNotNone(rec)
        self.assertEqual(rec.deleted_by_email, self.admin.email)
        self.assertEqual(rec.entries_deleted_count, 2)
        self.assertEqual(str(rec.date_from), "2025-06-01")
        self.assertEqual(str(rec.date_to), "2025-06-30")
        self.assertEqual(rec.target_user_id, self.target.pk)
        self.assertEqual(rec.target_user_email, self.target.email)

        # Deletion History tab displays the permanent record & has NO delete buttons; ORM delete raises PermissionDenied
        hist_tab = admin_c.get(f"{screen_url}?tab=deletions")
        self.assertEqual(hist_tab.status_code, 200)
        self.assertContains(hist_tab, self.target.email)
        self.assertContains(hist_tab, "Purging June 2025 onboarding trail after CSV/Excel export")
        with self.assertRaises(PermissionDenied):
            rec.delete()
        with self.assertRaises(PermissionDenied):
            AuditDeletionRecord.objects.all().delete()

        # 3. Delete all remaining entries for a specific user (`other_user`)
        per_user = admin_c.post(
            delete_url,
            {
                "scope": "all",
                "user": other_user.pk,
                "admin_password": self.password,
                "reason": "Clearing all trail entries for specific applicant",
            },
            follow=True,
        )
        self.assertEqual(per_user.status_code, 200)
        self.assertEqual(AccountApprovalLog.objects.filter(user=other_user).count(), 0)
        self.assertTrue(
            AuditDeletionRecord.objects.filter(
                target_user=other_user,
                target_user_email=other_user.email,
                entries_deleted_count=1,
            ).exists()
        )

        # 4. Dedicated setting `allow_approval_log_deletion = False` blocks deletion even when `allow_audit_log_deletion = True`
        cfg.allow_approval_log_deletion = False
        cfg.allow_audit_log_deletion = True
        cfg.save(update_fields=["allow_approval_log_deletion", "allow_audit_log_deletion"])

        blocked_resp = admin_c.post(
            delete_url,
            {
                "scope": "single",
                "log_id": self.log3.pk,
                "admin_password": self.password,
                "reason": "Blocked by Allow deletion of approval and status logs toggle",
            },
        )
        self.assertEqual(blocked_resp.status_code, 403)
        self.assertTrue(AccountApprovalLog.objects.filter(pk=self.log3.pk).exists())


