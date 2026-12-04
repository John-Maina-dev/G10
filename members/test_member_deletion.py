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
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from accounts.models import AccountStatus, User, UserRole
from contributions.models import MemberLedgerEntry
from contributions.services import (
    ensure_entry_share_schedule,
    ensure_monthly_obligations,
    get_group_contributions_totals,
    record_contribution_payment,
)
from core.models import AuditLog
from meetings.models import MeetingAttendanceStatus, MeetingType
from meetings.services import next_first_sunday, record_meeting_attendance, schedule_meeting
from members.models import (
    Member,
    MemberDeletionOption,
    MemberDeletionRecord,
    MemberStatus,
    MembershipType,
    NextOfKin,
    RelationshipChoices,
)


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
        rec = MemberDeletionRecord.objects.filter(
            member_number=mnum,
            option_used=MemberDeletionOption.HARD_DELETE,
        ).first()
        self.assertIsNotNone(rec)
        self.assertEqual(rec.deleted_by_email, self.super_admin.email)
        self.assertEqual(rec.total_records_kept, 0)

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

    def test_rule_b_personal_data_purge_requires_both_exports_and_preserves_group_totals(self):
        # Give fin_member a photo, signature and confidential Next of Kin
        png_1x1 = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00"
            b"\xc9\xfe\x92\xef\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        self.fin_member.photo = SimpleUploadedFile("m.png", png_1x1, content_type="image/png")
        self.fin_member.signature = SimpleUploadedFile("s.png", png_1x1, content_type="image/png")
        self.fin_member.save()
        NextOfKin.objects.create(
            member=self.fin_member,
            full_name="Private Spouse",
            relationship=RelationshipChoices.SPOUSE,
            phone="0709222888",
            id_number="39888777",
            allocation_percentage=Decimal("100.00"),
            recorded_by=self.secretary,
        )

        # Log fin_user in so we verify purge also kills active session
        member_client = Client()
        self.assertRedirects(
            member_client.post(
                reverse("login"),
                {"username": self.fin_user.email, "password": "MemberPass123!"},
            ),
            reverse("dashboard"),
        )

        totals_before = get_group_contributions_totals()
        ledger_before = MemberLedgerEntry.objects.filter(member=self.fin_member).count()
        mnum = self.fin_member.member_number

        c = Client()
        c.force_login(self.super_admin)
        purge_url = reverse("members:purge", args=[self.fin_member.pk])

        # 1. Blocked before full PDF & Excel exports
        no_export = c.post(
            purge_url,
            {
                "confirm_member_number": mnum,
                "reason": "Attempting purge before exporting statement",
                "admin_password": self.password,
            },
            follow=True,
        )
        self.assertContains(no_export, "full statement (PDF and Excel)")
        self.fin_member.refresh_from_db()
        self.assertFalse(self.fin_member.is_personal_data_purged)

        # 2. Export ONLY PDF (without Excel) -> still blocked (mentions Excel!)
        stmt_url = reverse("reports:member_statement", args=[self.fin_member.pk])
        # Non-full export (missing full=1) does NOT unlock purge
        self.assertEqual(c.get(f"{stmt_url}?export=pdf").status_code, 200)
        self.fin_member.refresh_from_db()
        self.assertIsNone(self.fin_member.statement_pdf_exported_at)

        pdf_resp = c.get(f"{stmt_url}?export=pdf&full=1")
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertTrue(pdf_resp.content.startswith(b"%PDF-"))
        partial_export = c.post(
            purge_url,
            {
                "confirm_member_number": mnum,
                "reason": "Missing Excel export",
                "admin_password": self.password,
            },
            follow=True,
        )
        self.assertContains(partial_export, "Excel")

        # 3. Export Excel -> both exports complete
        xlsx_resp = c.get(f"{stmt_url}?export=xlsx&full=1")
        self.assertEqual(xlsx_resp.status_code, 200)
        self.assertTrue(xlsx_resp.content.startswith(b"PK"))

        # 4. Wrong typed member number rejected
        wrong_num = c.post(
            purge_url,
            {
                "confirm_member_number": "G10-WRONG",
                "reason": "Typo confirmation",
                "admin_password": self.password,
            },
            follow=True,
        )
        self.assertContains(wrong_num, f"Type the member number exactly ({mnum})")

        # 5. Valid purge clears ALL personal data, removes NOK & login, keeps financial totals intact!
        ok = c.post(
            purge_url,
            {
                "confirm_member_number": mnum.lower(),
                "reason": "Data-protection purge after member statement archive",
                "admin_password": self.password,
            },
            follow=True,
        )
        self.assertEqual(ok.status_code, 200)
        self.assertContains(ok, f"Deleted member {mnum}")

        self.fin_member.refresh_from_db()
        self.assertTrue(self.fin_member.is_personal_data_purged)
        self.assertEqual(self.fin_member.full_name, f"Deleted member {mnum}")
        self.assertIsNone(self.fin_member.id_number)
        self.assertIsNone(self.fin_member.phone)
        self.assertIsNone(self.fin_member.email)
        self.assertFalse(bool(self.fin_member.photo))
        self.assertFalse(bool(self.fin_member.photo_thumbnail))
        self.assertFalse(bool(self.fin_member.signature))
        self.assertEqual(self.fin_member.next_of_kin.count(), 0)
        self.assertFalse(User.objects.filter(pk=self.fin_user.pk).exists())

        # Active login session immediately invalid / kicked out
        kicked_resp = member_client.get(reverse("dashboard"))
        self.assertEqual(kicked_resp.status_code, 302)
        self.assertTrue(kicked_resp.url.startswith(reverse("login")))

        # Group totals and member ledger lines remain 100% intact!
        self.assertEqual(MemberLedgerEntry.objects.filter(member=self.fin_member).count(), ledger_before)
        totals_after = get_group_contributions_totals()
        self.assertEqual(totals_after["total_share_capital"], totals_before["total_share_capital"])
        self.assertEqual(totals_after["total_welfare_collected"], totals_before["total_welfare_collected"])
        self.assertEqual(totals_after["total_arrears"], totals_before["total_arrears"])

        # Purged member detail, list & statement pages still load cleanly (HTTP 200)
        self.assertEqual(c.get(reverse("members:detail", args=[self.fin_member.pk])).status_code, 200)
        self.assertEqual(c.get(f"{reverse('members:list')}?status=ARCHIVED").status_code, 200)

        # Permanent MemberDeletionRecord & AuditLog created; record cannot be deleted
        rec = MemberDeletionRecord.objects.filter(
            member_number=mnum,
            option_used=MemberDeletionOption.PURGE_PERSONAL_DATA,
        ).first()
        self.assertIsNotNone(rec)
        self.assertEqual(rec.deleted_by_email, self.super_admin.email)
        self.assertGreater(rec.total_records_kept, 0)
        self.assertTrue(rec.statement_exported_pdf)
        self.assertTrue(rec.statement_exported_xlsx)
        self.assertTrue(AuditLog.objects.filter(action="MEMBER_PERSONAL_DATA_PURGED").exists())
        with self.assertRaises(PermissionDenied):
            rec.delete()
        with self.assertRaises(PermissionDenied):
            MemberDeletionRecord.objects.all().delete()

        # Deletion History UI displays it (accessible to Auditor too, read-only)
        hist_url = reverse("members:deletion_history")
        self.assertContains(c.get(hist_url), mnum)
        aud_c = Client()
        aud_c.force_login(self.auditor)
        self.assertEqual(aud_c.get(hist_url).status_code, 200)
        self.assertEqual(aud_c.post(purge_url, {"confirm_member_number": mnum}).status_code, 403)

    def test_blockers_block_deletion_and_purge_until_resolved_or_reassigned(self):
        from finance.models import FineType
        from finance.services import collect_fine_payment, raise_fine
        from governance.leadership_models import OfficeBearerTerm, OfficeTitle, TermStatus
        from governance.models import ExitStatus, MembershipExit
        from loans.models import LoanApplication, LoanStatus, LoanType
        from members.services import (
            delete_member_record,
            get_member_deletion_blockers,
            purge_member_personal_data,
        )
        from welfare.models import WelfareClaim, WelfareClaimStatus, WelfareEventType
        from welfare.services import record_welfare_refund

        # Prepare fresh PDF+Excel exports so purge tests specifically hit operational blockers
        def _mark_exported(m):
            stmt_url = reverse("reports:member_statement", args=[m.pk])
            c = Client()
            c.force_login(self.super_admin)
            c.get(f"{stmt_url}?export=pdf&full=1")
            c.get(f"{stmt_url}?export=xlsx&full=1")

        # 1. Own member record of System Admin cannot be deleted or purged
        own_member = Member.objects.create(
            user=self.super_admin,
            full_name="Admin Own Profile",
            id_number="39550001",
            phone="0709550001",
            email=self.super_admin.email,
            membership_type=MembershipType.JOINING,
            status=MemberStatus.ACTIVE,
        )
        with self.assertRaises(ValidationError):
            delete_member_record(
                member=own_member,
                actor=self.super_admin,
                password=self.password,
                reason="Attempting own member delete",
            )
        codes = {b["code"] for b in get_member_deletion_blockers(own_member, self.super_admin)}
        self.assertIn("SELF", codes)

        # 2. Last Chairperson, Secretary & Treasurer blocked without reassigning office; unblocks once reassigned!
        # Replace cls.chairperson link onto a Member to test Chair, plus Secretary & Treasurer with single holders
        User.objects.filter(
            role__in=[UserRole.CHAIRPERSON, UserRole.SECRETARY, UserRole.TREASURER]
        ).exclude(pk__in=[self.chairperson.pk, self.secretary.pk, self.treasurer.pk]).delete()

        chair_m = Member.objects.create(
            user=self.chairperson,
            full_name="Sole Chair",
            id_number="39550011",
            phone="0709550011",
            email="sole.chair.m@g10.or.ke",
            membership_type=MembershipType.FOUNDING,
            status=MemberStatus.ACTIVE,
        )
        sec_m = Member.objects.create(
            user=self.secretary,
            full_name="Sole Sec",
            id_number="39550012",
            phone="0709550012",
            email="sole.sec.m@g10.or.ke",
            membership_type=MembershipType.FOUNDING,
            status=MemberStatus.ACTIVE,
        )
        treas_m = Member.objects.create(
            user=self.treasurer,
            full_name="Sole Treas",
            id_number="39550013",
            phone="0709550013",
            email="sole.treas.m@g10.or.ke",
            membership_type=MembershipType.FOUNDING,
            status=MemberStatus.ACTIVE,
        )
        chair_term = OfficeBearerTerm.objects.create(
            term_code="TRM-CHAIR-01",
            office=OfficeTitle.CHAIRPERSON,
            member=chair_m,
            user=self.chairperson,
            start_date=date(2025, 1, 1),
            expected_end_date=date(2026, 12, 31),
            status=TermStatus.ACTIVE,
        )
        for m, role_word in ((chair_m, "Chairperson"), (sec_m, "Secretary"), (treas_m, "Treasurer")):
            blks = get_member_deletion_blockers(m, self.super_admin)
            self.assertTrue(
                any(b["code"] == "LAST_OFFICER" and role_word in b["label"] for b in blks),
                f"Expected LAST_OFFICER for {role_word}, got {blks}",
            )
            with self.assertRaises(ValidationError):
                delete_member_record(
                    member=m,
                    actor=self.super_admin,
                    password=self.password,
                    reason=f"Cannot delete last {role_word}",
                )

        # Reassign Chairperson to another active member & swap user role -> unblocks!
        replacement_user = User.objects.create_user(
            email="new.chair@g10.or.ke",
            phone_number="0709550019",
            password="NewChair!2026",
            first_name="New",
            last_name="Chair",
            role=UserRole.CHAIRPERSON,
            account_status=AccountStatus.ACTIVE,
        )
        chair_term.status = TermStatus.COMPLETED
        chair_term.actual_end_date = date(2026, 2, 1)
        chair_term.save()
        OfficeBearerTerm.objects.create(
            term_code="TRM-CHAIR-02",
            office=OfficeTitle.CHAIRPERSON,
            member=self.clean_member,
            user=replacement_user,
            start_date=date(2026, 2, 1),
            expected_end_date=date(2028, 2, 1),
            status=TermStatus.ACTIVE,
        )
        self.chairperson.role = UserRole.MEMBER
        self.chairperson.save(update_fields=["role"])
        # Note: deleting chair_m clears the OfficeBearerTerm PROTECT on delete? Wait: Completed OfficeBearerTerm
        # is historical (`on_delete=PROTECT`!), so chair_m has protected governance history -> Archive/Purge allowed once unblocked!
        self.assertEqual(get_member_deletion_blockers(chair_m, self.super_admin), [])
        _mark_exported(chair_m)
        purge_res = purge_member_personal_data(
            member=chair_m,
            actor=self.super_admin,
            password=self.password,
            reason="Reassigned Chairperson office and purged past chair data",
            confirm_member_number=chair_m.member_number,
        )
        self.assertGreater(purge_res["total_records_kept"], 0)

        # 3. Open loan blocker -> clearing unblocks!
        open_loan = LoanApplication.objects.create(
            loan_number="LN-BLK-01",
            member=self.fin_member,
            loan_type=LoanType.EMERGENCY,
            application_date=date(2026, 1, 15),
            requested_amount=Decimal("20000.00"),
            approved_amount=Decimal("20000.00"),
            tenure_months=3,
            interest_rate_pct=Decimal("2.00"),
            status=LoanStatus.ACTIVE,
        )
        self.assertIn("OPEN_LOAN", {b["code"] for b in get_member_deletion_blockers(self.fin_member)})
        _mark_exported(self.fin_member)
        with self.assertRaises(ValidationError) as ctx:
            purge_member_personal_data(
                member=self.fin_member,
                actor=self.super_admin,
                password=self.password,
                reason="Blocked by open loan",
                confirm_member_number=self.fin_member.member_number,
            )
        self.assertIn("Open loan", str(ctx.exception))
        open_loan.status = LoanStatus.CLEARED
        open_loan.save(update_fields=["status"])

        # 4. Pending vote blocker (member hasn't voted on another member's VOTING loan) -> clears once inactive/voted
        other_voting_loan = LoanApplication.objects.create(
            loan_number="LN-VOTE-BLK",
            member=self.clean_member,
            loan_type=LoanType.EMERGENCY,
            application_date=date(2026, 2, 1),
            requested_amount=Decimal("10000.00"),
            approved_amount=Decimal("10000.00"),
            tenure_months=2,
            interest_rate_pct=Decimal("2.00"),
            status=LoanStatus.VOTING,
        )
        self.assertIn("PENDING_VOTE", {b["code"] for b in get_member_deletion_blockers(self.fin_member)})
        other_voting_loan.status = LoanStatus.REJECTED
        other_voting_loan.save(update_fields=["status"])

        # 5. Open welfare refund blocker -> refunding clears it!
        wlf = WelfareClaim.objects.create(
            claim_number="WLF-BLK-01",
            member=self.fin_member,
            event_type=WelfareEventType.SICK_MEMBER,
            beneficiary_name="Financial Member",
            event_date=date(2026, 1, 5),
            entitled_amount=Decimal("10000.00"),
            disbursed_amount=Decimal("10000.00"),
            disbursed_date=date(2026, 1, 6),
            status=WelfareClaimStatus.DISBURSED,
            submitted_by=self.fin_user,
            approved_by=replacement_user,
            disbursed_by=self.treasurer,
        )
        self.assertIn("OPEN_WELFARE_REFUND", {b["code"] for b in get_member_deletion_blockers(self.fin_member)})
        record_welfare_refund(
            claim=wlf,
            payer_member=self.fin_member,
            received_by=self.treasurer,
            amount=Decimal("10000.00"),
            refund_date=date(2026, 2, 5),
        )

        # 6. Unpaid exit refund blocker -> settling clears it!
        exit_rec = MembershipExit.objects.create(
            exit_code="EXT-BLK-01",
            member=self.fin_member,
            exit_type="RESIGNATION",
            status=ExitStatus.APPROVED_FOR_SETTLEMENT,
            effective_date=date(2026, 2, 20),
            gross_shares=Decimal("15000.00"),
            net_refund_payable=Decimal("13500.00"),
        )
        self.assertIn("UNPAID_EXIT_REFUND", {b["code"] for b in get_member_deletion_blockers(self.fin_member)})
        exit_rec.status = ExitStatus.SETTLED
        exit_rec.save(update_fields=["status"])

        # All blockers cleared -> detail page shows no blockers and purge now succeeds!
        self.assertEqual(get_member_deletion_blockers(self.fin_member, self.super_admin), [])
        _mark_exported(self.fin_member)
        ok_purge = purge_member_personal_data(
            member=self.fin_member,
            actor=self.super_admin,
            password=self.password,
            reason="All blockers resolved; completing GDPR purge",
            confirm_member_number=self.fin_member.member_number,
        )
        self.assertTrue(Member.objects.get(pk=self.fin_member.pk).is_personal_data_purged)
        self.assertGreater(ok_purge["total_records_kept"], 0)


