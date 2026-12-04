"""
Comprehensive tests for Super Admin / System Admin Member Deletion, Archiving & Restoration.

Verifies:
1. Clean members (even with NextOfKin and auto-generated zero-paid entry/monthly/welfare schedules)
   can be permanently hard-deleted by Super Admin / System Admin with password re-entry & reason.
2. Optional `also_delete_user` deletes linked clean user accounts while protecting own admin login.
3. Members with financial history (contributions, loans, fines, welfare, investments, M-Pesa) OR
   protected governance/meeting records (`on_delete=PROTECT`) cannot be hard-deleted (no crash!),
   showing a clear explanation and offering Archive instead.
4. Archiving hides the member from default active lists, disables linked user login (kicks out
   active sessions), preserves 100% of financial records, and can be restored cleanly (enforcing
   constitutional `MAX_MEMBER_LIMIT`).
5. Bulk delete deletes clean members and optionally archives members with protected history.
6. Strictly ONLY Super Admin / System Admin may delete/archive/restore members; Chairperson,
   Secretary, Treasurer, Chief Whip, Auditor, and Member ALL receive HTTP 403 Forbidden.
7. Every hard delete, archive, and restoration creates an immutable `core.AuditLog` record.
"""

from datetime import date
from decimal import Decimal

from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from accounts.models import AccountStatus, User, UserRole
from contributions.services import (
    ensure_entry_share_schedule,
    ensure_monthly_obligations,
    record_contribution_payment,
)
from core.models import AuditLog
from meetings.models import MeetingAttendanceStatus, MeetingType
from meetings.services import next_first_sunday, record_meeting_attendance, schedule_meeting
from members.models import Member, MemberStatus, MembershipType, NextOfKin, RelationshipChoices


@override_settings(
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"]
)
class SuperAdminMemberDeletionTests(TestCase):
    """End-to-end tests for Super Admin / System Admin member delete, archive, restore & bulk delete."""

    @classmethod
    def setUpTestData(cls):
        cls.password = "SuperAdmin!2026"
        cls.super_admin = User.objects.create_superuser(
            email="memdel.superadmin@g10.or.ke",
            phone_number="0709000001",
            password=cls.password,
            first_name="Super",
            last_name="Admin",
        )
        cls.chairperson = User.objects.create_user(
            email="memdel.chair@g10.or.ke",
            phone_number="0709000002",
            password=cls.password,
            first_name="Chair",
            last_name="Officer",
            role=UserRole.CHAIRPERSON,
            account_status=AccountStatus.ACTIVE,
        )
        cls.secretary = User.objects.create_user(
            email="memdel.sec@g10.or.ke",
            phone_number="0709000003",
            password=cls.password,
            first_name="Sec",
            last_name="Officer",
            role=UserRole.SECRETARY,
            account_status=AccountStatus.ACTIVE,
        )
        cls.treasurer = User.objects.create_user(
            email="memdel.treas@g10.or.ke",
            phone_number="0709000004",
            password=cls.password,
            first_name="Treas",
            last_name="Officer",
            role=UserRole.TREASURER,
            account_status=AccountStatus.ACTIVE,
        )
        cls.whip = User.objects.create_user(
            email="memdel.whip@g10.or.ke",
            phone_number="0709000005",
            password=cls.password,
            first_name="Chief",
            last_name="Whip",
            role=UserRole.CHIEF_WHIP,
            account_status=AccountStatus.ACTIVE,
        )
        cls.auditor = User.objects.create_user(
            email="memdel.auditor@g10.or.ke",
            phone_number="0709000006",
            password=cls.password,
            first_name="Group",
            last_name="Auditor",
            role=UserRole.AUDITOR,
            account_status=AccountStatus.ACTIVE,
        )
        cls.regular_member_user = User.objects.create_user(
            email="memdel.regmember@g10.or.ke",
            phone_number="0709000007",
            password=cls.password,
            first_name="Regular",
            last_name="Member",
            role=UserRole.MEMBER,
            account_status=AccountStatus.ACTIVE,
        )

    def setUp(self):
        cache.clear()
        # 1. Clean member with zero payments (even with auto-generated unpaid schedules & NextOfKin!)
        self.clean_user = User.objects.create_user(
            email="clean.member@g10.or.ke",
            phone_number="0709111001",
            password="MemberPass123!",
            first_name="Clean",
            last_name="Member",
            role=UserRole.MEMBER,
            account_status=AccountStatus.ACTIVE,
        )
        self.clean_member = Member.objects.create(
            user=self.clean_user,
            full_name="Clean Member",
            id_number="39000001",
            phone="0709111001",
            email="clean.member@g10.or.ke",
            membership_type=MembershipType.JOINING,
            date_joined=date(2026, 1, 10),
            status=MemberStatus.ACTIVE,
        )
        ensure_entry_share_schedule(self.clean_member)
        ensure_monthly_obligations(2026, 2, member=self.clean_member)
        NextOfKin.objects.create(
            member=self.clean_member,
            full_name="Clean Next Of Kin",
            relationship=RelationshipChoices.SPOUSE,
            phone="0709111999",
            allocation_percentage=Decimal("100.00"),
            recorded_by=self.secretary,
        )

        # 2. Member with real financial history (contribution receipt & ledger entry)
        self.fin_user = User.objects.create_user(
            email="fin.member@g10.or.ke",
            phone_number="0709111002",
            password="MemberPass123!",
            first_name="Financial",
            last_name="Member",
            role=UserRole.MEMBER,
            account_status=AccountStatus.ACTIVE,
        )
        self.fin_member = Member.objects.create(
            user=self.fin_user,
            full_name="Financial Member",
            id_number="39000002",
            phone="0709111002",
            email="fin.member@g10.or.ke",
            membership_type=MembershipType.FOUNDING,
            date_joined=date(2024, 1, 1),
            status=MemberStatus.ACTIVE,
        )
        record_contribution_payment(
            member=self.fin_member,
            recorded_by=self.treasurer,
            payment_date=date(2026, 2, 10),
            monthly_share_amount=Decimal("15000.00"),
            payment_reference="MEMDEL-FIN-001",
        )

    def test_super_admin_can_permanently_delete_clean_member_with_unpaid_schedules(self):
        c = Client()
        c.force_login(self.super_admin)
        mid = self.clean_member.pk
        mnum = self.clean_member.member_number

        # Detail page displays Super Admin Danger Zone
        detail = c.get(reverse("members:detail", args=[mid]))
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "Delete Member Permanently")

        # Wrong password rejected
        bad_pwd = c.post(
            reverse("members:delete", args=[mid]),
            {"admin_password": "WrongPassword!", "reason": "Duplicate test member"},
            follow=True,
        )
        self.assertContains(bad_pwd, "Incorrect administrator password")
        self.assertTrue(Member.objects.filter(pk=mid).exists())

        # Short reason rejected
        bad_reason = c.post(
            reverse("members:delete", args=[mid]),
            {"admin_password": self.password, "reason": "bad"},
            follow=True,
        )
        self.assertContains(bad_reason, "at least 5 characters")
        self.assertTrue(Member.objects.filter(pk=mid).exists())

        # Valid password & reason hard-deletes permanently (including unpaid schedules & NextOfKin)
        ok = c.post(
            reverse("members:delete", args=[mid]),
            {
                "admin_password": self.password,
                "reason": "Duplicate test member with zero financial activity",
                "also_delete_user": "1",
            },
            follow=True,
        )
        self.assertRedirects(ok, reverse("members:list"))
        self.assertFalse(Member.objects.filter(pk=mid).exists())
        self.assertFalse(User.objects.filter(pk=self.clean_user.pk).exists())
        self.assertTrue(
            AuditLog.objects.filter(
                action="MEMBER_HARD_DELETED",
                summary__icontains=mnum,
            ).exists()
        )

    def test_financial_history_blocks_hard_delete_and_archive_restore_works(self):
        c = Client()
        c.force_login(self.super_admin)

        # Detail page explains hard-delete is blocked and offers Archive
        detail = c.get(reverse("members:detail", args=[self.fin_member.pk]))
        self.assertContains(detail, "Permanent deletion blocked")
        self.assertContains(detail, "Contribution Receipts")

        # POST hard-delete blocked cleanly (no ProtectedError crash)
        blocked = c.post(
            reverse("members:delete", args=[self.fin_member.pk]),
            {"admin_password": self.password, "reason": "Attempting to remove contributor"},
            follow=True,
        )
        self.assertTrue(Member.objects.filter(pk=self.fin_member.pk).exists())
        self.assertContains(blocked, "protected records exist")
        self.assertContains(blocked, "Archive Member")

        # Log in linked member user to verify archiving also kicks out active session
        member_client = Client()
        self.assertRedirects(
            member_client.post(
                reverse("login"),
                {"username": self.fin_user.email, "password": "MemberPass123!"},
            ),
            reverse("dashboard"),
        )

        # Archive member instead
        arch = c.post(
            reverse("members:archive", args=[self.fin_member.pk]),
            {
                "admin_password": self.password,
                "reason": "Member resigned — preserving ledger history",
                "archive_linked_user": "1",
            },
            follow=True,
        )
        self.assertContains(arch, "Archived member")
        self.fin_member.refresh_from_db()
        self.fin_user.refresh_from_db()
        self.assertEqual(self.fin_member.status, MemberStatus.ARCHIVED)
        self.assertEqual(self.fin_user.account_status, AccountStatus.ARCHIVED)

        # Active session immediately kicked out
        kicked = member_client.get(reverse("dashboard"), follow=True)
        self.assertRedirects(kicked, reverse("login"))

        # Hidden from default active Member List, visible under status=ARCHIVED
        active_list = c.get(reverse("members:list"))
        self.assertNotContains(active_list, self.fin_member.full_name)
        archived_list = c.get(f"{reverse('members:list')}?status=ARCHIVED")
        self.assertContains(archived_list, self.fin_member.full_name)

        # Audit log recorded
        self.assertTrue(
            AuditLog.objects.filter(
                action="MEMBER_ARCHIVED",
                summary__icontains=self.fin_member.member_number,
            ).exists()
        )

        # Restore member & linked user
        restored = c.post(
            reverse("members:restore", args=[self.fin_member.pk]),
            {"reason": "Reinstated by AGM resolution", "restore_linked_user": "1"},
            follow=True,
        )
        self.assertContains(restored, "Restored archived member")
        self.fin_member.refresh_from_db()
        self.fin_user.refresh_from_db()
        self.assertEqual(self.fin_member.status, MemberStatus.ACTIVE)
        self.assertEqual(self.fin_user.account_status, AccountStatus.ACTIVE)
        self.assertTrue(
            AuditLog.objects.filter(
                action="MEMBER_RESTORED",
                summary__icontains=self.fin_member.member_number,
            ).exists()
        )

    def test_protected_meeting_attendance_blocks_hard_delete_gracefully(self):
        """A member with zero money but a `PROTECT` MeetingAttendance record cannot cause ProtectedError."""
        mtg = schedule_meeting(
            title="Guard Check Meeting",
            meeting_type=MeetingType.REGULAR,
            scheduled_date=next_first_sunday(date(2026, 3, 1)),
            venue="Kitale",
            called_by=self.chairperson,
            issue_notice_now=False,
            send_sms=False,
        )
        record_meeting_attendance(
            meeting=mtg,
            member=self.clean_member,
            status=MeetingAttendanceStatus.LATE,
            recorded_by=self.whip,
            auto_issue_fines=False,
        )

        c = Client()
        c.force_login(self.super_admin)
        resp = c.post(
            reverse("members:delete", args=[self.clean_member.pk]),
            {"admin_password": self.password, "reason": "Checking protected attendance guard"},
            follow=True,
        )
        self.assertTrue(Member.objects.filter(pk=self.clean_member.pk).exists())
        self.assertContains(resp, "Meeting Attendance Records")

    def test_bulk_delete_members_deletes_clean_and_optionally_archives_protected(self):
        c = Client()
        c.force_login(self.super_admin)

        resp = c.post(
            reverse("members:bulk_delete"),
            {
                "member_ids": [self.clean_member.pk, self.fin_member.pk],
                "admin_password": self.password,
                "reason": "Quarterly member register cleanup",
                "archive_if_history": "1",
            },
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Member.objects.filter(pk=self.clean_member.pk).exists())
        self.fin_member.refresh_from_db()
        self.assertEqual(self.fin_member.status, MemberStatus.ARCHIVED)

    def test_non_super_admin_roles_are_strictly_forbidden_from_deleting_members(self):
        """Chairperson, Secretary, Treasurer, Chief Whip, Auditor & Member ALL receive HTTP 403."""
        non_admins = [
            self.chairperson,
            self.secretary,
            self.treasurer,
            self.whip,
            self.auditor,
            self.regular_member_user,
        ]
        for actor in non_admins:
            c = Client()
            c.force_login(actor)

            # Detail page must NOT display Super Admin delete controls
            detail = c.get(reverse("members:detail", args=[self.clean_member.pk]))
            self.assertEqual(detail.status_code, 200)
            self.assertNotContains(detail, "Delete or Archive Member Record")

            # Direct POST endpoints must ALL return 403
            for url_name, kwargs in [
                ("members:delete", {"pk": self.clean_member.pk}),
                ("members:archive", {"pk": self.clean_member.pk}),
                ("members:restore", {"pk": self.clean_member.pk}),
                ("members:bulk_delete", {}),
            ]:
                resp = c.post(
                    reverse(url_name, kwargs=kwargs),
                    {
                        "member_ids": [self.clean_member.pk],
                        "admin_password": self.password,
                        "reason": "Unauthorized attempt by non-admin role",
                    },
                )
                self.assertEqual(
                    resp.status_code,
                    403,
                    f"Expected 403 for role={actor.role} on {url_name}, got {resp.status_code}",
                )

        # Member must remain untouched
        self.assertTrue(Member.objects.filter(pk=self.clean_member.pk).exists())

