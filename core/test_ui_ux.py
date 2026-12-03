"""Tests covering Part A Modern UI/UX, zero-CDN vendored assets, HTMX endpoints & PWA basics."""

import json
from datetime import date
from pathlib import Path

from django.conf import settings
from django.test import TestCase
from django.urls import reverse

from accounts.models import User, UserRole
from core.models import Notification
from members.models import Member, MemberStatus, MembershipType


class PartAModernUIUXTests(TestCase):
    """Verify vendored assets, Navy/White layout, HTMX interactions, search privacy & PWA."""

    def setUp(self):
        self.treasurer = User.objects.create_user(
            email="ui.treasurer@g10kitale.org",
            phone_number="+254711000101",
            first_name="UI",
            last_name="Treasurer",
            role=UserRole.TREASURER,
            password="StrongPassword123!",
            account_status="ACTIVE",
        )
        self.member_user = User.objects.create_user(
            email="ui.member@g10kitale.org",
            phone_number="+254711000102",
            first_name="UI",
            last_name="Member",
            role=UserRole.MEMBER,
            password="StrongPassword123!",
            account_status="ACTIVE",
        )
        self.member = Member.objects.create(
            user=self.member_user,
            member_number="G10-UI-01",
            full_name="Amina Kitale",
            id_number="99887766",
            phone="+254711000102",
            email="ui.member@g10kitale.org",
            membership_type=MembershipType.FOUNDING,
            date_joined=date(2025, 1, 1),
            status=MemberStatus.ACTIVE,
        )

    def test_all_vendored_static_assets_and_pwa_icons_exist(self):
        static_root = Path(settings.BASE_DIR) / "static"
        required = [
            "vendor/bootstrap/bootstrap.min.css",
            "vendor/bootstrap/bootstrap.bundle.min.js",
            "vendor/bootstrap-icons/bootstrap-icons.min.css",
            "vendor/fonts/inter/inter.css",
            "vendor/chartjs/chart.umd.min.js",
            "vendor/htmx/htmx.min.js",
            "css/g10.css",
            "js/g10.js",
            "img/g10-logo.svg",
            "img/favicon.svg",
            "img/g10-logo-192.png",
            "img/g10-logo-512.png",
            "manifest.webmanifest",
        ]
        for rel in required:
            self.assertTrue((static_root / rel).exists(), f"Missing vendored asset: {rel}")

    def test_zero_external_cdn_on_login_and_dashboard(self):
        login_resp = self.client.get(reverse("login"))
        self.assertEqual(login_resp.status_code, 200)
        login_html = login_resp.content.decode()
        self.assertNotIn("cdn.jsdelivr.net", login_html)
        self.assertNotIn("fonts.googleapis.com", login_html)
        self.assertIn("manifest.webmanifest", login_html)

        self.client.force_login(self.treasurer)
        dash_resp = self.client.get(reverse("dashboard"))
        self.assertEqual(dash_resp.status_code, 200)
        dash_html = dash_resp.content.decode()
        self.assertNotIn("cdn.jsdelivr.net", dash_html)
        self.assertNotIn("fonts.googleapis.com", dash_html)
        self.assertIn("g10-chart-contributions", dash_html)
        self.assertIn("g10-chart-loans", dash_html)
        self.assertIn("g10-chart-attendance", dash_html)
        self.assertIn("g10-bottom-nav", dash_html)
        self.assertIn("Recent Activity Feed", dash_html)
        self.assertIn("Total Arrears", dash_html)

    def test_pwa_service_worker_served_from_root(self):
        resp = self.client.get(reverse("service_worker"))
        self.assertEqual(resp.status_code, 200)
        self.assertIn("javascript", resp["Content-Type"])
        self.assertEqual(resp["Service-Worker-Allowed"], "/")

    def test_global_search_htmx_and_id_number_privacy(self):
        self.client.force_login(self.member_user)
        # Ordinary member finds by name
        ok_resp = self.client.get(
            reverse("global_search"),
            {"q": "Amina"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(ok_resp.status_code, 200)
        self.assertContains(ok_resp, "Amina Kitale")

        # Ordinary member CANNOT search by National ID number
        blocked_resp = self.client.get(
            reverse("global_search"),
            {"q": "99887766"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(blocked_resp.status_code, 200)
        self.assertNotContains(blocked_resp, "Amina Kitale")

    def test_htmx_notifications_dropdown_and_mark_read_toast(self):
        notif = Notification.objects.create(
            recipient=self.treasurer,
            title="Test Alert",
            message="Monthly contribution due",
        )
        self.client.force_login(self.treasurer)
        drop_resp = self.client.get(
            reverse("core:notifications_dropdown"),
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(drop_resp.status_code, 200)
        self.assertContains(drop_resp, "Test Alert")

        mark_resp = self.client.post(
            reverse("core:notification_mark_read", args=[notif.pk]),
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(mark_resp.status_code, 200)
        self.assertIn("HX-Trigger", mark_resp)
        trigger = json.loads(mark_resp["HX-Trigger"])
        self.assertIn("g10:toast", trigger)
        notif.refresh_from_db()
        self.assertTrue(notif.is_read)

    def test_htmx_member_list_and_loan_list_partial_swaps(self):
        self.client.force_login(self.treasurer)
        m_resp = self.client.get(
            reverse("members:list"),
            {"q": "Amina", "sort": "-full_name"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(m_resp.status_code, 200)
        html = m_resp.content.decode()
        self.assertNotIn("<!DOCTYPE html>", html)
        self.assertIn("Amina Kitale", html)

        l_resp = self.client.get(
            reverse("loans:list"),
            {"sort": "loan_number"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(l_resp.status_code, 200)
        self.assertNotIn("<!DOCTYPE html>", l_resp.content.decode())

