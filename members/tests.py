"""Tests for Member profiles, confidential NextOfKin access, search/filters, and statements."""

import tempfile
from decimal import Decimal
from io import BytesIO

from django.contrib.admin.sites import AdminSite
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from PIL import Image

from accounts.models import User, UserRole
from members.admin import NextOfKinAdmin
from members.models import (
    Member,
    MemberStatus,
    MembershipType,
    NextOfKin,
    RelationshipChoices,
)


def _create_test_image(name: str = "test.png", color=(15, 76, 58)) -> SimpleUploadedFile:
    """Create a valid in-memory PNG upload for testing ImageFields."""
    buffer = BytesIO()
    img = Image.new("RGB", (60, 60), color=color)
    img.save(buffer, format="PNG")
    buffer.seek(0)
    return SimpleUploadedFile(name, buffer.read(), content_type="image/png")


class MemberModelTests(TestCase):
    """Tests for Member fields, numbering, Decimal constitutional rules, and uploads."""

    def test_auto_generates_sequential_member_numbers(self):
        m1 = Member.objects.create(
            full_name="Alice Wanjala",
            id_number="22000001",
            phone="0711000001",
            email="ALICE@G10.OR.KE",
            membership_type=MembershipType.FOUNDING,
        )
        m2 = Member.objects.create(
            full_name="Brian Barasa",
            id_number="22000002",
            phone="0711000002",
            email="brian@g10.or.ke",
            membership_type=MembershipType.JOINING,
        )
        self.assertEqual(m1.member_number, "G10-001")
        self.assertEqual(m2.member_number, "G10-002")
        self.assertEqual(m1.email, "alice@g10.or.ke")
        self.assertEqual(m1.phone, "+254711000001")

    def test_founding_vs_joining_constitutional_decimal_obligations(self):
        founder = Member.objects.create(
            full_name="Founding Member",
            id_number="22000010",
            phone="0711000010",
            email="founder@g10.or.ke",
            membership_type=MembershipType.FOUNDING,
        )
        joiner = Member.objects.create(
            full_name="Joining Member",
            id_number="22000011",
            phone="0711000011",
            email="joiner@g10.or.ke",
            membership_type=MembershipType.JOINING,
        )
        self.assertEqual(founder.entry_share_required, Decimal("100000.00"))
        self.assertEqual(founder.joining_deposit_required, Decimal("0.00"))
        self.assertEqual(founder.entry_share_payment_months, 3)

        self.assertEqual(joiner.entry_share_required, Decimal("500000.00"))
        self.assertEqual(joiner.joining_deposit_required, Decimal("200000.00"))
        self.assertEqual(joiner.entry_share_payment_months, 5)

    def test_all_member_statuses_supported(self):
        expected = {"ACTIVE", "SUSPENDED", "RESIGNED", "EXPELLED", "DECEASED", "ARCHIVED"}
        self.assertEqual(set(MemberStatus.values), expected)

    def test_photo_and_signature_image_upload(self):
        with tempfile.TemporaryDirectory() as tmp_media:
            with override_settings(MEDIA_ROOT=tmp_media):
                member = Member.objects.create(
                    full_name="Photo Signature Member",
                    id_number="22000099",
                    phone="0711000099",
                    email="media@g10.or.ke",
                    photo=_create_test_image("photo.png"),
                    signature=_create_test_image("sig.png", color=(0, 0, 0)),
                )
                self.assertTrue(bool(member.photo))
                self.assertTrue(bool(member.signature))


class NextOfKinModelTests(TestCase):
    """Tests for NextOfKin Decimal allocation rules."""

    def setUp(self):
        self.member = Member.objects.create(
            full_name="David Kipchoge",
            id_number="23000001",
            phone="0722000001",
            email="david@g10.or.ke",
        )

    def test_total_allocation_cannot_exceed_100_percent(self):
        nok1 = NextOfKin(
            member=self.member,
            full_name="Mary Kipchoge",
            relationship=RelationshipChoices.SPOUSE,
            phone="0722000002",
            allocation_percentage=Decimal("60.00"),
        )
        nok1.full_clean()
        nok1.save()

        nok_valid = NextOfKin(
            member=self.member,
            full_name="Samuel Kipchoge",
            relationship=RelationshipChoices.CHILD,
            phone="0722000003",
            allocation_percentage=Decimal("40.00"),
            is_primary=False,
        )
        nok_valid.full_clean()
        nok_valid.save()

        nok_excess = NextOfKin(
            member=self.member,
            full_name="Extra Nominee",
            relationship=RelationshipChoices.SIBLING,
            phone="0722000004",
            allocation_percentage=Decimal("10.00"),
            is_primary=False,
        )
        with self.assertRaises(ValidationError):
            nok_excess.full_clean()


class MembersViewsAndPermissionsTests(TestCase):
    """Integration tests for member list, search/filters, CRUD, NextOfKin confidentiality, and statements."""

    @classmethod
    def setUpTestData(cls):
        cls.roles = {}
        for idx, (role_value, _) in enumerate(UserRole.choices, start=1):
            cls.roles[role_value] = User.objects.create_user(
                email=f"{role_value.lower()}@g10.or.ke",
                phone_number=f"073000000{idx}",
                password="Password123!",
                first_name=role_value.title(),
                last_name="User",
                role=role_value,
                account_status="ACTIVE",
            )

        cls.other_member_user = User.objects.create_user(
            email="member_two@g10.or.ke",
            phone_number="0730000099",
            password="Password123!",
            first_name="Second",
            last_name="Member",
            role=UserRole.MEMBER,
            account_status="ACTIVE",
        )

        cls.member_one = Member.objects.create(
            user=cls.roles[UserRole.MEMBER],
            member_number="G10-001",
            full_name="Esther Chebet",
            id_number="24000001",
            phone="0740000001",
            email="esther@g10.or.ke",
            membership_type=MembershipType.FOUNDING,
            status=MemberStatus.ACTIVE,
        )
        cls.member_two = Member.objects.create(
            user=cls.other_member_user,
            member_number="G10-002",
            full_name="Felix Simiyu",
            id_number="24000002",
            phone="0740000002",
            email="felix@g10.or.ke",
            membership_type=MembershipType.JOINING,
            status=MemberStatus.SUSPENDED,
        )
        cls.nok = NextOfKin.objects.create(
            member=cls.member_one,
            full_name="Confidential Spouse Nominee",
            relationship=RelationshipChoices.SPOUSE,
            phone="0740999888",
            allocation_percentage=Decimal("100.00"),
            recorded_by=cls.roles[UserRole.SECRETARY],
        )

    def test_member_list_requires_login(self):
        response = self.client.get(reverse("members:list"))
        self.assertRedirects(response, f"{reverse('login')}?next={reverse('members:list')}")

    def test_member_list_search_and_filters(self):
        self.client.force_login(self.roles[UserRole.SECRETARY])

        # Search by name
        resp = self.client.get(reverse("members:list"), {"q": "Esther"})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Esther Chebet")
        self.assertNotContains(resp, "Felix Simiyu")

        # Search by ID number
        resp = self.client.get(reverse("members:list"), {"q": "24000002"})
        self.assertContains(resp, "Felix Simiyu")
        self.assertNotContains(resp, "Esther Chebet")

        # Filter by status
        resp = self.client.get(reverse("members:list"), {"status": MemberStatus.SUSPENDED})
        self.assertContains(resp, "Felix Simiyu")
        self.assertNotContains(resp, "Esther Chebet")

        # Filter by membership_type
        resp = self.client.get(
            reverse("members:list"), {"membership_type": MembershipType.FOUNDING}
        )
        self.assertContains(resp, "Esther Chebet")
        self.assertNotContains(resp, "Felix Simiyu")

    def test_member_add_and_edit_permissions(self):
        # Allowed roles
        for role_value in (UserRole.SECRETARY, UserRole.CHAIRPERSON, UserRole.SYSTEM_ADMIN):
            self.client.force_login(self.roles[role_value])
            self.assertEqual(self.client.get(reverse("members:create")).status_code, 200)
            self.assertEqual(
                self.client.get(
                    reverse("members:update", kwargs={"pk": self.member_one.pk})
                ).status_code,
                200,
            )

        # Forbidden roles
        for role_value in (
            UserRole.TREASURER,
            UserRole.CHIEF_WHIP,
            UserRole.AUDITOR,
            UserRole.MEMBER,
        ):
            self.client.force_login(self.roles[role_value])
            self.assertEqual(self.client.get(reverse("members:create")).status_code, 403)
            self.assertEqual(
                self.client.get(
                    reverse("members:update", kwargs={"pk": self.member_one.pk})
                ).status_code,
                403,
            )

    def test_secretary_can_create_member_with_photo_and_signature(self):
        self.client.force_login(self.roles[UserRole.SECRETARY])
        with tempfile.TemporaryDirectory() as tmp_media:
            with override_settings(MEDIA_ROOT=tmp_media):
                response = self.client.post(
                    reverse("members:create"),
                    {
                        "member_number": "",
                        "full_name": "Hannah Wekesa",
                        "id_number": "24000003",
                        "phone": "0740000003",
                        "email": "hannah@g10.or.ke",
                        "date_joined": "2026-01-15",
                        "membership_type": MembershipType.JOINING,
                        "status": MemberStatus.ACTIVE,
                        "photo": _create_test_image("hannah.png"),
                        "signature": _create_test_image("hannah_sig.png"),
                    },
                )
                self.assertEqual(response.status_code, 302)
                created = Member.objects.get(email="hannah@g10.or.ke")
                self.assertEqual(created.member_number, "G10-003")
                self.assertEqual(created.created_by, self.roles[UserRole.SECRETARY])
                self.assertTrue(bool(created.photo))
                self.assertTrue(bool(created.signature))

    def test_next_of_kin_confidentiality_on_detail_and_crud_views(self):
        detail_url = reverse("members:detail", kwargs={"pk": self.member_one.pk})
        nok_add_url = reverse("members:nok_create", kwargs={"member_pk": self.member_one.pk})
        nok_edit_url = reverse(
            "members:nok_update",
            kwargs={"member_pk": self.member_one.pk, "pk": self.nok.pk},
        )
        nok_del_url = reverse(
            "members:nok_delete",
            kwargs={"member_pk": self.member_one.pk, "pk": self.nok.pk},
        )

        # 1. Secretary and the Member themselves CAN view & manage Next of Kin
        for authorized_user in (self.roles[UserRole.SECRETARY], self.roles[UserRole.MEMBER]):
            self.client.force_login(authorized_user)
            detail_resp = self.client.get(detail_url)
            self.assertEqual(detail_resp.status_code, 200)
            self.assertContains(detail_resp, "Confidential Spouse Nominee")
            self.assertContains(detail_resp, "+254740999888")
            self.assertEqual(self.client.get(nok_add_url).status_code, 200)
            self.assertEqual(self.client.get(nok_edit_url).status_code, 200)
            self.assertEqual(self.client.get(nok_del_url).status_code, 200)

        # 2. ALL other roles (including Chairperson, Treasurer, Chief Whip, Auditor,
        #    another Member, and System Admin) CANNOT see or access Next of Kin
        unauthorized_users = [
            self.roles[UserRole.CHAIRPERSON],
            self.roles[UserRole.TREASURER],
            self.roles[UserRole.CHIEF_WHIP],
            self.roles[UserRole.AUDITOR],
            self.roles[UserRole.SYSTEM_ADMIN],
            self.other_member_user,
        ]
        for user in unauthorized_users:
            self.client.force_login(user)
            detail_resp = self.client.get(detail_url)
            self.assertEqual(detail_resp.status_code, 200)
            self.assertNotContains(detail_resp, "Confidential Spouse Nominee")
            self.assertNotContains(detail_resp, "+254740999888")
            self.assertIsNone(detail_resp.context["next_of_kin_list"])

            self.assertEqual(self.client.get(nok_add_url).status_code, 403)
            self.assertEqual(self.client.get(nok_edit_url).status_code, 403)
            self.assertEqual(self.client.get(nok_del_url).status_code, 403)

    def test_next_of_kin_admin_restricted_to_secretary(self):
        nok_admin = NextOfKinAdmin(NextOfKin, AdminSite())
        rf = RequestFactory()

        sec_req = rf.get("/admin/members/nextofkin/")
        sec_req.user = self.roles[UserRole.SECRETARY]
        self.assertTrue(nok_admin.has_module_permission(sec_req))
        self.assertTrue(nok_admin.has_view_permission(sec_req, self.nok))

        admin_req = rf.get("/admin/members/nextofkin/")
        admin_req.user = self.roles[UserRole.SYSTEM_ADMIN]
        self.assertFalse(nok_admin.has_module_permission(admin_req))
        self.assertFalse(nok_admin.has_view_permission(admin_req, self.nok))

    def test_member_statement_placeholder_permissions_and_treasurer_marker(self):
        stmt_url = reverse("members:statement", kwargs={"pk": self.member_one.pk})

        # Owner, Treasurer, Auditor, Chairperson, Secretary, System Admin -> 200 OK
        allowed_users = [
            self.roles[UserRole.MEMBER],
            self.roles[UserRole.TREASURER],
            self.roles[UserRole.AUDITOR],
            self.roles[UserRole.CHAIRPERSON],
            self.roles[UserRole.SECRETARY],
            self.roles[UserRole.SYSTEM_ADMIN],
        ]
        for user in allowed_users:
            self.client.force_login(user)
            resp = self.client.get(stmt_url)
            self.assertEqual(resp.status_code, 200, f"Expected 200 for {user.role}")
            self.assertContains(resp, "Member Financial Statement")
            self.assertContains(resp, "Ksh 0.00")

            # Only Treasurer sees the Record Money action control
            if user.role == UserRole.TREASURER:
                self.assertContains(resp, "Record Money")
            else:
                self.assertNotContains(resp, "Record Money")

        # Another ordinary member and Chief Whip -> 403 Forbidden
        for denied_user in (self.other_member_user, self.roles[UserRole.CHIEF_WHIP]):
            self.client.force_login(denied_user)
            self.assertEqual(self.client.get(stmt_url).status_code, 403)

    def test_ten_member_cap_enforced_until_two_thirds_constitutional_amendment(self):
        from datetime import date

        from core.constants import ConstitutionKey
        from core.models import ConstitutionSetting

        # Fill up to exactly 10 active members
        slot = 1
        while Member.objects.filter(status=MemberStatus.ACTIVE).count() < 10:
            m = Member(
                full_name=f"Member Slot {slot}",
                id_number=f"350000{slot:02d}",
                phone=f"+2547990000{slot:02d}",
                email=f"slot{slot}@g10.or.ke",
                status=MemberStatus.ACTIVE,
            )
            m.full_clean()
            m.save()
            slot += 1
        self.assertEqual(Member.objects.filter(status=MemberStatus.ACTIVE).count(), 10)

        # 11th active member MUST fail model validation under default MAX_MEMBER_LIMIT = 10
        eleventh = Member(
            full_name="Eleventh Member Blocked",
            id_number="35000011",
            phone="+254799000011",
            email="slot11@g10.or.ke",
            status=MemberStatus.ACTIVE,
        )
        with self.assertRaises(ValidationError) as ctx:
            eleventh.full_clean()
        self.assertIn("MAX_MEMBER_LIMIT", str(ctx.exception))

        # After a 2/3 constitutional amendment expanding MAX_MEMBER_LIMIT to 12, 11th is permitted
        setting = ConstitutionSetting.objects.get(key=ConstitutionKey.MAX_MEMBER_LIMIT)
        setting.amend(
            new_value="12",
            meeting_reference="AGM 2026 Expansion Vote",
            amendment_date=date(2026, 11, 22),
            approved_by=self.roles[UserRole.CHAIRPERSON],
            total_eligible_members=10,
            votes_in_favor=7,
            votes_against=3,
            registrar_approved=True,
        )
        eleventh.full_clean()
        eleventh.save()
        self.assertEqual(Member.objects.filter(status=MemberStatus.ACTIVE).count(), 11)

