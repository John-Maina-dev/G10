"""
Comprehensive unit and integration tests for G-10 Finance — General Ledger & Banking:
- Chart of Accounts seeding (Main I&M Bank Kitale, Project Bank, Petty Cash, Welfare Fund,
  Loans Receivable, Interest Income, Penalty Income, Share Capital, etc.)
- Strict double-entry journal validation (`DR == CR > 0`) & `source_key` idempotency
- Automatic double-entry GL postings triggered across ALL modules:
  contributions, loans (disbursement + 0.5% fee + principal/interest/penalty repayment),
  fines, welfare (levy + payout + refund), investments (500k contribution + Main->Project
  transfer + income/expense + profit distribution), dividends, and governance exit 10% forfeiture
- 4-seat Main I&M Bank Kitale signatory mandate (Chairperson, Treasurer, Secretary & 4th Member)
  and 3-of-4 signatory payment-approval workflow (blocking <3 approvals, duplicate signatures,
  non-signatories, and non-Treasurer execution)
- Petty Cash imprest (replenishment, disbursement, overdraft guard, return to bank)
- General Operating Income & Expenses (Treasurer-only, account type validation)
- Bank Reconciliation (statement vs. GL book, deposits in transit, unpresented cheques,
  auto-posted bank charges & bank interest bringing variance to exact Ksh 0.00)
- Annual Financial Report (Income Statement, Balance Sheet verifying `Assets == Liabilities + Equity`,
  Trial Balance verifying `Debits == Credits`) & RBAC across all accounting views
"""

from datetime import date
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse

from accounts.models import User, UserRole
from contributions.models import PaymentMethod
from contributions.services import (
    ensure_monthly_obligations,
    process_month_end_defaults,
    record_contribution_payment,
)
from core.services import invalidate_constitution_cache
from finance.accounting import (
    DEFAULT_CHART_OF_ACCOUNTS,
    add_bank_reconciliation_item,
    appoint_main_bank_signatory,
    create_bank_reconciliation,
    create_payment_voucher,
    execute_payment_voucher,
    get_account_balance,
    get_annual_financial_report,
    get_petty_cash_balance,
    get_trial_balance,
    post_journal_entry,
    record_operating_transaction,
    record_petty_cash_transaction,
    remove_main_bank_signatory,
    seed_chart_of_accounts,
    sign_payment_voucher,
)
from finance.accounting_models import (
    BankReconciliationItemType,
    BankReconciliationStatus,
    GLAccount,
    GLAccountCode,
    JournalEntry,
    MainBankSignatory,
    OperatingTransactionType,
    PaymentVoucherStatus,
    PettyCashType,
    SignatorySeat,
    VoucherApprovalDecision,
)
from finance.models import FineType
from finance.services import collect_fine_payment, raise_fine
from governance.services import (
    acknowledge_resignation_notice,
    finalize_resignation_exit,
    settle_membership_exit,
    submit_resignation_notice,
)
from investments.models import (
    InvestmentCategory,
    ProjectCashflowCategory,
    ProjectCashflowType,
)
from investments.services import (
    commence_investment_project,
    create_investment_project,
    distribute_project_profit,
    execute_main_to_project_transfer,
    record_project_cashflow,
    record_project_member_contribution,
)
from loans.models import LoanType, VoteDecision
from loans.services import (
    assess_late_loan_penalties,
    cast_loan_approval_vote,
    create_loan_application,
    disburse_loan,
    record_loan_repayment,
)
from members.models import Member, MemberStatus, MembershipType
from welfare.models import WelfareEventType
from welfare.services import (
    approve_welfare_claim,
    disburse_welfare_claim,
    record_welfare_refund,
    submit_welfare_claim,
)


class FinanceGeneralLedgerAndBankingTests(TestCase):
    """End-to-end constitutional verification of G-10 General Ledger, Banking & Financial Reporting."""

    @classmethod
    def setUpTestData(cls):
        cls.password = "G10FinanceGL2026!"

        cls.chairperson = User.objects.create_user(
            email="chair.gl@g10.test",
            phone_number="+254750100001",
            password=cls.password,
            first_name="Grace",
            last_name="Chair",
            role=UserRole.CHAIRPERSON,
            account_status="ACTIVE",
        )
        cls.secretary = User.objects.create_user(
            email="sec.gl@g10.test",
            phone_number="+254750100002",
            password=cls.password,
            first_name="Samuel",
            last_name="Secretary",
            role=UserRole.SECRETARY,
            account_status="ACTIVE",
        )
        cls.treasurer = User.objects.create_user(
            email="treas.gl@g10.test",
            phone_number="+254750100003",
            password=cls.password,
            first_name="Beatrice",
            last_name="Treasurer",
            role=UserRole.TREASURER,
            account_status="ACTIVE",
        )
        cls.chief_whip = User.objects.create_user(
            email="whip.gl@g10.test",
            phone_number="+254750100004",
            password=cls.password,
            first_name="David",
            last_name="Whip",
            role=UserRole.CHIEF_WHIP,
            account_status="ACTIVE",
        )
        cls.auditor = User.objects.create_user(
            email="aud.gl@g10.test",
            phone_number="+254750100005",
            password=cls.password,
            first_name="Ruth",
            last_name="Auditor",
            role=UserRole.AUDITOR,
            account_status="ACTIVE",
        )
        cls.fourth_sig_user = User.objects.create_user(
            email="sig4.gl@g10.test",
            phone_number="+254750100006",
            password=cls.password,
            first_name="Alice",
            last_name="Wanjiku",
            role=UserRole.MEMBER,
            account_status="ACTIVE",
        )
        cls.ordinary_member_user = User.objects.create_user(
            email="mem2.gl@g10.test",
            phone_number="+254750100007",
            password=cls.password,
            first_name="Brian",
            last_name="Barasa",
            role=UserRole.MEMBER,
            account_status="ACTIVE",
        )

        # Create 10 active founding members (member1=fourth_sig_user, member2=ordinary_member_user,
        # member3=chairperson so voting works cleanly with 3+ active members if needed)
        cls.member1 = Member.objects.create(
            user=cls.fourth_sig_user,
            full_name="Alice Wanjiku",
            id_number="35000001",
            phone="+254750100006",
            email="sig4.gl@g10.test",
            date_joined=date(2019, 4, 28),
            membership_type=MembershipType.FOUNDING,
            status=MemberStatus.ACTIVE,
        )
        cls.member2 = Member.objects.create(
            user=cls.ordinary_member_user,
            full_name="Brian Barasa",
            id_number="35000002",
            phone="+254750100007",
            email="mem2.gl@g10.test",
            date_joined=date(2019, 4, 28),
            membership_type=MembershipType.FOUNDING,
            status=MemberStatus.ACTIVE,
        )
        cls.member3 = Member.objects.create(
            user=cls.chairperson,
            full_name="Grace Chair",
            id_number="35000003",
            phone="+254750100001",
            email="chair.gl@g10.test",
            date_joined=date(2019, 4, 28),
            membership_type=MembershipType.FOUNDING,
            status=MemberStatus.ACTIVE,
        )

    def setUp(self):
        invalidate_constitution_cache()
        seed_chart_of_accounts()

    def tearDown(self):
        invalidate_constitution_cache()

    def _appoint_all_four_signatories(self):
        s_chair = appoint_main_bank_signatory(
            seat=SignatorySeat.CHAIRPERSON,
            user=self.chairperson,
            appointed_by=self.secretary,
            bank_mandate_reference="IM-KIT-2026-01",
        )
        s_treas = appoint_main_bank_signatory(
            seat=SignatorySeat.TREASURER,
            user=self.treasurer,
            appointed_by=self.chairperson,
            bank_mandate_reference="IM-KIT-2026-02",
        )
        s_sec = appoint_main_bank_signatory(
            seat=SignatorySeat.SECRETARY,
            user=self.secretary,
            appointed_by=self.chairperson,
            bank_mandate_reference="IM-KIT-2026-03",
        )
        s_mem = appoint_main_bank_signatory(
            seat=SignatorySeat.APPOINTED_MEMBER,
            user=self.fourth_sig_user,
            member=self.member1,
            appointed_by=self.chairperson,
            bank_mandate_reference="IM-KIT-2026-04",
        )
        return s_chair, s_treas, s_sec, s_mem

    # ------------------------------------------------------------------
    # 1. Chart of Accounts Seeding & Double-Entry Validation
    # ------------------------------------------------------------------

    def test_chart_of_accounts_seeded_and_double_entry_validation(self):
        created, total = seed_chart_of_accounts()
        self.assertEqual(created, 0)  # already seeded idempotently
        self.assertEqual(total, len(DEFAULT_CHART_OF_ACCOUNTS))
        self.assertEqual(GLAccount.objects.count(), len(DEFAULT_CHART_OF_ACCOUNTS))

        # Required constitutional GL accounts exist with exact names/types
        main_bank = GLAccount.objects.get(code=GLAccountCode.MAIN_BANK)
        self.assertIn("I&M Bank Kitale", main_bank.name)
        self.assertTrue(main_bank.is_bank_account)
        for required_code in (
            GLAccountCode.PROJECT_BANK,
            GLAccountCode.PETTY_CASH,
            GLAccountCode.LOANS_RECEIVABLE,
            GLAccountCode.WELFARE_ADVANCES_RECEIVABLE,
            GLAccountCode.MEMBER_SHARE_CAPITAL,
            GLAccountCode.INVESTMENT_PROJECT_CAPITAL,
            GLAccountCode.WELFARE_FUND,
            GLAccountCode.LOAN_INTEREST_INCOME,
            GLAccountCode.LOAN_PROCESSING_FEE_INCOME,
            GLAccountCode.PENALTY_AND_FINE_INCOME,
            GLAccountCode.INVESTMENT_PROJECT_INCOME,
            GLAccountCode.EXIT_DEDUCTION_INCOME,
        ):
            self.assertTrue(GLAccount.objects.filter(code=required_code).exists())

        # Unbalanced entry MUST be rejected
        with self.assertRaises(ValidationError):
            post_journal_entry(
                entry_date=date(2026, 3, 1),
                description="Unbalanced test",
                lines=[
                    (GLAccountCode.MAIN_BANK, Decimal("5000.00"), Decimal("0.00"), "DR"),
                    (GLAccountCode.OTHER_INCOME, Decimal("0.00"), Decimal("4500.00"), "CR"),
                ],
                posted_by=self.treasurer,
            )

        # Single-line entry rejected
        with self.assertRaises(ValidationError):
            post_journal_entry(
                entry_date=date(2026, 3, 1),
                description="Single line",
                lines=[(GLAccountCode.MAIN_BANK, Decimal("100.00"), Decimal("0.00"), "DR")],
                posted_by=self.treasurer,
            )

        # Balanced entry succeeds and is strictly idempotent on source_key
        j1 = post_journal_entry(
            entry_date=date(2026, 3, 1),
            description="Opening Grant",
            lines=[
                (GLAccountCode.MAIN_BANK, Decimal("10000.00"), Decimal("0.00"), "Grant in"),
                (GLAccountCode.OTHER_INCOME, Decimal("0.00"), Decimal("10000.00"), "Grant income"),
            ],
            source_module="test",
            source_key="test:grant:1",
            posted_by=self.treasurer,
        )
        j2 = post_journal_entry(
            entry_date=date(2026, 3, 1),
            description="Duplicate Grant",
            lines=[
                (GLAccountCode.MAIN_BANK, Decimal("10000.00"), Decimal("0.00"), "Dup"),
                (GLAccountCode.OTHER_INCOME, Decimal("0.00"), Decimal("10000.00"), "Dup"),
            ],
            source_module="test",
            source_key="test:grant:1",
            posted_by=self.treasurer,
        )
        self.assertEqual(j1.pk, j2.pk)
        self.assertEqual(get_account_balance(GLAccountCode.MAIN_BANK), Decimal("10000.00"))
        self.assertEqual(get_account_balance(GLAccountCode.OTHER_INCOME), Decimal("10000.00"))

    # ------------------------------------------------------------------
    # 2. Automatic Double-Entry Postings Across ALL Modules
    # ------------------------------------------------------------------

    def test_automatic_double_entry_postings_from_all_modules(self):
        """
        Exercise REAL transactions across contributions, loans, fines, welfare, investments,
        and governance exit forfeiture, and verify EVERY GL account + Trial Balance + Balance Sheet!
        """
        # --- A. Contributions (Entry shares 100k + Monthly 15k + Welfare 1,500 + Share Default Penalty 2,000) ---
        record_contribution_payment(
            member=self.member1,
            recorded_by=self.treasurer,
            payment_date=date(2026, 1, 10),
            entry_share_amount=Decimal("100000.00"),
            monthly_share_amount=Decimal("15000.00"),
            welfare_amount=Decimal("1500.00"),
            period_year=2026,
            period_month=1,
        )
        # Member 2 misses Jan 2026 -> Ksh 2,000 default penalty assessed, then pays arrears + penalty
        ensure_monthly_obligations(2026, 1, member=self.member2)
        process_month_end_defaults(as_of_date=date(2026, 2, 2))
        record_contribution_payment(
            member=self.member2,
            recorded_by=self.treasurer,
            payment_date=date(2026, 2, 5),
            entry_share_amount=Decimal("100000.00"),
            monthly_share_amount=Decimal("15000.00"),
            welfare_amount=Decimal("1500.00"),
            penalty_amount=Decimal("2000.00"),
            period_year=2026,
            period_month=1,
        )
        self.assertEqual(get_account_balance(GLAccountCode.MEMBER_SHARE_CAPITAL), Decimal("230000.00"))
        self.assertEqual(get_account_balance(GLAccountCode.WELFARE_FUND), Decimal("3000.00"))
        self.assertEqual(get_account_balance(GLAccountCode.PENALTY_AND_FINE_INCOME), Decimal("2000.00"))

        # --- B. Fines (Chief Whip raises Ksh 1,000 absence-with-apology -> Treasurer collects) ---
        fine = raise_fine(
            member=self.member2,
            fine_type=FineType.ABSENT_WITH_APOLOGY,
            raised_by=self.chief_whip,
            incident_date=date(2026, 3, 1),
            description="Sent apology for March meeting",
        )
        collect_fine_payment(
            fine=fine,
            amount=Decimal("1000.00"),
            collected_by=self.treasurer,
            payment_date=date(2026, 3, 5),
        )
        # Penalty & Fine Income = 2,000 + 1,000 = 3,000
        self.assertEqual(get_account_balance(GLAccountCode.PENALTY_AND_FINE_INCOME), Decimal("3000.00"))

        # --- C. Loans (Short-Term Ksh 30,000 @ 6%, 0.5% fee = Ksh 150, net cash out = 29,850) ---
        loan = create_loan_application(
            member=self.member1,
            loan_type=LoanType.SHORT_TERM,
            requested_amount=Decimal("30000.00"),
            tenure_months=3,
            purpose="Farm inputs",
            created_by=self.fourth_sig_user,
            application_date=date(2026, 5, 1),
        )
        # Short-Term loan (already opened for voting on creation): ALL 3 active members approve unanimously
        for voter_member in (self.member1, self.member2, self.member3):
            cast_loan_approval_vote(
                loan=loan,
                voter=voter_member,
                decision=VoteDecision.APPROVED,
                comment="Approved",
            )
        disburse_loan(loan=loan, disbursed_by=self.treasurer, disbursement_date=date(2026, 5, 1))

        # Verify Loan Disbursement (29,850) + Processing Fee (150) -> Loans Receivable = EXACT 30,000.00!
        self.assertEqual(get_account_balance(GLAccountCode.LOANS_RECEIVABLE), Decimal("30000.00"))
        self.assertEqual(get_account_balance(GLAccountCode.LOAN_PROCESSING_FEE_INCOME), Decimal("150.00"))

        # Assess 1 month late penalty on Inst #1 (10,600 * 5% = 530.00) on 2026-06-05, then repay 11,130.00
        assess_late_loan_penalties(as_of_date=date(2026, 6, 5), loan=loan)
        record_loan_repayment(
            loan=loan,
            amount=Decimal("11130.00"),
            recorded_by=self.treasurer,
            payment_date=date(2026, 6, 6),
        )
        # Waterfall pays: Penalty 530.00, Interest 600.00, Principal 10,000.00
        self.assertEqual(get_account_balance(GLAccountCode.LOANS_RECEIVABLE), Decimal("20000.00"))
        self.assertEqual(get_account_balance(GLAccountCode.LOAN_INTEREST_INCOME), Decimal("600.00"))
        self.assertEqual(get_account_balance(GLAccountCode.PENALTY_AND_FINE_INCOME), Decimal("3530.00"))

        # --- D. Welfare (Claim Ksh 50,000 spouse sick -> Payout -> Partial Refund Ksh 20,000) ---
        claim = submit_welfare_claim(
            member=self.member1,
            event_type=WelfareEventType.SICK_SPOUSE,
            event_date=date(2026, 6, 10),
            beneficiary_name="Spouse Wanjiku",
            description="Admitted at Kitale Referral Hospital.",
            submitted_by=self.fourth_sig_user,
        )
        approve_welfare_claim(claim=claim, approved_by=self.chairperson)
        disburse_welfare_claim(claim=claim, disbursed_by=self.treasurer, disbursed_date=date(2026, 6, 12))
        self.assertEqual(get_account_balance(GLAccountCode.WELFARE_ADVANCES_RECEIVABLE), Decimal("50000.00"))

        record_welfare_refund(
            claim=claim,
            amount=Decimal("20000.00"),
            received_by=self.treasurer,
            refund_date=date(2026, 7, 1),
        )
        self.assertEqual(get_account_balance(GLAccountCode.WELFARE_ADVANCES_RECEIVABLE), Decimal("30000.00"))

        # --- E. Investments (5M pooled across 10 members -> Main-to-Project 5M -> Income 200k -> Expense 40k -> Profit 100k) ---
        extra_members = [
            Member.objects.create(
                full_name=f"Investor {i}",
                id_number=f"359900{i:02d}",
                phone=f"+2547599000{i:02d}",
                email=f"inv{i}.gl@g10.test",
                date_joined=date(2019, 4, 28),
                membership_type=MembershipType.FOUNDING,
                status=MemberStatus.ACTIVE,
            )
            for i in range(4, 11)
        ]
        all_10 = [self.member1, self.member2, self.member3, *extra_members]
        project = create_investment_project(
            name="Kitale Land Phase 1",
            category=InvestmentCategory.REAL_ESTATE,
            location="Kitale",
            scope_summary="Acquire and develop commercial plots.",
            account_number="IM-GL-PRJ-01",
            created_by=self.chairperson,
            initial_signatories=[
                (self.member1, "Chair Sig"),
                (self.member2, "Treas Sig"),
                (self.member3, "Sec Sig"),
            ],
        )
        for m in all_10:
            record_project_member_contribution(
                project=project,
                member=m,
                amount=Decimal("500000.00"),
                received_by=self.treasurer,
                contribution_date=date(2026, 7, 5),
            )
        sigs = list(project.project_account.signatories.filter(is_active=True)[:3])
        execute_main_to_project_transfer(
            project_account=project.project_account,
            amount=Decimal("5000000.00"),
            authorizing_signatories=sigs,
            executed_by=self.treasurer,
            transfer_date=date(2026, 7, 10),
            bank_reference="IM-RTGS-GL-5M",
        )
        commence_investment_project(
            project=project,
            commenced_by=self.chairperson,
            commenced_date=date(2026, 7, 12),
            commencement_minutes_ref="Minutes Jul 2026",
        )
        record_project_cashflow(
            project=project,
            entry_type=ProjectCashflowType.INCOME,
            category=ProjectCashflowCategory.RENTAL_INCOME,
            amount=Decimal("200000.00"),
            description="Commercial lease rent",
            recorded_by=self.treasurer,
            transaction_date=date(2026, 8, 1),
        )
        record_project_cashflow(
            project=project,
            entry_type=ProjectCashflowType.EXPENSE,
            category=ProjectCashflowCategory.MAINTENANCE_RATES,
            amount=Decimal("40000.00"),
            description="Perimeter fencing & rates",
            recorded_by=self.treasurer,
            transaction_date=date(2026, 8, 5),
        )
        distribute_project_profit(
            project=project,
            total_amount=Decimal("100000.00"),
            period_label="Q3 2026",
            recorded_by=self.treasurer,
            distribution_date=date(2026, 8, 20),
        )

        self.assertEqual(get_account_balance(GLAccountCode.INVESTMENT_PROJECT_CAPITAL), Decimal("5000000.00"))
        # Project Bank = 5,000,000 + 200,000 - 40,000 - 100,000 = 5,060,000.00
        self.assertEqual(get_account_balance(GLAccountCode.PROJECT_BANK), Decimal("5060000.00"))
        self.assertEqual(get_account_balance(GLAccountCode.INVESTMENT_PROJECT_INCOME), Decimal("200000.00"))
        self.assertEqual(get_account_balance(GLAccountCode.INVESTMENT_PROJECT_EXPENSE), Decimal("40000.00"))
        self.assertEqual(get_account_balance(GLAccountCode.DISTRIBUTIONS_PAID), Decimal("100000.00"))

        # --- F. Governance Resignation Exit (10% deduction recognized as Exit Forfeiture Income) ---
        # Member 2 has 115,000 shares, 0 obligations -> 10% deduction = 11,500, net cash refund = 103,500
        ex = submit_resignation_notice(
            member=self.member2,
            notice_date=date(2026, 8, 25),
            reason_notes="Relocating",
            submitted_by=self.ordinary_member_user,
        )
        acknowledge_resignation_notice(exit_record=ex, secretary_user=self.secretary)
        finalize_resignation_exit(exit_record=ex, finalized_by=self.secretary, as_of_date=date(2026, 11, 26))
        settle_membership_exit(exit_record=ex, settled_by=self.treasurer, settled_date=date(2026, 11, 28))

        # Member Share Capital = 230,000 - 103,500 (refund) - 11,500 (10% deduction) = 115,000.00!
        self.assertEqual(get_account_balance(GLAccountCode.MEMBER_SHARE_CAPITAL), Decimal("115000.00"))
        self.assertEqual(get_account_balance(GLAccountCode.EXIT_DEDUCTION_INCOME), Decimal("11500.00"))

        # --- G. Exact Main Bank Balance, Trial Balance & Annual Report Equation Verification ---
        # Main Bank cash flow:
        # +116,500 (m1) + 118,500 (m2) + 1,000 (fine) - 29,850 (net loan) + 11,130 (loan repay)
        # - 50,000 (welfare payout) + 20,000 (welfare refund) + 5,000,000 (inv) - 5,000,000 (transfer)
        # - 103,500 (m2 exit refund) = 83,780.00
        self.assertEqual(get_account_balance(GLAccountCode.MAIN_BANK), Decimal("83780.00"))

        tb = get_trial_balance(as_of_date=date(2026, 12, 31))
        self.assertTrue(tb["is_balanced"])
        self.assertEqual(tb["difference"], Decimal("0.00"))

        report = get_annual_financial_report(2026)
        self.assertTrue(report["is_balance_sheet_balanced"])
        self.assertEqual(report["balance_sheet_diff"], Decimal("0.00"))
        # Total Income = 600 (interest) + 150 (fee) + 3,530 (penalties/fines) + 200,000 (project) + 11,500 (exit 10%) = 215,780
        self.assertEqual(report["total_income"], Decimal("215780.00"))
        # Total Expenses = 40,000 (project expense)
        self.assertEqual(report["total_expenses"], Decimal("40000.00"))
        self.assertEqual(report["net_surplus_for_year"], Decimal("175780.00"))
        # Total Assets = Main Bank 83,780 + Project Bank 5,060,000 + Loans Rec 20,000 + Welfare Adv 30,000 = 5,193,780
        self.assertEqual(report["total_assets"], Decimal("5193780.00"))
        self.assertEqual(report["total_liabilities_and_equity"], Decimal("5193780.00"))

    # ------------------------------------------------------------------
    # 3. 4-Seat Main Bank Signatories & 3-of-4 Payment-Approval Workflow
    # ------------------------------------------------------------------

    def test_four_signatory_mandate_and_three_of_four_payment_approval_workflow(self):
        # Only Chairperson or Secretary may appoint signatories
        with self.assertRaises(PermissionDenied):
            appoint_main_bank_signatory(
                seat=SignatorySeat.CHAIRPERSON,
                user=self.chairperson,
                appointed_by=self.treasurer,
            )

        # Officer seat requires matching constitutional role (e.g. Member cannot hold Chairperson seat)
        with self.assertRaises(ValidationError):
            appoint_main_bank_signatory(
                seat=SignatorySeat.CHAIRPERSON,
                user=self.fourth_sig_user,
                appointed_by=self.chairperson,
            )

        # Appoint all 4 constitutional seats (Chair, Treasurer, Secretary, 4th Member)
        s_chair, s_treas, s_sec, s_mem = self._appoint_all_four_signatories()
        self.assertEqual(MainBankSignatory.objects.filter(is_active=True).count(), 4)

        # Duplicate seat or exceeding 4-signatory limit is blocked
        with self.assertRaises(ValidationError):
            appoint_main_bank_signatory(
                seat=SignatorySeat.APPOINTED_MEMBER,
                user=self.ordinary_member_user,
                appointed_by=self.chairperson,
            )

        # Raise Payment Voucher for AGM Venue Hire (Ksh 25,000 -> DR 5010 / CR 1010)
        admin_exp_gl = GLAccount.objects.get(code=GLAccountCode.ADMIN_MEETING_EXPENSE)
        voucher = create_payment_voucher(
            payee_name="Kitale Club Conference Centre",
            amount=Decimal("25000.00"),
            debit_account=admin_exp_gl,
            description="2026 AGM hall & catering deposit",
            initiated_by=self.treasurer,
            voucher_date=date(2026, 4, 10),
            payment_method=PaymentMethod.EFT,
        )
        self.assertEqual(voucher.status, PaymentVoucherStatus.PENDING_APPROVAL)
        self.assertEqual(voucher.required_approvals, 3)

        # Non-signatory (Chief Whip / ordinary member) CANNOT sign
        with self.assertRaises(PermissionDenied):
            sign_payment_voucher(voucher=voucher, signer=self.chief_whip)
        with self.assertRaises(PermissionDenied):
            sign_payment_voucher(voucher=voucher, signer=self.ordinary_member_user)

        # Approval #1 (Chairperson) -> still PENDING_APPROVAL; execution blocked
        sign_payment_voucher(voucher=voucher, signer=self.chairperson, comment="Verified quote.")
        self.assertEqual(voucher.status, PaymentVoucherStatus.PENDING_APPROVAL)
        self.assertEqual(voucher.approvals_count, 1)

        # Duplicate signature by same signatory blocked
        with self.assertRaises(ValidationError):
            sign_payment_voucher(voucher=voucher, signer=self.chairperson)

        # Approval #2 (Secretary) -> still PENDING_APPROVAL; Treasurer execution MUST fail!
        sign_payment_voucher(voucher=voucher, signer=self.secretary, comment="Minuted.")
        self.assertEqual(voucher.status, PaymentVoucherStatus.PENDING_APPROVAL)
        self.assertEqual(voucher.approvals_count, 2)
        with self.assertRaises(ValidationError):
            execute_payment_voucher(voucher=voucher, executed_by=self.treasurer)

        # Approval #3 (Appointed 4th Member — proving ANY 3 of 4 works!) -> auto transitions to APPROVED
        sign_payment_voucher(voucher=voucher, signer=self.fourth_sig_user, comment="Approved.")
        self.assertEqual(voucher.status, PaymentVoucherStatus.APPROVED)
        self.assertEqual(voucher.approvals_count, 3)

        # Non-Treasurer CANNOT execute even after 3 approvals
        with self.assertRaises(PermissionDenied):
            execute_payment_voucher(voucher=voucher, executed_by=self.chairperson)

        # Treasurer executes -> EXECUTED + balanced GL entry posted
        execute_payment_voucher(
            voucher=voucher,
            executed_by=self.treasurer,
            executed_date=date(2026, 4, 12),
            payment_reference="IM-EFT-9901",
        )
        self.assertEqual(voucher.status, PaymentVoucherStatus.EXECUTED)
        self.assertIsNotNone(voucher.journal_entry)
        self.assertEqual(get_account_balance(GLAccountCode.ADMIN_MEETING_EXPENSE), Decimal("25000.00"))
        self.assertEqual(get_account_balance(GLAccountCode.MAIN_BANK), Decimal("-25000.00"))

        # Rejection flow: voucher rejected by signatory moves to REJECTED & cannot be executed
        v2 = create_payment_voucher(
            payee_name="Unverified Vendor",
            amount=Decimal("10000.00"),
            debit_account=admin_exp_gl,
            description="Unapproved purchase",
            initiated_by=self.secretary,
            voucher_date=date(2026, 4, 15),
        )
        with self.assertRaises(ValidationError):
            # Rejection without reason comment rejected
            sign_payment_voucher(
                voucher=v2,
                signer=self.treasurer,
                decision=VoucherApprovalDecision.REJECTED,
                comment="",
            )
        sign_payment_voucher(
            voucher=v2,
            signer=self.treasurer,
            decision=VoucherApprovalDecision.REJECTED,
            comment="Missing invoice & minutes.",
        )
        self.assertEqual(v2.status, PaymentVoucherStatus.REJECTED)
        with self.assertRaises(ValidationError):
            execute_payment_voucher(voucher=v2, executed_by=self.treasurer)

        # Remove 4th signatory -> deactivated cleanly and can no longer sign
        remove_main_bank_signatory(signatory=s_mem, removed_by=self.chairperson)
        self.assertFalse(s_mem.is_active)

    # ------------------------------------------------------------------
    # 4. Petty Cash Imprest & General Operating Income / Expenses
    # ------------------------------------------------------------------

    def test_petty_cash_imprest_and_operating_income_expenses(self):
        # Non-Treasurer blocked
        with self.assertRaises(PermissionDenied):
            record_petty_cash_transaction(
                transaction_type=PettyCashType.REPLENISHMENT,
                amount=Decimal("15000.00"),
                payee_or_source="I&M Bank Kitale",
                description="Opening float",
                recorded_by=self.chairperson,
            )

        # 1. Replenish float Ksh 15,000 from Main Bank (DR 1030 / CR 1010)
        record_petty_cash_transaction(
            transaction_type=PettyCashType.REPLENISHMENT,
            amount=Decimal("15000.00"),
            payee_or_source="I&M Bank Kitale",
            description="Q1 petty cash float",
            recorded_by=self.treasurer,
            transaction_date=date(2026, 2, 1),
        )
        self.assertEqual(get_petty_cash_balance(), Decimal("15000.00"))

        # 2. Disburse Ksh 4,500 office stationery (DR 5050 / CR 1030)
        record_petty_cash_transaction(
            transaction_type=PettyCashType.DISBURSEMENT,
            amount=Decimal("4500.00"),
            payee_or_source="Kitale Bookshop",
            description="Receipt books & minutes register",
            recorded_by=self.treasurer,
            transaction_date=date(2026, 2, 5),
        )
        self.assertEqual(get_petty_cash_balance(), Decimal("10500.00"))
        self.assertEqual(get_account_balance(GLAccountCode.PETTY_CASH_OFFICE_EXPENSE), Decimal("4500.00"))

        # 3. Overdraft above Ksh 10,500.00 strictly blocked
        with self.assertRaises(ValidationError):
            record_petty_cash_transaction(
                transaction_type=PettyCashType.DISBURSEMENT,
                amount=Decimal("10500.01"),
                payee_or_source="Overspend",
                description="Exceeds float",
                recorded_by=self.treasurer,
                transaction_date=date(2026, 2, 6),
            )

        # 4. Return Ksh 500 surplus to Main Bank -> balance 10,000.00
        record_petty_cash_transaction(
            transaction_type=PettyCashType.RETURN_TO_BANK,
            amount=Decimal("500.00"),
            payee_or_source="Treasurer Return",
            description="Surplus banked",
            recorded_by=self.treasurer,
            transaction_date=date(2026, 2, 10),
        )
        self.assertEqual(get_petty_cash_balance(), Decimal("10000.00"))

        # --- General Operating Income & Expenses ---
        other_inc = GLAccount.objects.get(code=GLAccountCode.OTHER_INCOME)
        legal_exp = GLAccount.objects.get(code=GLAccountCode.LEGAL_AUDIT_EXPENSE)

        # Wrong category type rejected (Expense GL on Income tx)
        with self.assertRaises(ValidationError):
            record_operating_transaction(
                transaction_type=OperatingTransactionType.INCOME,
                amount=Decimal("1000.00"),
                category_account=legal_exp,
                counterparty="Mismatch",
                description="Invalid",
                recorded_by=self.treasurer,
            )

        record_operating_transaction(
            transaction_type=OperatingTransactionType.INCOME,
            amount=Decimal("12000.00"),
            category_account=other_inc,
            counterparty="I&M Bank Fixed Deposit",
            description="Q1 savings interest",
            recorded_by=self.treasurer,
            transaction_date=date(2026, 3, 15),
        )
        record_operating_transaction(
            transaction_type=OperatingTransactionType.EXPENSE,
            amount=Decimal("7500.00"),
            category_account=legal_exp,
            counterparty="Registrar of Societies",
            description="Annual statutory returns filing",
            recorded_by=self.treasurer,
            transaction_date=date(2026, 3, 20),
        )
        self.assertEqual(get_account_balance(GLAccountCode.OTHER_INCOME), Decimal("12000.00"))
        self.assertEqual(get_account_balance(GLAccountCode.LEGAL_AUDIT_EXPENSE), Decimal("7500.00"))
        self.assertTrue(get_trial_balance()["is_balanced"])

    # ------------------------------------------------------------------
    # 5. Bank Reconciliation (Statement vs. GL Book + Auto-Posted Bank Fees)
    # ------------------------------------------------------------------

    def test_bank_reconciliation_reaches_zero_variance_with_auto_posted_charges(self):
        # Seed GL Main Bank book balance = Ksh 100,000.00 on 2026-03-20
        record_contribution_payment(
            member=self.member1,
            recorded_by=self.treasurer,
            payment_date=date(2026, 3, 20),
            entry_share_amount=Decimal("100000.00"),
        )
        main_bank = GLAccount.objects.get(code=GLAccountCode.MAIN_BANK)
        self.assertEqual(get_account_balance(main_bank, as_of_date=date(2026, 3, 31)), Decimal("100000.00"))

        # Suppose actual I&M Bank Kitale statement on 2026-03-31 shows Ksh 94,750.00 because:
        #   - Deposit in Transit (cash banked Mar 31, clears Apr 1): +15,000.00
        #   - Unpresented Cheque (#0042 not yet cashed):             -10,000.00
        #   - Unrecorded Bank Ledger Charge on statement:               -500.00 (needs GL posting!)
        #   - Unrecorded Bank Interest Credit on statement:             +250.00 (needs GL posting!)
        # Check:
        #   GL Book after posting -500 and +250 = 99,750.00
        #   Adjusted Bank = 94,750 + 15,000 - 10,000 = 99,750.00 -> Variance = 0.00!
        recon = create_bank_reconciliation(
            bank_account=main_bank,
            statement_date=date(2026, 3, 31),
            statement_closing_balance=Decimal("94750.00"),
            reconciled_by=self.treasurer,
            statement_reference="IM-KIT-MAR2026",
        )
        self.assertEqual(recon.status, BankReconciliationStatus.DRAFT)
        self.assertEqual(recon.variance, Decimal("-5250.00"))

        add_bank_reconciliation_item(
            reconciliation=recon,
            item_type=BankReconciliationItemType.DEPOSIT_IN_TRANSIT,
            amount=Decimal("15000.00"),
            description="March 31 late cash deposit",
            recorded_by=self.treasurer,
        )
        add_bank_reconciliation_item(
            reconciliation=recon,
            item_type=BankReconciliationItemType.UNPRESENTED_CHEQUE,
            amount=Decimal("10000.00"),
            description="Cheque #0042 supplier payment",
            recorded_by=self.treasurer,
        )
        self.assertEqual(recon.adjusted_bank_balance, Decimal("99750.00"))
        self.assertEqual(recon.variance, Decimal("-250.00"))
        self.assertEqual(recon.status, BankReconciliationStatus.DRAFT)

        # Post unrecorded bank charge (Ksh 500) -> auto-posts DR 5020 / CR 1010
        charge_item = add_bank_reconciliation_item(
            reconciliation=recon,
            item_type=BankReconciliationItemType.BANK_CHARGE,
            amount=Decimal("500.00"),
            description="I&M monthly account maintenance fee",
            recorded_by=self.treasurer,
        )
        self.assertIsNotNone(charge_item.posted_journal_entry)
        self.assertEqual(get_account_balance(GLAccountCode.BANK_CHARGES_EXPENSE), Decimal("500.00"))

        # Post unrecorded bank interest (Ksh 250) -> auto-posts DR 1010 / CR 4090 -> Variance = 0.00 RECONCILED!
        int_item = add_bank_reconciliation_item(
            reconciliation=recon,
            item_type=BankReconciliationItemType.BANK_INTEREST,
            amount=Decimal("250.00"),
            description="Q1 credit interest",
            recorded_by=self.treasurer,
        )
        self.assertIsNotNone(int_item.posted_journal_entry)
        self.assertEqual(get_account_balance(GLAccountCode.OTHER_INCOME), Decimal("250.00"))
        self.assertEqual(recon.book_balance, Decimal("99750.00"))
        self.assertEqual(recon.adjusted_bank_balance, Decimal("99750.00"))
        self.assertEqual(recon.variance, Decimal("0.00"))
        self.assertEqual(recon.status, BankReconciliationStatus.RECONCILED)
        self.assertIsNotNone(recon.reconciled_at)

    # ------------------------------------------------------------------
    # 6. View RBAC & Appointed 4th Member Signatory Access
    # ------------------------------------------------------------------

    def test_accounting_views_rbac_and_fourth_signatory_access(self):
        self._appoint_all_four_signatories()
        admin_exp_gl = GLAccount.objects.get(code=GLAccountCode.ADMIN_MEETING_EXPENSE)
        voucher = create_payment_voucher(
            payee_name="Kitale Printers",
            amount=Decimal("5000.00"),
            debit_account=admin_exp_gl,
            description="AGM report printing",
            initiated_by=self.treasurer,
            voucher_date=date(2026, 5, 1),
        )

        # Treasurer, Auditor, Chairperson & Secretary can view Banking Dashboard & Annual Report
        for user in (self.treasurer, self.auditor, self.chairperson, self.secretary):
            self.client.force_login(user)
            self.assertEqual(self.client.get(reverse("finance:banking_dashboard")).status_code, 200)
            self.assertEqual(self.client.get(reverse("finance:annual_report") + "?year=2026").status_code, 200)

        # Ordinary non-signatory member & Chief Whip blocked (403) from Banking Dashboard & Annual Report
        for user in (self.ordinary_member_user, self.chief_whip):
            self.client.force_login(user)
            self.assertEqual(self.client.get(reverse("finance:banking_dashboard")).status_code, 403)
            self.assertEqual(self.client.get(reverse("finance:annual_report")).status_code, 403)
            self.assertEqual(self.client.get(reverse("finance:voucher_detail", args=[voucher.pk])).status_code, 403)

        # Appointed 4th Member Signatory CAN open voucher list/detail and sign via POST!
        self.client.force_login(self.fourth_sig_user)
        self.assertEqual(self.client.get(reverse("finance:voucher_list")).status_code, 200)
        self.assertEqual(self.client.get(reverse("finance:voucher_detail", args=[voucher.pk])).status_code, 200)
        resp = self.client.post(
            reverse("finance:voucher_sign", args=[voucher.pk]),
            data={"decision": VoucherApprovalDecision.APPROVED, "comment": "Checked invoice."},
        )
        self.assertEqual(resp.status_code, 302)
        voucher.refresh_from_db()
        self.assertEqual(voucher.approvals_count, 1)

        # Only Treasurer can access Petty Cash / Operating / Reconciliation pages?
        # Wait: Officers & Auditor can inspect read-only; POST is strictly Treasurer-only!
        self.client.force_login(self.auditor)
        self.assertEqual(self.client.get(reverse("finance:petty_cash")).status_code, 200)
        self.assertEqual(self.client.get(reverse("finance:operating_list")).status_code, 200)
        self.assertEqual(self.client.get(reverse("finance:reconciliation_list")).status_code, 200)
        self.assertEqual(
            self.client.post(
                reverse("finance:petty_cash"),
                data={
                    "transaction_type": PettyCashType.REPLENISHMENT,
                    "transaction_date": "2026-05-01",
                    "amount": "1000.00",
                    "payee_or_source": "Bank",
                    "description": "Unauthorized",
                },
            ).status_code,
            403,
        )

