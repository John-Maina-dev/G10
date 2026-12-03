"""
Tests for G-10 Launch Readiness:
- Group logo SVG, flash-free Light/Dark theme switcher & responsive layout hooks
- Unauthenticated `/health/` liveness probe
- 10-member CSV & Excel (`.xlsx`) data import command (`import_g10_members`):
  dry-run rollback, full 10-member onboarding, Fernet-encrypted Next of Kin,
  opening receipts, 4 I&M Bank signatories, 4 office bearer terms,
  `--update-existing` idempotency, constitutional 10-member cap, and audit log.
"""

import csv
from decimal import Decimal
from pathlib import Path
import tempfile

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import TestCase
from django.urls import reverse
import openpyxl

from accounts.models import User, UserRole
from contributions.models import ContributionReceipt
from core.audit import verify_audit_log_chain
from core.models import AuditCategory, AuditLog
from finance.accounting_models import MainBankSignatory
from governance.leadership_models import OfficeBearerTerm
from members.models import Member, NextOfKin


class G10LaunchAndImportTests(TestCase):
    """End-to-end verification of UI polish, healthcheck, and 10-member onboarding import."""

    def test_01_ui_logo_theme_toggle_and_healthcheck(self):
        # 1. Healthcheck endpoint returns 200 OK JSON without requiring authentication
        health_resp = self.client.get(reverse("health_check"))
        self.assertEqual(health_resp.status_code, 200)
        self.assertEqual(health_resp.get("Cache-Control"), "no-store")
        payload = health_resp.json()
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["database"], "ok")
        self.assertEqual(payload["group"], "G-10 Self Help Group")

        # 2. Login page displays official G-10 SVG crest, favicon, and Light/Dark toggle
        login_resp = self.client.get(reverse("login"))
        self.assertEqual(login_resp.status_code, 200)
        self.assertContains(login_resp, "img/g10-logo.svg")
        self.assertContains(login_resp, "img/favicon.svg")
        self.assertContains(login_resp, "data-g10-theme-toggle")
        self.assertContains(login_resp, "data-bs-theme")

        # 3. Authenticated workspace renders official logo, responsive offcanvas & theme toggle
        user = User.objects.create_user(
            email="ui.check@g10.co.ke",
            password="UiCheckPass!2026",
            first_name="UI",
            last_name="Checker",
            phone_number="+254700009901",
            role=UserRole.MEMBER,
            account_status="ACTIVE",
        )
        self.client.force_login(user)
        dash_resp = self.client.get(reverse("dashboard"))
        self.assertEqual(dash_resp.status_code, 200)
        self.assertContains(dash_resp, "img/g10-logo.svg")
        self.assertContains(dash_resp, "data-g10-theme-toggle")
        self.assertContains(dash_resp, "g10Sidebar")
        self.assertContains(dash_resp, "g10-notif-menu")

    def test_02_import_10_members_dry_run_commit_idempotency_and_cap(self):
        template_csv = Path(settings.BASE_DIR) / "data" / "g10_members_template.csv"
        self.assertTrue(template_csv.exists(), "Shipped 10-member CSV template must exist")

        with tempfile.TemporaryDirectory(prefix="g10_import_test_") as tmp_dir:
            tmp_path = Path(tmp_dir)

            # 1. --generate-template produces valid CSV with expected columns
            gen_csv = tmp_path / "blank_template.csv"
            call_command("import_g10_members", generate_template=str(gen_csv), verbosity=0)
            self.assertTrue(gen_csv.exists())
            with gen_csv.open("r", encoding="utf-8") as fh:
                headers = next(csv.reader(fh))
            self.assertIn("member_number", headers)
            self.assertIn("nok_id_number", headers)
            self.assertIn("bank_signatory_seat", headers)

            # 2. --dry-run validates all 10 rows and rolls back cleanly (0 records created)
            call_command("import_g10_members", str(template_csv), dry_run=True, verbosity=0)
            self.assertEqual(Member.objects.count(), 0)
            self.assertEqual(User.objects.count(), 0)

            # 3. Live commit imports all 10 members, accounts, encrypted NOK, balances, signatories & terms
            cred_csv = tmp_path / "creds.csv"
            call_command(
                "import_g10_members",
                str(template_csv),
                credentials_out=str(cred_csv),
                verbosity=0,
            )

            self.assertEqual(Member.objects.count(), 10)
            self.assertEqual(User.objects.count(), 10)
            self.assertEqual(NextOfKin.objects.count(), 10)
            self.assertEqual(ContributionReceipt.objects.count(), 10)
            self.assertEqual(MainBankSignatory.objects.filter(is_active=True).count(), 4)
            self.assertEqual(OfficeBearerTerm.objects.count(), 4)

            # Verify Treasurer total opening receipts = 10 * (100,000 + 15,000 + 1,500) = 1,165,000.00
            total_receipts = sum(
                (r.total_amount for r in ContributionReceipt.objects.all()), Decimal("0.00")
            )
            self.assertEqual(total_receipts, Decimal("1165000.00"))

            # Verify confidential Next of Kin ID numbers are Fernet-encrypted at rest in raw DB
            with connection.cursor() as cursor:
                cursor.execute("SELECT id_number FROM members_nextofkin")
                raw_ids = [row[0] for row in cursor.fetchall()]
            self.assertEqual(len(raw_ids), 10)
            for raw_id in raw_ids:
                self.assertTrue(raw_id.startswith("enc:v1:"), f"Expected encrypted ciphertext, got {raw_id!r}")

            # Verify exported temporary credentials CSV works for real authentication
            self.assertTrue(cred_csv.exists())
            with cred_csv.open("r", encoding="utf-8") as fh:
                creds = list(csv.DictReader(fh))
            self.assertEqual(len(creds), 10)
            first_cred = creds[0]
            self.assertTrue(
                self.client.login(
                    username=first_cred["email"],
                    password=first_cred["temporary_password"],
                )
            )
            self.client.logout()

            # Verify immutable AuditLog entry & intact hash chain
            self.assertTrue(
                AuditLog.objects.filter(
                    category=AuditCategory.GOVERNANCE, action="MEMBERS_BULK_IMPORTED"
                ).exists()
            )
            self.assertTrue(verify_audit_log_chain()["is_valid"])

            # 4. Idempotent re-run with --update-existing creates zero duplicate rows/receipts
            call_command(
                "import_g10_members",
                str(template_csv),
                update_existing=True,
                verbosity=0,
            )
            self.assertEqual(Member.objects.count(), 10)
            self.assertEqual(ContributionReceipt.objects.count(), 10)
            self.assertEqual(MainBankSignatory.objects.filter(is_active=True).count(), 4)
            self.assertEqual(OfficeBearerTerm.objects.count(), 4)

            # 5. Attempting to import an 11th active member is blocked by MAX_MEMBER_LIMIT = 10
            eleventh_csv = tmp_path / "eleventh.csv"
            with eleventh_csv.open("w", encoding="utf-8", newline="") as fh:
                writer = csv.writer(fh)
                writer.writerow(["member_number", "full_name", "id_number", "phone", "email", "role"])
                writer.writerow(
                    ["G10-011", "Eleventh Member", "24100011", "+254712100011", "member11@g10-kitale.or.ke", "MEMBER"]
                )
            with self.assertRaises(CommandError) as ctx:
                call_command("import_g10_members", str(eleventh_csv), verbosity=0)
            self.assertIn("MAX_MEMBER_LIMIT", str(ctx.exception))
            self.assertEqual(Member.objects.count(), 10)

    def test_03_import_excel_xlsx_workbook(self):
        with tempfile.TemporaryDirectory(prefix="g10_xlsx_test_") as tmp_dir:
            xlsx_path = Path(tmp_dir) / "members.xlsx"
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.append(
                [
                    "member_number",
                    "full_name",
                    "id_number",
                    "phone",
                    "email",
                    "date_joined",
                    "membership_type",
                    "role",
                    "nok_full_name",
                    "nok_relationship",
                    "nok_id_number",
                    "nok_phone",
                ]
            )
            ws.append(
                [
                    "G10-X01",
                    "Excel Imported Chair",
                    "29000001",
                    "0712990001",
                    "xlsx.chair@g10-kitale.or.ke",
                    "2019-04-28",
                    "FOUNDING",
                    "CHAIRPERSON",
                    "Excel Spouse",
                    "SPOUSE",
                    "29000099",
                    "0722990001",
                ]
            )
            wb.save(xlsx_path)

            call_command("import_g10_members", str(xlsx_path), verbosity=0)
            mbr = Member.objects.get(member_number="G10-X01")
            self.assertEqual(mbr.full_name, "Excel Imported Chair")
            self.assertEqual(mbr.phone, "+254712990001")
            nok = mbr.next_of_kin.first()
            self.assertIsNotNone(nok)
            self.assertEqual(nok.id_number, "29000099")

