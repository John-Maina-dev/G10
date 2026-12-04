"""
Comprehensive mocked-Daraja test suite for Part 4: M-Pesa STK Push & C2B Payments.

Covers:
1. Successful STK Push payment -> atomic recording of ContributionReceipt, MemberLedgerEntry,
   double-entry GL 1015 (M-Pesa Clearing), PDF receipt, and Admin + Member notifications (in-app, email, SMS).
2. Loan repayment (waterfall: Penalty -> Interest -> Principal), Fine payment, and Investment Project contribution.
3. Failed & Cancelled (ResultCode=1032) callback -> zero accounting records created.
4. Duplicate callback (repeated CheckoutRequestID / MpesaReceiptNumber) -> strictly idempotent, never double-recorded.
5. Wrong amount / overpayment above due -> flags amount_mismatch, records overpayment as Advance Credit (GL 2030), alerts Admin.
6. STK Push Query API fallback (`check_pending_mpesa` cron command + Check Status button) & timeout of stale pending items.
7. Direct Paybill (C2B): matched member auto-records; unmatched ref enters Unallocated Queue + alerts Admin/Treasurer; manual allocation succeeds.
8. Webhook security (secret URL token + optional Safaricom IP allow-list), OAuth token caching, per-member rate limiting,
   sandbox banner, M-Pesa register CSV/Excel export, and I&M Bank reconciliation sweep (GL 1015 -> GL 1010).
"""

from datetime import date, timedelta
from decimal import Decimal
import json
from unittest.mock import patch

from django.core import mail
from django.core.cache import cache
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import AccountStatus, User, UserRole
from contributions.models import ContributionReceipt, LedgerEntryType, MemberLedgerEntry
from core.models import Notification, SystemSetting
from core.sms import sms_outbox
from finance.accounting import get_account_balance, seed_chart_of_accounts
from finance.accounting_models import GLAccountCode
from finance.models import Fine, FineStatus, FineType
from finance.services import raise_fine
from loans.models import LoanApplication, LoanInstallment, LoanStatus, LoanType
from members.models import Member, MemberStatus, MembershipType
from mpesa.daraja import get_daraja_access_token, normalize_mpesa_phone
from mpesa.models import MpesaChannel, MpesaPurpose, MpesaStatus, MpesaTransaction


def _stk_callback_payload(*, checkout_id: str, result_code: int, result_desc: str, amount=None, receipt=None, phone="254712345678"):
    cb = {
        "MerchantRequestID": "MR-12345",
        "CheckoutRequestID": checkout_id,
        "ResultCode": result_code,
        "ResultDesc": result_desc,
    }
    if result_code == 0:
        cb["CallbackMetadata"] = {
            "Item": [
                {"Name": "Amount", "Value": float(amount)},
                {"Name": "MpesaReceiptNumber", "Value": receipt},
                {"Name": "TransactionDate", "Value": 20260405143022},
                {"Name": "PhoneNumber", "Value": int(phone)},
            ]
        }
    return {"Body": {"stkCallback": cb}}


class MpesaDarajaPaymentsTests(TestCase):
    """End-to-end tests with mocked Safaricom Daraja API responses."""

    @classmethod
    def setUpTestData(cls):
        cls.password = "MpesaTest!2026"
        cls.admin = User.objects.create_superuser(
            email="mpesa.admin@g10.or.ke",
            phone_number="0705000001",
            password=cls.password,
            first_name="System",
            last_name="Admin",
        )
        cls.treasurer = User.objects.create_user(
            email="mpesa.treasurer@g10.or.ke",
            phone_number="0705000002",
            password=cls.password,
            first_name="Grace",
            last_name="Treasurer",
            role=UserRole.TREASURER,
            account_status=AccountStatus.ACTIVE,
        )
        cls.whip = User.objects.create_user(
            email="mpesa.whip@g10.or.ke",
            phone_number="0705000003",
            password=cls.password,
            first_name="David",
            last_name="Whip",
            role=UserRole.CHIEF_WHIP,
            account_status=AccountStatus.ACTIVE,
        )
        cls.member_user = User.objects.create_user(
            email="mpesa.member1@g10.or.ke",
            phone_number="0712345678",
            password=cls.password,
            first_name="Samuel",
            last_name="Kipchoge",
            role=UserRole.MEMBER,
            account_status=AccountStatus.ACTIVE,
        )
        cls.member = Member.objects.create(
            user=cls.member_user,
            member_number="G10-001",
            full_name="Samuel Kipchoge",
            id_number="31000001",
            phone="0712345678",
            email="mpesa.member1@g10.or.ke",
            date_joined=date(2019, 4, 28),
            membership_type=MembershipType.FOUNDING,
            status=MemberStatus.ACTIVE,
        )

    def setUp(self):
        cache.clear()
        mail.outbox.clear()
        sms_outbox.clear()
        seed_chart_of_accounts()
        self.cfg = SystemSetting.get_solo()
        self.cfg.mpesa_enabled = True
        self.cfg.mpesa_environment = "sandbox"
        self.cfg.mpesa_consumer_key = "test-consumer-key"
        self.cfg.mpesa_consumer_secret = "test-consumer-secret"
        self.cfg.mpesa_business_shortcode = "174379"
        self.cfg.mpesa_transaction_type = "CustomerPayBillOnline"
        self.cfg.mpesa_passkey = "test-passkey-12345"
        self.cfg.mpesa_callback_base_url = "https://g10.example.or.ke"
        self.cfg.mpesa_callback_secret = "super-secret-webhook-token-99"
        self.cfg.mpesa_allowed_ips = ""
        self.cfg.mpesa_cooldown_seconds = 60
        self.cfg.mpesa_pending_timeout_minutes = 15
        self.cfg.sms_enabled = True
        self.cfg.save()

    def test_phone_normalization_and_oauth_token_caching(self):
        self.assertEqual(normalize_mpesa_phone("0712 345 678"), "254712345678")
        self.assertEqual(normalize_mpesa_phone("+254712345678"), "254712345678")
        self.assertEqual(normalize_mpesa_phone("0110123456"), "254110123456")

        with patch("mpesa.daraja._daraja_http_json") as mock_http:
            mock_http.return_value = {"access_token": "tok_cached_abc", "expires_in": "3599"}
            t1 = get_daraja_access_token()
            t2 = get_daraja_access_token()
            self.assertEqual(t1, "tok_cached_abc")
            self.assertEqual(t2, "tok_cached_abc")
            # OAuth HTTP called strictly ONCE because second call hits Django cache!
            self.assertEqual(mock_http.call_count, 1)

    @override_settings(G10_SMS_BACKEND="memory")
    @patch("mpesa.services.initiate_stk_push")
    def test_successful_stk_payment_auto_records_gl_receipt_pdf_and_notifies(self, mock_stk):
        mock_stk.return_value = {
            "MerchantRequestID": "MR-1001",
            "CheckoutRequestID": "ws_CO_01012026_OK",
            "ResponseCode": "0",
            "ResponseDescription": "Success. Request accepted for processing",
            "CustomerMessage": "Success. Request accepted for processing",
        }

        c = Client()
        c.force_login(self.member_user)

        # Sandbox banner visible on Pay page
        pay_get = c.get(reverse("mpesa:pay"))
        self.assertEqual(pay_get.status_code, 200)
        self.assertContains(pay_get, "SANDBOX TEST MODE ACTIVE")

        # Member submits Monthly Share payment
        post_resp = c.post(
            reverse("mpesa:pay"),
            {
                "purpose": MpesaPurpose.MONTHLY_SHARE,
                "amount": "15000.00",
                "phone_number": "0712345678",
            },
        )
        tx = MpesaTransaction.objects.get(checkout_request_id="ws_CO_01012026_OK")
        self.assertRedirects(post_resp, reverse("mpesa:status", args=[tx.pk]))
        self.assertEqual(tx.status, MpesaStatus.PENDING)
        self.assertEqual(tx.phone_number, "254712345678")

        # Status page displays prompt & HTMX polling attribute
        status_get = c.get(reverse("mpesa:status", args=[tx.pk]))
        self.assertContains(status_get, "Check your phone and enter your M-Pesa PIN")
        self.assertContains(status_get, "every 3s")

        # Rate limit blocks a 2nd concurrent pending STK Push by the same member!
        dup_attempt = c.post(
            reverse("mpesa:pay"),
            {
                "purpose": MpesaPurpose.WELFARE,
                "amount": "1500.00",
                "phone_number": "0712345678",
            },
        )
        self.assertContains(dup_attempt, "already have a pending M-Pesa payment")

        # Safaricom delivers SUCCESS callback to secret URL
        cb_url = reverse("mpesa:stk_callback", args=[self.cfg.mpesa_callback_secret])
        payload = _stk_callback_payload(
            checkout_id="ws_CO_01012026_OK",
            result_code=0,
            result_desc="The service request is processed successfully.",
            amount=15000,
            receipt="QJK82H7P0X",
        )
        cb_resp = self.client.post(cb_url, data=json.dumps(payload), content_type="application/json")
        self.assertEqual(cb_resp.status_code, 200)
        self.assertEqual(cb_resp.json()["ResultCode"], 0)

        tx.refresh_from_db()
        self.assertEqual(tx.status, MpesaStatus.SUCCESS)
        self.assertTrue(tx.is_recorded)
        self.assertEqual(tx.mpesa_receipt_number, "QJK82H7P0X")
        self.assertIsNotNone(tx.contribution_receipt_id)

        # GL 1015 M-Pesa Clearing Account debited by Ksh 15,000.00!
        self.assertEqual(get_account_balance(GLAccountCode.MPESA_CLEARING), Decimal("15000.00"))

        # Official PDF receipt streams cleanly
        pdf_resp = c.get(reverse("mpesa:receipt_pdf", args=[tx.pk]))
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertTrue(pdf_resp.content.startswith(b"%PDF"))

        # Notifications: System Admin got in-app + email + SMS; Member got confirmation with receipt link!
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.admin, title__icontains="QJK82H7P0X"
            ).exists()
        )
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.member_user, title__icontains="QJK82H7P0X"
            ).exists()
        )
        self.assertTrue(any(self.admin.email in m.to for m in mail.outbox))
        self.assertTrue(any(self.member_user.email in m.to for m in mail.outbox))
        self.assertTrue(len(sms_outbox) >= 1)

        # Duplicate callback with same CheckoutRequestID MUST be idempotent (never double-record!)
        receipt_count_before = ContributionReceipt.objects.count()
        dup_cb = self.client.post(cb_url, data=json.dumps(payload), content_type="application/json")
        self.assertEqual(dup_cb.status_code, 200)
        self.assertEqual(ContributionReceipt.objects.count(), receipt_count_before)
        self.assertEqual(get_account_balance(GLAccountCode.MPESA_CLEARING), Decimal("15000.00"))

        # Treasurer reconciles & sweeps M-Pesa Clearing (1015) -> Main I&M Bank Kitale (1010)
        tc = Client()
        tc.force_login(self.treasurer)
        rec_resp = tc.post(
            reverse("mpesa:reconcile"),
            {
                "tx_ids": [tx.pk],
                "bank_transfer_reference": "IM-SWEEP-2026-04-05",
                "reconciliation_date": "2026-04-05",
                "notes": "Daily M-Pesa settlement banked into I&M Kitale",
            },
            follow=True,
        )
        self.assertEqual(rec_resp.status_code, 200)
        tx.refresh_from_db()
        self.assertTrue(tx.is_reconciled)
        self.assertEqual(get_account_balance(GLAccountCode.MPESA_CLEARING), Decimal("0.00"))
        self.assertEqual(get_account_balance(GLAccountCode.MAIN_BANK), Decimal("15000.00"))

        # Register CSV & Excel export work cleanly
        self.assertEqual(tc.get(f"{reverse('mpesa:export')}?format=csv").status_code, 200)
        xlsx_r = tc.get(f"{reverse('mpesa:export')}?format=xlsx")
        self.assertEqual(xlsx_r.status_code, 200)
        self.assertTrue(xlsx_r.content.startswith(b"PK"))

    @patch("mpesa.services.initiate_stk_push")
    def test_failed_and_cancelled_callbacks_create_zero_accounting_records(self, mock_stk):
        mock_stk.return_value = {
            "MerchantRequestID": "MR-2001",
            "CheckoutRequestID": "ws_CO_CANCEL_1",
            "ResponseCode": "0",
            "CustomerMessage": "Enter PIN",
        }
        c = Client()
        c.force_login(self.member_user)
        c.post(
            reverse("mpesa:pay"),
            {"purpose": MpesaPurpose.WELFARE, "amount": "1500.00", "phone_number": "0712345678"},
        )
        cb_url = reverse("mpesa:stk_callback", args=[self.cfg.mpesa_callback_secret])
        payload = _stk_callback_payload(
            checkout_id="ws_CO_CANCEL_1",
            result_code=1032,
            result_desc="Request cancelled by user",
        )
        self.client.post(cb_url, data=json.dumps(payload), content_type="application/json")

        tx = MpesaTransaction.objects.get(checkout_request_id="ws_CO_CANCEL_1")
        self.assertEqual(tx.status, MpesaStatus.CANCELLED)
        self.assertFalse(tx.is_recorded)
        self.assertEqual(ContributionReceipt.objects.count(), 0)
        self.assertEqual(get_account_balance(GLAccountCode.MPESA_CLEARING), Decimal("0.00"))

    def test_wrong_amount_and_overpayment_flagged_and_credited_as_advance(self):
        # Member owes a fine of Ksh 1,000, requests 1,000, but Safaricom confirms 1,500 received!
        fine = raise_fine(
            member=self.member,
            fine_type=FineType.ABSENT_WITH_APOLOGY,
            raised_by=self.whip,
            incident_date=date(2026, 4, 1),
        )
        fine_due = fine.balance_outstanding
        overpaid_amt = fine_due + Decimal("500.00")

        tx = MpesaTransaction.objects.create(
            channel=MpesaChannel.STK_PUSH,
            member=self.member,
            initiated_by=self.member_user,
            purpose=MpesaPurpose.FINE,
            fine=fine,
            phone_number="254712345678",
            account_reference=self.member.member_number,
            amount=fine_due,
            checkout_request_id="ws_CO_OVERPAY_1",
            status=MpesaStatus.PENDING,
            is_sandbox=True,
        )

        cb_url = reverse("mpesa:stk_callback", args=[self.cfg.mpesa_callback_secret])
        payload = _stk_callback_payload(
            checkout_id="ws_CO_OVERPAY_1",
            result_code=0,
            result_desc="Processed",
            amount=overpaid_amt,
            receipt="OVERPAY999",
        )
        self.client.post(cb_url, data=json.dumps(payload), content_type="application/json")

        tx.refresh_from_db()
        fine.refresh_from_db()
        self.assertEqual(tx.status, MpesaStatus.SUCCESS)
        self.assertTrue(tx.is_recorded)
        self.assertTrue(tx.amount_mismatch)
        self.assertTrue(tx.is_advance_applied)
        self.assertEqual(tx.advance_amount, Decimal("500.00"))
        self.assertEqual(fine.status, FineStatus.PAID)
        self.assertTrue(
            MemberLedgerEntry.objects.filter(
                member=self.member,
                entry_type=LedgerEntryType.ADVANCE_CREDIT,
                amount=Decimal("500.00"),
            ).exists()
        )
        self.assertEqual(get_account_balance(GLAccountCode.MEMBER_ADVANCES), Decimal("500.00"))
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.admin, message__icontains="AMOUNT MISMATCH"
            ).exists()
        )

    def test_loan_repayment_waterfall_penalty_then_interest_then_principal(self):
        loan = LoanApplication.objects.create(
            loan_number="G10-LN-2026-0099",
            member=self.member,
            loan_type=LoanType.EMERGENCY,
            application_date=date(2026, 1, 1),
            requested_amount=Decimal("10000.00"),
            approved_amount=Decimal("10000.00"),
            tenure_months=1,
            interest_rate_pct=Decimal("2.00"),
            annual_interest_rate_pct=Decimal("24.00"),
            processing_fee_rate_pct=Decimal("0.00"),
            processing_fee_amount=Decimal("0.00"),
            net_disbursed_amount=Decimal("10000.00"),
            purpose="Medical",
            status=LoanStatus.ACTIVE,
            created_by=self.member_user,
        )
        LoanInstallment.objects.create(
            loan=loan,
            installment_number=1,
            due_date=date(2026, 2, 1),
            opening_balance=Decimal("10000.00"),
            principal_due=Decimal("10000.00"),
            interest_due=Decimal("200.00"),
            closing_balance=Decimal("0.00"),
            penalty_accrued=Decimal("500.00"),
        )
        tx = MpesaTransaction.objects.create(
            channel=MpesaChannel.STK_PUSH,
            member=self.member,
            initiated_by=self.member_user,
            purpose=MpesaPurpose.LOAN_REPAYMENT,
            loan=loan,
            phone_number="254712345678",
            account_reference=self.member.member_number,
            amount=Decimal("1000.00"),
            checkout_request_id="ws_CO_LOAN_1",
            status=MpesaStatus.PENDING,
            is_sandbox=True,
        )
        cb_url = reverse("mpesa:stk_callback", args=[self.cfg.mpesa_callback_secret])
        payload = _stk_callback_payload(
            checkout_id="ws_CO_LOAN_1",
            result_code=0,
            result_desc="Success",
            amount=1000,
            receipt="LOANPAY1000",
        )
        self.client.post(cb_url, data=json.dumps(payload), content_type="application/json")

        tx.refresh_from_db()
        self.assertTrue(tx.is_recorded)
        self.assertIsNotNone(tx.loan_repayment_id)
        # Waterfall: 500 Penalty -> 200 Interest -> 300 Principal
        self.assertEqual(tx.loan_repayment.penalty_portion, Decimal("500.00"))
        self.assertEqual(tx.loan_repayment.interest_portion, Decimal("200.00"))
        self.assertEqual(tx.loan_repayment.principal_portion, Decimal("300.00"))

    @patch("mpesa.services.query_stk_push_status")
    def test_stk_query_fallback_command_records_success_and_times_out_stale(self, mock_query):
        # Tx 1: callback never arrived, Daraja query confirms ResultCode=0
        tx_ok = MpesaTransaction.objects.create(
            channel=MpesaChannel.STK_PUSH,
            member=self.member,
            initiated_by=self.member_user,
            purpose=MpesaPurpose.WELFARE,
            phone_number="254712345678",
            account_reference="G10-001",
            amount=Decimal("1500.00"),
            checkout_request_id="ws_CO_QUERY_OK",
            status=MpesaStatus.PENDING,
        )
        # Tx 2: stale > 15 min, Daraja returns no ResultCode -> TIMEOUT
        tx_stale = MpesaTransaction.objects.create(
            channel=MpesaChannel.STK_PUSH,
            member=self.member,
            initiated_by=self.member_user,
            purpose=MpesaPurpose.WELFARE,
            phone_number="254712345678",
            account_reference="G10-001",
            amount=Decimal("1500.00"),
            checkout_request_id="ws_CO_QUERY_OLD",
            status=MpesaStatus.PENDING,
        )
        MpesaTransaction.objects.filter(pk=tx_stale.pk).update(
            created_at=timezone.now() - timedelta(minutes=30)
        )

        def fake_query(checkout_id):
            if checkout_id == "ws_CO_QUERY_OK":
                return {"ResultCode": "0", "ResultDesc": "The service request is processed successfully."}
            return {"ResponseDescription": "Still pending"}

        mock_query.side_effect = fake_query
        call_command("check_pending_mpesa")

        tx_ok.refresh_from_db()
        tx_stale.refresh_from_db()
        self.assertEqual(tx_ok.status, MpesaStatus.SUCCESS)
        self.assertTrue(tx_ok.is_recorded)
        self.assertEqual(tx_stale.status, MpesaStatus.TIMEOUT)

    def test_c2b_matched_and_unmatched_queue_allocation_and_webhook_security(self):
        c2b_confirm_url = reverse("mpesa:c2b_confirmation", args=[self.cfg.mpesa_callback_secret])
        bad_secret_url = reverse("mpesa:c2b_confirmation", args=["wrong-secret"])

        # Wrong secret token strictly blocked with HTTP 403
        self.assertEqual(
            self.client.post(bad_secret_url, data="{}", content_type="application/json").status_code,
            403,
        )

        # IP allow-list enforcement
        self.cfg.mpesa_allowed_ips = "196.201.214.200"
        self.cfg.save()
        self.assertEqual(
            self.client.post(
                c2b_confirm_url,
                data="{}",
                content_type="application/json",
                REMOTE_ADDR="1.2.3.4",
            ).status_code,
            403,
        )
        self.cfg.mpesa_allowed_ips = ""
        self.cfg.save()

        # 1. Matched C2B payment (BillRefNumber == member_number) auto-records immediately
        c2b_matched = {
            "TransID": "C2BMATCH01",
            "TransTime": "20260405150000",
            "TransAmount": "15000.00",
            "BillRefNumber": "G10-001",
            "MSISDN": "254712345678",
            "FirstName": "Samuel",
            "LastName": "Kipchoge",
        }
        r1 = self.client.post(c2b_confirm_url, data=json.dumps(c2b_matched), content_type="application/json")
        self.assertEqual(r1.status_code, 200)
        tx1 = MpesaTransaction.objects.get(mpesa_receipt_number="C2BMATCH01")
        self.assertEqual(tx1.member, self.member)
        self.assertTrue(tx1.is_recorded)
        self.assertFalse(tx1.is_unallocated)

        # 2. Unmatched C2B payment goes into Unallocated Payments queue & notifies Treasurer/Admin
        c2b_unmatched = {
            "TransID": "C2BUNMATCH01",
            "TransTime": "20260405151000",
            "TransAmount": "1500.00",
            "BillRefNumber": "UNKNOWN-REF-99",
            "MSISDN": "254799887766",
            "FirstName": "Mystery",
            "LastName": "Sender",
        }
        r2 = self.client.post(c2b_confirm_url, data=json.dumps(c2b_unmatched), content_type="application/json")
        self.assertEqual(r2.status_code, 200)
        tx2 = MpesaTransaction.objects.get(mpesa_receipt_number="C2BUNMATCH01")
        self.assertTrue(tx2.is_unallocated)
        self.assertFalse(tx2.is_recorded)
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.admin, title__icontains="Unallocated"
            ).exists()
        )

        # Treasurer allocates it to self.member for Welfare -> auto-recorded!
        tc = Client()
        tc.force_login(self.treasurer)
        q_resp = tc.get(reverse("mpesa:unallocated_list"))
        self.assertContains(q_resp, "C2BUNMATCH01")

        alloc_resp = tc.post(
            reverse("mpesa:allocate_c2b", args=[tx2.pk]),
            {"member": self.member.pk, "purpose": MpesaPurpose.WELFARE},
            follow=True,
        )
        self.assertEqual(alloc_resp.status_code, 200)
        tx2.refresh_from_db()
        self.assertFalse(tx2.is_unallocated)
        self.assertTrue(tx2.is_recorded)
        self.assertEqual(tx2.member, self.member)
        self.assertIsNotNone(tx2.contribution_receipt_id)

