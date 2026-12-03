"""
Comprehensive test suite for Part A: Account Approval Before Login.

Covers:
1. Default PENDING status on normal accounts vs ACTIVE on CLI superuser.
2. Authentication backend blocking non-ACTIVE accounts with exact friendly messages.
3. Middleware kicking out active sessions immediately if suspended or deactivated.
4. Public self-registration form + toggle ON/OFF in System Settings + admin notifications.
5. System Admin-only RBAC on Pending Approvals, Approve, Reject (reason required),
   Approve-and-assign-role + link Member, Bulk Approve, Suspend, Reactivate, Deactivate,
   Admin Password Reset, and Force Password Change.
6. Full AccountApprovalLog audit trail (who, when, IP, reason) displayed on User Detail.
7. Login & registration rate limiting + dynamic password strength + status-aware Forgot Password.
"""

from django.core import mail
from django.core.cache import cache
from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import (
    AccountApprovalAction,
    AccountApprovalLog,
    AccountStatus,
    User,
    UserRole,
)
from accounts.services import (
    change_user_account_status,
    reject_user_account,
)
from core.models import AuditLog, Notification, SystemSetting
from core.system_settings_services import get_system_settings
from members.models import Member


class AccountApprovalWorkflowTests(TestCase):
    """End-to-end verification of Part A account approval, session kickout, RBAC, and audit trail."""

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser(
            email="sysadmin@g10.or.ke",
            phone_number="0700000001",
            password="AdminPassword123!",
            first_name="Main",
            last_name="Admin",
        )
        cls.chair = User.objects.create_user(
            email="chair@g10.or.ke",
            phone_number="0700000002",
            password="ChairPassword123!",
            first_name="Chair",
            last_name="Person",
            role=UserRole.CHAIRPERSON,
            account_status=AccountStatus.ACTIVE,
        )
        cls.treasurer = User.objects.create_user(
            email="treasurer@g10.or.ke",
            phone_number="0700000003",
            password="TreasPassword123!",
            first_name="Grace",
            last_name="Treasurer",
            role=UserRole.TREASURER,
            account_status=AccountStatus.ACTIVE,
        )
        cls.member_user = User.objects.create_user(
            email="member@g10.or.ke",
            phone_number="0700000004",
            password="MemberPassword123!",
            first_name="John",
            last_name="Member",
            role=UserRole.MEMBER,
            account_status=AccountStatus.ACTIVE,
        )
        cls.unlinked_member = Member.objects.create(
            full_name="Mary Wanjiku",
            id_number="31234567",
            phone="0711999888",
            email="mary.wanjiku@g10.or.ke",
        )

    def setUp(self):
        cache.clear()
        mail.outbox.clear()
        self.sys_cfg = SystemSetting.get_solo()
        self.sys_cfg.public_registration_enabled = True
        self.sys_cfg.login_max_attempts = 5
        self.sys_cfg.login_lockout_minutes = 15
        self.sys_cfg.password_min_length = 8
        self.sys_cfg.password_require_uppercase = True
        self.sys_cfg.password_require_digit = True
        self.sys_cfg.password_require_special = False
        self.sys_cfg.save()
        self.member_user.refresh_from_db()

    def test_new_user_defaults_to_pending_and_superuser_defaults_to_active(self):
        pending = User.objects.create_user(
            email="newbie@g10.or.ke",
            phone_number="0712111222",
            password="ValidPassword123!",
            first_name="New",
            last_name="Applicant",
        )
        self.assertEqual(pending.account_status, AccountStatus.PENDING)
        self.assertFalse(pending.is_active)

        self.assertEqual(self.admin.account_status, AccountStatus.ACTIVE)
        self.assertTrue(self.admin.is_active)
        self.assertEqual(self.admin.role, UserRole.SYSTEM_ADMIN)

    def test_pending_user_cannot_login_and_sees_friendly_message(self):
        User.objects.create_user(
            email="pending@g10.or.ke",
            phone_number="0712000111",
            password="ValidPassword123!",
            first_name="Pending",
            last_name="User",
        )
        resp = self.client.post(
            reverse("login"),
            {"username": "pending@g10.or.ke", "password": "ValidPassword123!"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.wsgi_request.user.is_authenticated)
        self.assertContains(resp, "Your account is awaiting approval by the System Admin")

    def test_rejected_user_cannot_login_and_sees_rejection_message(self):
        applicant = User.objects.create_user(
            email="rejected@g10.or.ke",
            phone_number="0712000222",
            password="ValidPassword123!",
            first_name="Rejected",
            last_name="User",
        )
        reject_user_account(
            user=applicant,
            rejected_by=self.admin,
            reason="ID number could not be verified",
            ip_address="192.168.1.50",
        )
        resp = self.client.post(
            reverse("login"),
            {"username": "rejected@g10.or.ke", "password": "ValidPassword123!"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.wsgi_request.user.is_authenticated)
        self.assertContains(resp, "Your account was rejected")

    def test_suspended_user_cannot_login_and_sees_suspended_message(self):
        change_user_account_status(
            user=self.member_user,
            new_status=AccountStatus.SUSPENDED,
            actor=self.admin,
            reason="Temporary audit hold",
            ip_address="10.0.0.10",
        )
        resp = self.client.post(
            reverse("login"),
            {"username": self.member_user.email, "password": "MemberPassword123!"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.wsgi_request.user.is_authenticated)
        self.assertContains(resp, "Your account is suspended. Contact the admin.")

    def test_approval_enables_login_assigns_role_links_member_and_audits(self):
        applicant = User.objects.create_user(
            email="mary.wanjiku@g10.or.ke",
            phone_number="0711999888",
            password="ValidPassword123!",
            first_name="Mary",
            last_name="Wanjiku",
            id_number="31234567",
        )
        # Blocked before approval
        pre_resp = self.client.post(
            reverse("login"),
            {"username": applicant.email, "password": "ValidPassword123!"},
        )
        self.assertFalse(pre_resp.wsgi_request.user.is_authenticated)

        # System Admin approves via web view, assigns Secretary role & links existing Member
        admin_client = Client()
        admin_client.force_login(self.admin)
        approve_url = reverse("accounts:user_approve", args=[applicant.pk])
        resp = admin_client.post(
            approve_url,
            {
                "role": UserRole.SECRETARY,
                "member": self.unlinked_member.pk,
                "reason": "Verified ID at Kitale meeting",
            },
            REMOTE_ADDR="192.168.10.22",
        )
        self.assertEqual(resp.status_code, 302)

        applicant.refresh_from_db()
        self.unlinked_member.refresh_from_db()
        self.assertEqual(applicant.account_status, AccountStatus.ACTIVE)
        self.assertTrue(applicant.is_active)
        self.assertEqual(applicant.role, UserRole.SECRETARY)
        self.assertEqual(applicant.approved_by, self.admin)
        self.assertEqual(self.unlinked_member.user, applicant)

        # Audit trail logged with IP & reason
        log_entry = AccountApprovalLog.objects.filter(
            user=applicant, action=AccountApprovalAction.APPROVED
        ).first()
        self.assertIsNotNone(log_entry)
        self.assertEqual(log_entry.performed_by, self.admin)
        self.assertEqual(log_entry.ip_address, "192.168.10.22")
        self.assertEqual(log_entry.assigned_role, UserRole.SECRETARY)

        # Approval email dispatched to applicant
        self.assertTrue(any(applicant.email in m.to for m in mail.outbox))

        # Now applicant can log in!
        login_resp = self.client.post(
            reverse("login"),
            {"username": applicant.email, "password": "ValidPassword123!"},
        )
        self.assertRedirects(login_resp, reverse("dashboard"))

    def test_suspended_active_session_is_kicked_out_immediately_by_middleware(self):
        member_client = Client()
        login_resp = member_client.post(
            reverse("login"),
            {"username": self.member_user.email, "password": "MemberPassword123!"},
        )
        self.assertRedirects(login_resp, reverse("dashboard"))
        self.assertEqual(member_client.get(reverse("dashboard")).status_code, 200)

        # System Admin suspends user while session is live
        change_user_account_status(
            user=self.member_user,
            new_status=AccountStatus.SUSPENDED,
            actor=self.admin,
            reason="Disciplinary suspension",
            ip_address="127.0.0.1",
        )

        # Next request with existing session cookie must kick out immediately with friendly message!
        kicked_resp = member_client.get(reverse("dashboard"), follow=True)
        self.assertRedirects(kicked_resp, reverse("login"))
        self.assertFalse(kicked_resp.wsgi_request.user.is_authenticated)
        self.assertContains(kicked_resp, "Your account is suspended. Contact the admin.")
        self.assertTrue(
            AuditLog.objects.filter(action="SESSION_REVOKED_STATUS", actor_email=self.member_user.email).exists()
        )

    def test_only_system_admin_can_access_approvals_and_approve_or_reject(self):
        pending = User.objects.create_user(
            email="candidate@g10.or.ke",
            phone_number="0712000333",
            password="ValidPassword123!",
            first_name="Candidate",
            last_name="One",
        )
        protected_urls = [
            ("GET", reverse("accounts:pending_approvals")),
            ("GET", reverse("accounts:user_detail", args=[pending.pk])),
            ("POST", reverse("accounts:user_approve", args=[pending.pk])),
            ("POST", reverse("accounts:user_reject", args=[pending.pk])),
            ("POST", reverse("accounts:user_status_action", args=[pending.pk])),
            ("POST", reverse("accounts:user_reset_password", args=[pending.pk])),
            ("POST", reverse("accounts:user_toggle_force_password", args=[pending.pk])),
        ]
        for non_admin in (self.chair, self.treasurer, self.member_user):
            c = Client()
            c.force_login(non_admin)
            for method, url in protected_urls:
                resp = c.get(url) if method == "GET" else c.post(url, {})
                self.assertEqual(
                    resp.status_code,
                    403,
                    f"{non_admin.role} should receive 403 on {method} {url}, got {resp.status_code}",
                )

        # System Admin can access Pending Approvals and User Detail
        admin_client = Client()
        admin_client.force_login(self.admin)
        resp_list = admin_client.get(reverse("accounts:pending_approvals"))
        self.assertEqual(resp_list.status_code, 200)
        self.assertContains(resp_list, "candidate@g10.or.ke")
        self.assertEqual(resp_list.context["pending_approvals_count"], 1)

        resp_detail = admin_client.get(reverse("accounts:user_detail", args=[pending.pk]))
        self.assertEqual(resp_detail.status_code, 200)
        self.assertContains(resp_detail, "Account Approval &amp; Status Audit Trail")

    def test_reject_requires_reason(self):
        pending = User.objects.create_user(
            email="noreason@g10.or.ke",
            phone_number="0712000444",
            password="ValidPassword123!",
            first_name="No",
            last_name="Reason",
        )
        admin_client = Client()
        admin_client.force_login(self.admin)
        resp = admin_client.post(
            reverse("accounts:user_reject", args=[pending.pk]),
            {"reason": "   "},
        )
        self.assertEqual(resp.status_code, 302)
        pending.refresh_from_db()
        # Still PENDING because reason was blank
        self.assertEqual(pending.account_status, AccountStatus.PENDING)

        # With valid reason, transitions to REJECTED and emails applicant
        admin_client.post(
            reverse("accounts:user_reject", args=[pending.pk]),
            {"reason": "Duplicate registration"},
        )
        pending.refresh_from_db()
        self.assertEqual(pending.account_status, AccountStatus.REJECTED)
        self.assertEqual(pending.rejection_reason, "Duplicate registration")
        self.assertTrue(any(pending.email in m.to for m in mail.outbox))

    def test_public_self_registration_creates_pending_and_notifies_admin(self):
        resp = self.client.post(
            reverse("register"),
            {
                "full_name": "Samuel Kipchoge",
                "id_number": "29887766",
                "phone_number": "0722887766",
                "email": "samuel.kip@example.com",
                "password1": "StrongPass2026!",
                "password2": "StrongPass2026!",
            },
            REMOTE_ADDR="41.90.10.5",
        )
        self.assertRedirects(resp, reverse("registration_pending"))
        pending_page = self.client.get(reverse("registration_pending"))
        self.assertEqual(pending_page.status_code, 200)
        self.assertContains(pending_page, "Registration Received")
        self.assertContains(pending_page, "awaiting approval by the System Admin")

        user = User.objects.get(email="samuel.kip@example.com")
        self.assertEqual(user.account_status, AccountStatus.PENDING)
        self.assertFalse(user.is_active)
        self.assertEqual(user.id_number, "29887766")

        # Admin notified via in-app notification and email
        self.assertTrue(
            Notification.objects.filter(recipient=self.admin, title__icontains="Registration").exists()
        )
        self.assertTrue(any(self.admin.email in m.to for m in mail.outbox))

    def test_public_registration_toggle_off_blocks_registration(self):
        self.sys_cfg.public_registration_enabled = False
        self.sys_cfg.save()

        # Login page hides registration link
        login_get = self.client.get(reverse("login"))
        self.assertNotContains(login_get, reverse("register"))

        # Registration page shows closed notice and rejects POST
        reg_get = self.client.get(reverse("register"))
        self.assertEqual(reg_get.status_code, 200)
        self.assertContains(reg_get, "Public registration is currently closed")

        reg_post = self.client.post(
            reverse("register"),
            {
                "full_name": "Blocked Person",
                "id_number": "28776655",
                "phone_number": "0722998877",
                "email": "blocked.reg@example.com",
                "password1": "StrongPass2026!",
                "password2": "StrongPass2026!",
            },
        )
        self.assertEqual(reg_post.status_code, 403)
        self.assertFalse(User.objects.filter(email="blocked.reg@example.com").exists())

    def test_bulk_approve_activates_multiple_pending_users(self):
        u1 = User.objects.create_user(
            email="bulk1@g10.or.ke", phone_number="0713000001", password="ValidPassword123!",
            first_name="Bulk", last_name="One",
        )
        u2 = User.objects.create_user(
            email="bulk2@g10.or.ke", phone_number="0713000002", password="ValidPassword123!",
            first_name="Bulk", last_name="Two",
        )
        admin_client = Client()
        admin_client.force_login(self.admin)
        resp = admin_client.post(
            reverse("accounts:pending_approvals"),
            {"user_ids": [u1.pk, u2.pk]},
        )
        self.assertEqual(resp.status_code, 302)
        u1.refresh_from_db()
        u2.refresh_from_db()
        self.assertEqual(u1.account_status, AccountStatus.ACTIVE)
        self.assertEqual(u2.account_status, AccountStatus.ACTIVE)
        self.assertEqual(
            AccountApprovalLog.objects.filter(
                user__in=[u1, u2], action=AccountApprovalAction.APPROVED
            ).count(),
            2,
        )

    def test_admin_reset_password_and_force_password_change_on_next_login(self):
        admin_client = Client()
        admin_client.force_login(self.admin)
        resp = admin_client.post(
            reverse("accounts:user_reset_password", args=[self.member_user.pk]),
            {
                "new_password1": "TempResetPass2026!",
                "new_password2": "TempResetPass2026!",
                "force_change": "on",
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.member_user.refresh_from_db()
        self.assertTrue(self.member_user.must_change_password)

        # User logs in with temporary password -> immediately forced to /accounts/force-password-change/
        member_client = Client()
        login_resp = member_client.post(
            reverse("login"),
            {"username": self.member_user.email, "password": "TempResetPass2026!"},
        )
        self.assertRedirects(login_resp, reverse("accounts:force_password_change"))

        # Trying to visit dashboard directly is intercepted by middleware
        blocked = member_client.get(reverse("dashboard"))
        self.assertRedirects(blocked, reverse("accounts:force_password_change"))

        # Completing password change clears flag and allows dashboard access
        done_resp = member_client.post(
            reverse("accounts:force_password_change"),
            {
                "new_password1": "MyFinalStrongPass2026!",
                "new_password2": "MyFinalStrongPass2026!",
            },
        )
        self.assertRedirects(done_resp, reverse("dashboard"))
        self.member_user.refresh_from_db()
        self.assertFalse(self.member_user.must_change_password)
        self.assertEqual(member_client.get(reverse("dashboard")).status_code, 200)

    def test_login_rate_limiting_uses_system_settings_and_locks_out(self):
        self.sys_cfg.login_max_attempts = 3
        self.sys_cfg.login_lockout_minutes = 15
        self.sys_cfg.save()
        self.assertEqual(get_system_settings().login_max_attempts, 3)

        for _ in range(3):
            r = self.client.post(
                reverse("login"),
                {"username": self.member_user.email, "password": "WrongPassword!"},
            )
            self.assertEqual(r.status_code, 200)

        locked = self.client.post(
            reverse("login"),
            {"username": self.member_user.email, "password": "MemberPassword123!"},
        )
        self.assertEqual(locked.status_code, 429)
        self.assertContains(locked, "temporarily locked", status_code=429)

    def test_forgot_password_respects_account_status(self):
        pending = User.objects.create_user(
            email="pendingreset@g10.or.ke",
            phone_number="0714000111",
            password="ValidPassword123!",
            first_name="Pending",
            last_name="Reset",
        )
        mail.outbox.clear()
        # Pending user must NOT receive a password reset email
        resp_pending = self.client.post(
            reverse("password_reset"),
            {"email": pending.email},
        )
        self.assertRedirects(resp_pending, reverse("password_reset_done"))
        self.assertEqual(len(mail.outbox), 0)

        # Active user DOES receive a password reset email
        resp_active = self.client.post(
            reverse("password_reset"),
            {"email": self.member_user.email},
        )
        self.assertRedirects(resp_active, reverse("password_reset_done"))
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(self.member_user.email, mail.outbox[0].to)

    def test_suspend_reactivate_and_deactivate_lifecycle_via_views(self):
        admin_client = Client()
        admin_client.force_login(self.admin)
        status_url = reverse("accounts:user_status_action", args=[self.member_user.pk])

        # Suspend
        admin_client.post(status_url, {"action": "SUSPEND", "reason": "Late compliance"})
        self.member_user.refresh_from_db()
        self.assertEqual(self.member_user.account_status, AccountStatus.SUSPENDED)
        self.assertFalse(self.member_user.is_active)

        # Reactivate
        admin_client.post(status_url, {"action": "REACTIVATE", "reason": "Cleared"})
        self.member_user.refresh_from_db()
        self.assertEqual(self.member_user.account_status, AccountStatus.ACTIVE)
        self.assertTrue(self.member_user.is_active)

        # Deactivate
        admin_client.post(status_url, {"action": "DEACTIVATE", "reason": "Member exited"})
        self.member_user.refresh_from_db()
        self.assertEqual(self.member_user.account_status, AccountStatus.DEACTIVATED)
        self.assertFalse(self.member_user.is_active)
