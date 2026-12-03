"""Tests for custom User model, email/phone auth, and constitutional RBAC."""

from io import StringIO

from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from accounts.models import AccountStatus, User, UserRole
from accounts.permissions import (
    PermissionCode,
    can_manage_members,
    can_manage_next_of_kin,
    can_manage_users,
    can_record_money,
    can_view_next_of_kin,
    has_role_permission,
)
from members.models import Member


class CustomUserModelTests(TestCase):
    """Tests for custom User creation, normalization, and role-group syncing."""

    def test_create_user_normalizes_email_and_kenyan_phone(self):
        user = User.objects.create_user(
            email="JANE.WANJIKU@G10.OR.KE",
            phone_number="0712 345 678",
            password="StrongPassword123!",
            first_name="Jane",
            last_name="Wanjiku",
        )
        self.assertEqual(user.email, "jane.wanjiku@g10.or.ke")
        self.assertEqual(user.phone_number, "+254712345678")
        self.assertEqual(user.role, UserRole.MEMBER)
        self.assertEqual(user.account_status, AccountStatus.PENDING)
        self.assertFalse(user.is_active)
        self.assertFalse(user.is_staff)
        self.assertTrue(user.groups.filter(name="Member").exists())

    def test_create_superuser_sets_system_admin_role(self):
        admin_user = User.objects.create_superuser(
            email="admin@g10.or.ke",
            phone_number="0700111222",
            password="AdminPassword123!",
            first_name="System",
            last_name="Admin",
        )
        self.assertEqual(admin_user.role, UserRole.SYSTEM_ADMIN)
        self.assertEqual(admin_user.account_status, AccountStatus.ACTIVE)
        self.assertTrue(admin_user.is_active)
        self.assertTrue(admin_user.is_staff)
        self.assertTrue(admin_user.is_superuser)
        self.assertTrue(admin_user.groups.filter(name="System Admin").exists())

    def test_invalid_phone_raises_validation_error(self):
        with self.assertRaises(ValidationError):
            User.objects.create_user(
                email="badphone@g10.or.ke",
                phone_number="abc-123",
                password="StrongPassword123!",
            )

    def test_updating_role_updates_synced_django_group(self):
        user = User.objects.create_user(
            email="officer@g10.or.ke",
            phone_number="0711222333",
            password="StrongPassword123!",
            role=UserRole.TREASURER,
        )
        self.assertTrue(user.groups.filter(name="Treasurer").exists())

        user.role = UserRole.SECRETARY
        user.save()
        self.assertTrue(user.groups.filter(name="Secretary").exists())
        self.assertFalse(user.groups.filter(name="Treasurer").exists())

    def test_setup_roles_command_seeds_all_seven_groups(self):
        out = StringIO()
        call_command("setup_roles", stdout=out)
        for _, label in UserRole.choices:
            self.assertTrue(Group.objects.filter(name=label).exists())


class EmailOrPhoneAuthenticationTests(TestCase):
    """Tests for logging in via email OR Kenyan phone number formats."""

    def setUp(self):
        self.password = "G10SecurePass2026!"
        self.user = User.objects.create_user(
            email="member1@g10.or.ke",
            phone_number="0722334455",
            password=self.password,
            first_name="Peter",
            last_name="Kamau",
            account_status=AccountStatus.ACTIVE,
        )

    def test_login_with_email_case_insensitive(self):
        response = self.client.post(
            reverse("login"),
            {"username": "MEMBER1@G10.OR.KE", "password": self.password},
        )
        self.assertRedirects(response, reverse("dashboard"))

    def test_login_with_local_kenyan_phone_number(self):
        response = self.client.post(
            reverse("login"),
            {"username": "0722334455", "password": self.password},
        )
        self.assertRedirects(response, reverse("dashboard"))

    def test_login_with_international_phone_number(self):
        response = self.client.post(
            reverse("login"),
            {"username": "+254722334455", "password": self.password},
        )
        self.assertRedirects(response, reverse("dashboard"))

    def test_login_with_254_without_plus_prefix(self):
        response = self.client.post(
            reverse("login"),
            {"username": "254722334455", "password": self.password},
        )
        self.assertRedirects(response, reverse("dashboard"))

    def test_login_fails_with_wrong_password(self):
        response = self.client.post(
            reverse("login"),
            {"username": "0722334455", "password": "WrongPassword!"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.wsgi_request.user.is_authenticated)

    def test_inactive_user_cannot_login(self):
        self.user.is_active = False
        self.user.save()
        response = self.client.post(
            reverse("login"),
            {"username": "member1@g10.or.ke", "password": self.password},
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.wsgi_request.user.is_authenticated)


class RolePermissionMatrixTests(TestCase):
    """Exhaustive tests verifying constitutional permission walls per role."""

    @classmethod
    def setUpTestData(cls):
        cls.users_by_role = {}
        for idx, (role_value, _) in enumerate(UserRole.choices, start=1):
            cls.users_by_role[role_value] = User.objects.create_user(
                email=f"role{idx}@g10.or.ke",
                phone_number=f"071000000{idx}",
                password="RolePassword123!",
                first_name=role_value.title(),
                last_name="Officer",
                role=role_value,
                account_status=AccountStatus.ACTIVE,
            )
        cls.target_member = Member.objects.create(
            user=cls.users_by_role[UserRole.MEMBER],
            full_name="Ordinary Member",
            id_number="30000001",
            phone="0799000001",
            email="ordinary@g10.or.ke",
        )

    def test_only_treasurer_can_record_money(self):
        for role_value, user in self.users_by_role.items():
            if role_value == UserRole.TREASURER:
                self.assertTrue(can_record_money(user))
            else:
                self.assertFalse(
                    can_record_money(user),
                    f"Role {role_value} should NOT be allowed to record money.",
                )

    def test_only_secretary_and_owner_can_access_next_of_kin(self):
        for role_value, user in self.users_by_role.items():
            expected = role_value in {UserRole.SECRETARY, UserRole.MEMBER}
            self.assertEqual(
                can_view_next_of_kin(user, self.target_member),
                expected,
                f"Unexpected NextOfKin view permission for {role_value}.",
            )
            self.assertEqual(
                can_manage_next_of_kin(user, self.target_member),
                expected,
                f"Unexpected NextOfKin manage permission for {role_value}.",
            )

    def test_single_role_constitutional_permissions(self):
        # Chief Whip: attendance & fines
        for role_value, user in self.users_by_role.items():
            self.assertEqual(
                has_role_permission(user, PermissionCode.RECORD_ATTENDANCE_AND_FINES),
                role_value == UserRole.CHIEF_WHIP,
            )
            # Auditor: audit books
            self.assertEqual(
                has_role_permission(user, PermissionCode.AUDIT_BOOKS),
                role_value == UserRole.AUDITOR,
            )
            # Chairperson: emergency meeting
            self.assertEqual(
                has_role_permission(user, PermissionCode.CALL_EMERGENCY_MEETING),
                role_value == UserRole.CHAIRPERSON,
            )
            # System Admin: user & role management
            self.assertEqual(
                can_manage_users(user),
                role_value == UserRole.SYSTEM_ADMIN,
            )

    def test_manage_members_allowed_for_chair_secretary_and_admin_only(self):
        allowed = {UserRole.CHAIRPERSON, UserRole.SECRETARY, UserRole.SYSTEM_ADMIN}
        for role_value, user in self.users_by_role.items():
            self.assertEqual(can_manage_members(user), role_value in allowed)


class AccountViewsTests(TestCase):
    """Tests for account profile and System Admin user management views."""

    def setUp(self):
        self.admin_user = User.objects.create_user(
            email="sysadmin@g10.or.ke",
            phone_number="0701111111",
            password="Password123!",
            first_name="Sys",
            last_name="Admin",
            role=UserRole.SYSTEM_ADMIN,
            account_status=AccountStatus.ACTIVE,
        )
        self.treasurer = User.objects.create_user(
            email="treasurer@g10.or.ke",
            phone_number="0702222222",
            password="Password123!",
            first_name="Grace",
            last_name="Mutua",
            role=UserRole.TREASURER,
            account_status=AccountStatus.ACTIVE,
        )

    def test_profile_view_shows_role_and_permissions(self):
        self.client.force_login(self.treasurer)
        response = self.client.get(reverse("accounts:profile"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Treasurer")
        self.assertContains(response, "Record financial collections")

    def test_user_management_restricted_to_system_admin(self):
        self.client.force_login(self.treasurer)
        self.assertEqual(self.client.get(reverse("accounts:user_list")).status_code, 403)
        self.assertEqual(self.client.get(reverse("accounts:user_create")).status_code, 403)

        self.client.force_login(self.admin_user)
        self.assertEqual(self.client.get(reverse("accounts:user_list")).status_code, 200)
        self.assertEqual(self.client.get(reverse("accounts:user_create")).status_code, 200)
