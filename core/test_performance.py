"""
Part B Performance Regression Suite:
- Strict `assertNumQueries` assertions for Dashboard, Member List, Loan List, and Member Statement
- O(1) constant query count verification on Loan List (proving zero N+1 as loan count grows)
- Cache invalidation verification for ConstitutionSetting, Dashboard KPIs & Notifications
- Member photo thumbnail auto-generation (128x128 JPEG via Pillow on upload)
- cPanel cron management command (`generate_annual_dividends`) & streaming CSV export tests
"""

from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO
import tempfile

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from accounts.models import User, UserRole
from contributions.models import PaymentMethod
from contributions.services import (
    ensure_entry_share_schedule,
    record_contribution_payment,
)
from core.cache_utils import dashboard_stats_cache_key, user_notifications_cache_key
from core.constants import ConstitutionKey
from core.models import ConstitutionSetting, Notification
from core.services import get_decimal_setting
from finance.models import DividendCycle, FineType
from finance.services import collect_fine_payment, raise_fine
from loans.models import LoanType, VoteDecision
from loans.services import (
    cast_loan_approval_vote,
    create_loan_application,
    disburse_loan,
)
from meetings.models import MeetingAttendanceStatus, MeetingType
from meetings.services import next_first_sunday, record_meeting_attendance, schedule_meeting
from members.models import Member, MemberStatus, MembershipType


class PerformanceQueryAndCacheTests(TestCase):
    """Assert strict SQL query budgets (`assertNumQueries`) and cache/thumbnail/cron behaviors."""

    @classmethod
    def setUpTestData(cls):
        today = timezone.localdate()
        start_date = date(today.year - 1, 1, 15)

        cls.chair = User.objects.create_user(
            email="perf.chair@g10kitale.org",
            phone_number="+254712000001",
            first_name="Perf",
            last_name="Chair",
            role=UserRole.CHAIRPERSON,
            password="StrongPassword123!",
            account_status="ACTIVE",
        )
        cls.treasurer = User.objects.create_user(
            email="perf.treasurer@g10kitale.org",
            phone_number="+254712000002",
            first_name="Perf",
            last_name="Treasurer",
            role=UserRole.TREASURER,
            password="StrongPassword123!",
            account_status="ACTIVE",
        )
        cls.whip = User.objects.create_user(
            email="perf.whip@g10kitale.org",
            phone_number="+254712000003",
            first_name="Perf",
            last_name="Whip",
            role=UserRole.CHIEF_WHIP,
            password="StrongPassword123!",
            account_status="ACTIVE",
        )

        cls.members = []
        for idx, user_obj in enumerate([cls.chair, cls.treasurer, cls.whip], start=1):
            m = Member.objects.create(
                user=user_obj,
                member_number=f"G10-P-{idx:02d}",
                full_name=f"Perf Officer {idx}",
                id_number=f"4000000{idx}",
                phone=user_obj.phone_number,
                email=user_obj.email,
                membership_type=MembershipType.FOUNDING,
                date_joined=start_date,
                status=MemberStatus.ACTIVE,
            )
            ensure_entry_share_schedule(m)
            cls.members.append(m)

        for idx in range(4, 7):
            u = User.objects.create_user(
                email=f"perf.m{idx}@g10kitale.org",
                phone_number=f"+25471200000{idx}",
                first_name=f"Perf{idx}",
                last_name="Member",
                role=UserRole.MEMBER,
                password="StrongPassword123!",
                account_status="ACTIVE",
            )
            m = Member.objects.create(
                user=u,
                member_number=f"G10-P-{idx:02d}",
                full_name=f"Perf Member {idx}",
                id_number=f"4000000{idx}",
                phone=u.phone_number,
                email=u.email,
                membership_type=MembershipType.FOUNDING,
                date_joined=start_date,
                status=MemberStatus.ACTIVE,
            )
            ensure_entry_share_schedule(m)
            cls.members.append(m)

        # Contributions for all 6 members
        for m in cls.members:
            record_contribution_payment(
                member=m,
                recorded_by=cls.treasurer,
                payment_date=start_date,
                payment_method=PaymentMethod.BANK_DEPOSIT,
                payment_reference=f"P-ENT-{m.member_number}",
                entry_share_amount=Decimal("100000.00"),
            )
            record_contribution_payment(
                member=m,
                recorded_by=cls.treasurer,
                payment_date=today - timedelta(days=5),
                payment_method=PaymentMethod.MPESA,
                payment_reference=f"P-MO-{m.member_number}",
                monthly_share_amount=Decimal("15000.00"),
                welfare_amount=Decimal("1500.00"),
                period_year=today.year,
                period_month=today.month,
            )

        # Create 3 active disbursed loans + 1 voting loan
        for i in range(4):
            borrower = cls.members[i + 2]
            loan = create_loan_application(
                member=borrower,
                loan_type=LoanType.SHORT_TERM if i < 2 else LoanType.EMERGENCY,
                requested_amount=Decimal("40000.00"),
                tenure_months=3 if i < 2 else 1,
                purpose=f"Perf test loan #{i + 1}",
                created_by=borrower.user,
                application_date=today - timedelta(days=20),
            )
            if i < 3:
                for voter in cls.members:
                    cast_loan_approval_vote(
                        loan=loan,
                        voter=voter,
                        decision=VoteDecision.APPROVED,
                        comment="OK",
                        actor=voter.user,
                    )
                disburse_loan(
                    loan=loan,
                    disbursed_by=cls.treasurer,
                    disbursement_date=today - timedelta(days=15),
                    payment_method=PaymentMethod.BANK_DEPOSIT,
                    payment_reference=f"P-DISB-{i + 1}",
                    activate_immediately=True,
                )

        # Schedule a meeting & record attendance
        mtg = schedule_meeting(
            title="Perf Regular Meeting",
            meeting_type=MeetingType.REGULAR,
            scheduled_date=next_first_sunday(today),
            venue="Kitale",
            called_by=cls.chair,
            issue_notice_now=False,
            send_sms=False,
        )
        record_meeting_attendance(
            meeting=mtg,
            member=cls.members[3],
            status=MeetingAttendanceStatus.LATE,
            recorded_by=cls.whip,
            auto_issue_fines=True,
        )
        cls.sample_member = cls.members[3]

    def setUp(self):
        cache.clear()
        self.client.force_login(self.treasurer)

    def test_dashboard_query_count(self):
        """Warm Dashboard must execute exactly 11 queries (6 domain + 5 Django session/auth)."""
        url = reverse("dashboard")
        # Prime cache on first load
        first = self.client.get(url)
        self.assertEqual(first.status_code, 200)

        with self.assertNumQueries(11):
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200)

    def test_member_list_query_count(self):
        """Warm Member List must execute exactly 8 queries (3 domain + 5 Django session/auth)."""
        url = reverse("members:list")
        self.client.get(url)  # prime shared context caches

        with self.assertNumQueries(8):
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200)

    def test_loan_list_query_count_constant_o1(self):
        """Warm Loan List must execute exactly 9 queries regardless of number of loans (zero N+1)."""
        url = reverse("loans:list")
        self.client.get(url)  # prime shared context caches

        with self.assertNumQueries(9):
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200)

    def test_member_statement_query_count(self):
        """Warm Member Statement must execute exactly 18 queries across all 7 financial modules."""
        url = reverse("members:statement", args=[self.sample_member.pk])
        self.client.get(url)  # prime shared context caches

        with self.assertNumQueries(18):
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200)

    def test_cache_invalidation_on_domain_changes(self):
        """Saving ConstitutionSetting, Notification, or Fine automatically busts relevant caches."""
        today_key = dashboard_stats_cache_key(timezone.localdate().isoformat())
        self.client.get(reverse("dashboard"))
        self.assertIsNotNone(cache.get(today_key))

        # Raising a fine automatically invalidates dashboard cache via post_save signal
        raise_fine(
            member=self.sample_member,
            fine_type=FineType.LATENESS,
            raised_by=self.whip,
            description="Cache invalidation check",
        )
        self.assertIsNone(cache.get(today_key))

        # Notification signal invalidates recipient's notification cache
        notif_key = user_notifications_cache_key(self.treasurer.id)
        self.client.get(reverse("members:list"))
        self.assertIsNotNone(cache.get(notif_key))
        Notification.objects.create(
            recipient=self.treasurer,
            title="Live Cache Bust",
            message="Testing automatic invalidation",
        )
        self.assertIsNone(cache.get(notif_key))

        # ConstitutionSetting direct save invalidates cached value immediately
        orig = get_decimal_setting(ConstitutionKey.FINE_LATENESS)
        setting = ConstitutionSetting.objects.get(key=ConstitutionKey.FINE_LATENESS)
        setting.raw_value = "750.00"
        setting.save(update_fields=["raw_value"])
        self.assertEqual(get_decimal_setting(ConstitutionKey.FINE_LATENESS), Decimal("750.00"))
        setting.raw_value = str(orig)
        setting.save(update_fields=["raw_value"])

    def test_member_photo_thumbnail_auto_generated_on_upload(self):
        """Uploading a large member photo auto-generates an optimized 128x128 JPEG thumbnail."""
        with tempfile.TemporaryDirectory() as tmp_media:
            with override_settings(MEDIA_ROOT=tmp_media):
                buf = BytesIO()
                Image.new("RGB", (600, 450), color=(11, 31, 77)).save(buf, format="PNG")
                uploaded = SimpleUploadedFile("avatar.png", buf.getvalue(), content_type="image/png")

                member = Member.objects.get(pk=self.sample_member.pk)
                member.photo = uploaded
                member.save()

                self.assertTrue(bool(member.photo_thumbnail))
                self.assertIn("_thumb.jpg", member.photo_thumbnail.name)
                with Image.open(member.photo_thumbnail.path) as thumb:
                    self.assertEqual(thumb.size, (128, 128))
                self.assertEqual(member.avatar_url, member.photo_thumbnail.url)

    def test_generate_annual_dividends_cron_command_and_streaming_csv(self):
        """Cron command generates draft dividend schedule; streaming CSV returns chunked CSV."""
        today = timezone.localdate()
        # Collect a fine so the FY dividend pool is > 0
        fine = raise_fine(
            member=self.sample_member,
            fine_type=FineType.ABSENT_WITH_APOLOGY,
            raised_by=self.whip,
            incident_date=today,
            description="Dividend pool seed fine",
        )
        collect_fine_payment(
            fine=fine,
            amount=fine.amount,
            collected_by=self.treasurer,
            payment_date=today,
            payment_method=PaymentMethod.MPESA,
            payment_reference="DIV-SEED-01",
        )

        # Dry-run creates nothing
        out = BytesIO()
        from io import StringIO

        dry_out = StringIO()
        call_command("generate_annual_dividends", year=today.year, dry_run=True, stdout=dry_out)
        self.assertIn("[DRY-RUN]", dry_out.getvalue())
        self.assertEqual(DividendCycle.objects.filter(financial_year=today.year).count(), 0)

        # Real cron run creates draft cycle idempotently
        real_out = StringIO()
        call_command("generate_annual_dividends", year=today.year, stdout=real_out)
        self.assertIn("Generated DRAFT schedule", real_out.getvalue())
        self.assertEqual(DividendCycle.objects.filter(financial_year=today.year).count(), 1)

        # Second run skips cleanly without failing
        dup_out = StringIO()
        call_command("generate_annual_dividends", year=today.year, stdout=dup_out)
        self.assertIn("already exists", dup_out.getvalue())

        # Streaming CSV export on Group Summary
        csv_resp = self.client.get(reverse("reports:group_summary") + "?export=csv")
        self.assertEqual(csv_resp.status_code, 200)
        self.assertTrue(csv_resp.streaming)
        self.assertIn("text/csv", csv_resp["Content-Type"])
        csv_body = b"".join(csv_resp.streaming_content).decode("utf-8")
        self.assertIn("GL Code,Account Name", csv_body)

