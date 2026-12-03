# G-10 Self Help Group Management System — Implementation Plan

## 1. System Overview

The **G-10 Self Help Group Management System** is a Django web application that digitizes and enforces the full constitution of the **G-10 Self Help Group** (formed **28 April 2019** in **Kitale, Kenya**, with a base membership of **10 members**, expandable only by a **2/3 majority vote**).

### Core Architectural Standards
- **Project Name:** `g10_system`
- **Framework & Stack:** Django (Python 3.14), Bootstrap 5 (responsive sidebar & top navigation), SQLite for local development with `.env`-driven configuration ready to switch to PostgreSQL or MySQL.
- **Localization & Currency:** Timezone `Africa/Nairobi`, currency `KES` (Ksh).
- **Financial Precision:** Every monetary field across all models uses `DecimalField(max_digits=14, decimal_places=2)` (never `FloatField`). Percentage/rate fields use `DecimalField(max_digits=6, decimal_places=4)`.
- **Auditability:** All financial mutations, approvals, votes, and status changes are recorded with actor, timestamp, and immutable audit logs to support the Audit Committee.
- **No Premature Logic in Phase 0:** During the initial scaffolding phase, all 11 apps are created empty and registered, with only the project skeleton, `.env` configuration, Bootstrap 5 layout, login page, and placeholder dashboard implemented.

---

## 2. Django Apps & Domain Responsibilities

| # | App Name | Responsibility |
|---|---|---|
| 1 | `core` | Shared abstract base models (`TimeStampedModel`, `AuditedModel`), constitutional constants (`GroupConfiguration`), system-wide `AuditLog`, KES currency formatting filters, shared validators, and dashboard shell. |
| 2 | `accounts` | Authentication, custom `User` model (or profile extensions), RBAC permissions/mixins, login/logout, password management, and active role resolution. |
| 3 | `members` | Member registry (Founding vs. Joining), 10-member cap enforcement, confidential Next of Kin & Trustee records (Secretary-restricted), membership lifecycle, and loss-of-membership cases (resignation, expulsion, share default, meeting absence, death). |
| 4 | `contributions` | Entry share schedules (Founding Ksh 100,000 / 3 mo; Joining Ksh 500,000 = 200,000 deposit + 300,000 / 5 mo), monthly share obligations (Ksh 15,000 due before month-end), share ledger, 3-month backdated share computation, and default tracking. |
| 5 | `loans` | Loan applications, unanimous member approval voting (with borrower recusal on unsecured long-term loans), Emergency / Short-Term / Long-Term (Unsecured & Secured) / Top-Up loans, collateral & lawyer's oath records, amortization schedules, 0.5% processing fee, 5% monthly compounded late penalties, and >6-month arrears flagging. |
| 6 | `welfare` | Monthly welfare contributions (Ksh 1,500), hospitalization and bereavement benefit claims (Ksh 100k / 50k / 150k / 100k), mandatory Treasurer-tracked welfare refund ledgers, and Chairperson-appointed Interim Welfare Committees. |
| 7 | `investments` | Real estate and group projects, Ksh 500,000 member contributions, Ksh 5,000,000 minimum start threshold, immutable scope lock once started ("no deviation"), 20% single-member holding cap, appointed project signatories, and next-of-kin share vesting on death. |
| 8 | `meetings` | Regular meetings (first Sunday of each month with 8-part constitutional agenda), AGMs (no later than 4th week of November, >=30 days notice, fixed agenda), Emergency meetings (Chairperson), attendance, Chief Whip time-keeper records, and meeting minutes. |
| 9 | `finance` | I&M Bank Kitale main account & separate project accounts, 3-of-4 signatory payment voucher approvals, unified cashbook/transactions, constitutional fines ledger, annual dividends (with loan/share arrears auto-offset), AGM >6-month loan-arrear share deductions, and member exit/death/dissolution refunds. |
| 10 | `governance` | Elected officers (Chairperson, Secretary, Treasurer, Chief Whip — 2-year re-electable terms at AGM), formal handovers, Audit Committee & Audit Reports, 2/3 majority resolutions (expansion, expulsion), Constitutional Amendments (+ Registrar of Societies approval), and AGM-only Dissolution (+ Registrar approval). |
| 11 | `reports` | Member statements, Treasurer's monthly reports, AGM packs, loan aging, compliance alerts (3-month defaults, 3 consecutive absences, term expiries), Audit Committee packs, and PDF/CSV exports. |

---

## 3. Data Models (Per App)

> All monetary fields use `DecimalField(max_digits=14, decimal_places=2)` and all timestamps are timezone-aware (`Africa/Nairobi`).

### 3.1 `core`
- **`TimeStampedModel` (Abstract):** `created_at`, `updated_at`.
- **`AuditedModel` (Abstract):** extends `TimeStampedModel` with `created_by`, `updated_by`.
- **`GroupConfiguration` (Singleton):** stores configurable constitutional baselines with defaults matching the constitution:
  - `group_name` ("G-10 Self Help Group"), `formation_date` (2019-04-28), `location` ("Kitale, Kenya")
  - `max_members` (default `10`, updated only via approved 2/3 `governance.Resolution`)
  - `founding_entry_share` (`100000.00`), `founding_payment_months` (`3`)
  - `joining_entry_share` (`500000.00`), `joining_cash_deposit` (`200000.00`), `joining_balance_months` (`5`)
  - `monthly_share_amount` (`15000.00`), `monthly_share_default_fine` (`2000.00`)
  - `monthly_welfare_amount` (`1500.00`)
  - `loan_processing_fee_rate` (`0.0050`), `loan_late_penalty_monthly_rate` (`0.0500`), `loan_backdate_months` (`3`)
  - `investment_member_contribution` (`500000.00`), `investment_min_start_amount` (`5000000.00`), `investment_max_member_share_pct` (`0.2000`)
  - `exit_deduction_rate` (`0.1000`), `agm_notice_min_days` (`30`), `officer_term_years` (`2`)
- **`AuditLog`:** `actor`, `action` (`CREATE`, `UPDATE`, `DELETE`, `APPROVE`, `VOTE`, `DISBURSE`, `LOCK`), `model_name`, `object_id`, `summary`, `before_state` (JSON), `after_state` (JSON), `ip_address`, `timestamp`.

### 3.2 `accounts`
- **`User` (extends `AbstractUser` — planned for Phase 1, or `auth.User` + `UserProfile`):** `phone_number`, `national_id_number`, `must_change_password`, `last_activity_at`.
  - *Implementation Note:* During Phase 0 scaffolding, all apps remain empty per instructions. At the start of Phase 1 (before any production data exists), we will finalize whether to activate `AUTH_USER_MODEL = 'accounts.User'` (resetting the local dev SQLite DB) or keep Django's default `auth.User` paired with `accounts.UserProfile` and Django `Group`-based roles.

### 3.3 `members`
- **`Member`:** `user` (OneToOne), `member_number` (unique), `membership_type` (`FOUNDING`, `JOINING`), `join_date`, `national_id`, `phone`, `email`, `residential_address`, `photo`, `status` (`ACTIVE`, `NOTICE_PERIOD`, `SUSPENDED`, `RESIGNED`, `EXPELLED`, `DECEASED`, `EXITED_DEFAULT`), `entry_share_required` (Decimal), `entry_share_deadline` (Date), `is_active_voting_member`.
- **`NextOfKin` (Confidential — Secretary & Owner restricted):** `member` (FK), `full_name`, `relationship`, `national_id`, `phone`, `email`, `address`, `allocation_percentage` (Decimal), `is_trustee` (Boolean), `is_primary` (Boolean), `received_by_secretary` (FK User), `recorded_date`, `confidential_notes`.
- **`MembershipExitCase`:** `member` (FK), `exit_reason` (`RESIGNATION`, `EXPULSION`, `SHARE_DEFAULT_3MO`, `MEETING_ABSENCE_3X`, `DEATH`), `initiated_date`, `resignation_letter` (FileField, submitted to Secretary), `notice_end_date` (auto `+3 months` for resignation), `valid_reason_waiver` (Boolean + explanation for share default), `expulsion_resolution` (FK `governance.Resolution`, requires 2/3 vote), `death_certificate` (FileField), `status` (`OPEN`, `NOTICE_ACTIVE`, `APPROVED`, `SETTLED`, `REJECTED`), `effective_exit_date`.

### 3.4 `contributions`
- **`EntryShareSchedule`:** `member` (OneToOne), `total_required` (Decimal: 100k or 500k), `required_initial_deposit` (Decimal: 0 or 200k), `balance_due_date` (Date: +3 months from 28 Apr 2019 for founders, +5 months from join for joiners), `amount_paid` (Decimal), `status` (`PENDING`, `DEPOSIT_PAID`, `COMPLETED`, `OVERDUE`).
- **`MonthlyShareObligation`:** `member` (FK), `year`, `month`, `due_date` (last calendar day of month), `expected_amount` (Decimal: 15,000), `amount_paid` (Decimal), `status` (`UNPAID`, `PARTIAL`, `PAID`, `DEFAULTED`, `EXCUSED`), `valid_excuse_note`, `default_fine_applied` (Boolean). Unique together: `(member, year, month)`.
- **`ShareTransaction` (Immutable Share Ledger):** `member` (FK), `transaction_type` (`ENTRY_DEPOSIT`, `ENTRY_BALANCE`, `MONTHLY_CONTRIBUTION`, `DIVIDEND_OFFSET`, `AGM_LOAN_ARREARS_DEDUCTION`, `EXIT_REFUND`, `EXIT_10PCT_FORFEITURE`, `DISSOLUTION_REFUND`), `amount` (Decimal — signed or directional), `effective_date`, `reference_code`, `finance_transaction` (FK `finance.FinancialTransaction`), `recorded_by`, `notes`.
  - *Query Service:* `get_member_backdated_shares(member, as_of_date, months=3)` sums `ShareTransaction` entries up to `as_of_date - 3 months`.

### 3.5 `loans`
- **`LoanProduct`:** `code` (`EMERGENCY`, `SHORT_TERM`, `LONG_TERM_UNSECURED`, `LONG_TERM_SECURED`), `name`, `interest_rate` (Decimal: `0.0200`, `0.0600`, `0.1500` p.a. / `0.0125` monthly), `interest_method` (`FLAT`, `REDUCING_BALANCE`), `min_months`, `max_months`, `processing_fee_rate` (`0.0000` for Emergency, `0.0050` for Short/Long Term), `late_penalty_rate` (`0.0500` monthly compounded), `requires_collateral` (Boolean), `borrower_absent_on_approval` (Boolean).
- **`LoanApplication`:** `application_number`, `member` (FK), `product` (FK), `is_top_up` (Boolean), `previous_loan` (FK self, nullable — validated: >=50% repaid & combined tenure <= 36 months), `application_date`, `backdated_shares_snapshot` (Decimal — shares 3 months prior), `requested_amount` (Decimal), `approved_amount` (Decimal), `tenure_months`, `prior_paid_months` (Integer, for top-ups), `processing_fee` (Decimal), `purpose`, `application_form_file` (FileField), `status` (`DRAFT`, `SUBMITTED`, `PENDING_APPROVAL`, `APPROVED`, `REJECTED`, `DISBURSED`, `ACTIVE`, `TOPPED_UP`, `CLOSED`, `WRITTEN_OFF_TO_SHARES`).
- **`LoanApprovalVote`:** `loan` (FK), `voter` (FK `members.Member`), `decision` (`APPROVED`, `REJECTED`), `comment`, `voted_at`. Unique together: `(loan, voter)`. Enforces unanimous approval by all eligible active members (excluding the borrower when `borrower_absent_on_approval=True` or self-recusal applies).
- **`LoanCollateral` (for Long-Term Secured Loans):** `loan` (FK), `collateral_type` (`VEHICLE_LOGBOOK`, `LAND_TITLE_DEED`), `identifier_number` (reg/title no.), `owner_name`, `estimated_value` (Decimal), `collateral_document` (FileField), `lawyers_oath_document` (FileField — mandatory written oath), `advocate_name`, `verified_by`, `verified_at`, `verification_status` (`PENDING`, `VERIFIED`, `REJECTED`, `RELEASED`).
- **`LoanScheduleInstallment`:** `loan` (FK), `installment_number`, `due_date`, `opening_balance` (Decimal), `principal_due` (Decimal), `interest_due` (Decimal), `penalty_accrued` (Decimal — 5% compounded monthly when overdue), `principal_paid` (Decimal), `interest_paid` (Decimal), `penalty_paid` (Decimal), `status` (`PENDING`, `PARTIAL`, `PAID`, `OVERDUE`), `months_in_arrears` (Integer — triggers AGM deduction when > 6).
- **`LoanRepayment`:** `loan` (FK), `payment_date`, `total_amount` (Decimal), `principal_portion` (Decimal), `interest_portion` (Decimal), `penalty_portion` (Decimal), `source` (`CASH_BANK`, `TOP_UP_OFFSET`, `DIVIDEND_OFFSET`, `AGM_SHARE_DEDUCTION`, `EXIT_SETTLEMENT`), `finance_transaction` (FK `finance.FinancialTransaction`), `recorded_by`.
- **`LoanPenaltyLog`:** `loan` (FK), `installment` (FK), `period_month`, `base_overdue_amount` (Decimal), `rate` (`0.0500`), `penalty_amount` (Decimal), `compounded_balance` (Decimal), `applied_at`.

### 3.6 `welfare`
- **`WelfareContribution`:** `member` (FK), `year`, `month`, `expected_amount` (`1500.00`), `amount_paid` (Decimal), `paid_date`, `status` (`UNPAID`, `PARTIAL`, `PAID`), `finance_transaction` (FK). Unique together: `(member, year, month)`.
- **`InterimWelfareCommittee`:** `name`, `purpose`, `formed_by` (FK User — Chairperson), `formed_date`, `dissolved_date`, `is_active`, `related_claim` (FK `WelfareClaim`, nullable).
- **`WelfareCommitteeMember`:** `committee` (FK), `member` (FK `members.Member`), `role` (`CHAIR`, `SECRETARY`, `MEMBER`), `appointed_date`.
- **`WelfareClaim`:** `claim_number`, `member` (FK), `event_type` (`MEMBER_SICK_ADMITTED` -> 100k, `SPOUSE_SICK_ADMITTED` -> 50k, `MEMBER_DEATH` -> 150k, `SPOUSE_DEATH` -> 100k, `PARENT_DEATH` -> 100k, `CHILD_DEATH` -> 100k), `beneficiary_name`, `event_date`, `entitled_amount` (Decimal), `supporting_document` (FileField — admission letter / burial permit / certificate), `committee` (FK `InterimWelfareCommittee`, nullable), `status` (`SUBMITTED`, `VERIFIED`, `APPROVED`, `DISBURSED`, `REFUNDING`, `FULLY_REFUNDED`, `REJECTED`), `disbursed_amount` (Decimal), `disbursed_date`, `disbursement_voucher` (FK `finance.PaymentVoucher`).
- **`WelfareRefund`:** `claim` (FK `WelfareClaim`), `payer_member` (FK `members.Member`), `refund_date`, `amount` (Decimal), `received_by_treasurer` (FK User), `finance_transaction` (FK), `notes`. Tracks full repayment of advanced welfare funds back to the group through the Treasurer.

### 3.7 `investments`
- **`InvestmentProject`:** `project_code`, `title`, `category` (`REAL_ESTATE`, `LAND`, `EQUITY`, `OTHER`), `description`, `scope_specification` (TextField — **locked once started**), `target_total_sum` (Decimal), `member_standard_contribution` (`500000.00`), `minimum_start_threshold` (`5000000.00`), `max_member_holding_pct` (`0.2000`), `project_bank_account` (OneToOne `finance.BankAccount`), `status` (`PROPOSED`, `FUNDRAISING`, `STARTED`, `COMPLETED`, `LIQUIDATED`), `started_at`, `is_scope_locked` (Boolean — auto-set `True` on `STARTED`; blocks any deviation edits), `approved_resolution` (FK `governance.Resolution`).
- **`ProjectSignatory`:** `project` (FK), `member` (FK `members.Member`), `appointed_date`, `revoked_date`, `is_active`, `appointment_resolution` (FK `governance.Resolution`).
- **`InvestmentContribution`:** `project` (FK), `member` (FK `members.Member`), `amount` (Decimal — validated so cumulative member holding <= 20% of project sum), `contribution_date`, `source_transfer` (FK `finance.AccountTransfer`), `finance_transaction` (FK).
- **`InvestmentShareholding`:** `project` (FK), `member` (FK `members.Member`, nullable if vested to external next of kin), `beneficiary_next_of_kin` (FK `members.NextOfKin`, nullable — populated when deceased member's shares vest in next of kin), `total_invested` (Decimal), `ownership_percentage` (Decimal <= `20.0000`), `status` (`ACTIVE`, `VESTED_TO_NOK`, `LIQUIDATED`).
- **`InvestmentOwnershipTransfer`:** `shareholding` (FK), `from_member` (FK), `to_next_of_kin` (FK `members.NextOfKin`), `transfer_reason` (`DEATH_VESTING`, `DISSOLUTION`), `transfer_date`, `approved_by`, `notes`.

### 3.8 `meetings`
- **`Meeting`:** `meeting_type` (`REGULAR`, `AGM`, `EMERGENCY`), `title`, `scheduled_date`, `scheduled_time`, `venue`, `called_by` (FK User — Chairperson for Emergency/AGM), `notice_sent_at` (DateTime — validated `>= 30 days` before `scheduled_date` for AGM), `status` (`SCHEDULED`, `IN_PROGRESS`, `COMPLETED`, `CANCELLED`), `quorum_met` (Boolean).
  - *Validation:* Regular meetings default/validate to the **first Sunday of the month**; AGMs validate **no later than the 4th week of November** and **>= 30 days notice**.
- **`MeetingAgendaItem`:** `meeting` (FK), `order`, `section_code` (`PRAYER`, `ATTENDANCE`, `PREVIOUS_MINUTES`, `AGENDAS`, `MONEY_COLLECTION`, `TREASURER_REPORT`, `TIMEKEEPER_REPORT`, `AOB`, `AGM_FIXED_ITEM`), `title`, `notes`, `is_mandatory` (Boolean — auto-seeded from constitutional templates).
- **`MeetingAttendance`:** `meeting` (FK), `member` (FK `members.Member`), `status` (`PRESENT_ON_TIME`, `LATE`, `ABSENT_WITH_APOLOGY`, `ABSENT_WITHOUT_APOLOGY`), `arrival_time`, `drunk_and_disorderly` (Boolean), `apology_reason`, `recorded_by` (FK User — Chief Whip), `fine_generated` (Boolean). Unique together: `(meeting, member)`.
  - *Monitoring:* Automatically detects **3 consecutive Regular Meeting absences** and flags for membership review.
- **`MeetingMinutes`:** `meeting` (OneToOne), `content` (TextField), `money_collected_summary` (Decimal), `treasurer_report_summary`, `timekeeper_report_summary`, `attachment` (FileField), `drafted_by` (Secretary), `confirmed_at_meeting` (FK `Meeting`, nullable), `confirmed_by_chair` (FK User), `confirmed_date`, `status` (`DRAFT`, `CIRCULATED`, `CONFIRMED`).

### 3.9 `finance`
- **`BankAccount`:** `name`, `bank_name` (default `"I&M Bank"`), `branch` (default `"Kitale"`), `account_number`, `account_type` (`MAIN`, `PROJECT`), `required_signatories_count` (default `3`), `current_balance` (Decimal), `is_active`.
- **`BankSignatory`:** `bank_account` (FK), `member` (FK `members.Member`), `capacity` (`CHAIRPERSON`, `TREASURER`, `SECRETARY`, `APPOINTED_MEMBER`, `PROJECT_SIGNATORY`), `appointed_date`, `removed_date`, `is_active`. (Main account allows 4 active signatories; any 3 sign.)
- **`PaymentVoucher`:** `voucher_number`, `bank_account` (FK), `category` (`LOAN_DISBURSEMENT`, `WELFARE_ADVANCE`, `PROJECT_TRANSFER`, `DIVIDEND_PAYOUT`, `MEMBER_REFUND`, `OPERATING_EXPENSE`), `payee_name`, `amount` (Decimal), `description`, `prepared_by` (Treasurer), `status` (`DRAFT`, `PENDING_SIGNATURES`, `APPROVED`, `EXECUTED`, `REJECTED`), `executed_at`, `bank_reference`.
- **`VoucherSignature`:** `voucher` (FK), `signatory` (FK `BankSignatory`), `decision` (`SIGNED`, `REJECTED`), `signed_at`, `remarks`. Unique together: `(voucher, signatory)`. Enforces `>= 3` distinct active signatures before `PaymentVoucher` can move to `APPROVED`/`EXECUTED`.
- **`AccountTransfer`:** `from_account` (FK `BankAccount` — Main), `to_account` (FK `BankAccount` — Project), `amount` (Decimal), `transfer_date`, `payment_voucher` (FK), `reference`.
- **`FinancialTransaction` (Unified Cashbook):** `bank_account` (FK), `transaction_date`, `direction` (`INFLOW`, `OUTFLOW`), `category` (`SHARE`, `LOAN_REPAYMENT`, `LOAN_FEE`, `LOAN_DISBURSEMENT`, `WELFARE_CONTRIBUTION`, `WELFARE_ADVANCE`, `WELFARE_REFUND`, `FINE`, `INVESTMENT_CONTRIBUTION`, `DIVIDEND`, `REFUND`, `TRANSFER`, `OTHER`), `member` (FK, nullable), `amount` (Decimal), `payment_method` (`BANK_DEPOSIT`, `MPESA`, `CHEQUE`, `EFT`, `INTERNAL_OFFSET`), `reference_number`, `voucher` (FK, nullable), `recorded_by`, `description`.
- **`Fine`:** `member` (FK), `fine_type` (`LATENESS_500`, `ABSENT_APOLOGY_1000`, `ABSENT_NO_APOLOGY_2000`, `DRUNK_DISORDERLY_5000`, `SHARE_DEFAULT_2000`), `amount` (Decimal), `issued_date`, `meeting` (FK `meetings.Meeting`, nullable), `share_obligation` (FK `contributions.MonthlyShareObligation`, nullable), `issued_by` (Chief Whip / Treasurer / System), `amount_paid` (Decimal), `status` (`UNPAID`, `PARTIAL`, `PAID`, `OFFSET`), `notes`.
- **`DividendDeclaration`:** `financial_year` (unique), `agm_meeting` (FK `meetings.Meeting`), `loan_interest_income` (Decimal), `penalties_and_fines_income` (Decimal), `total_distributable_pool` (Decimal), `total_year_share_contributions` (Decimal), `status` (`DRAFT`, `APPROVED`, `DISTRIBUTED`), `approved_date`.
- **`MemberDividendAllocation`:** `declaration` (FK), `member` (FK), `member_year_shares` (Decimal — based on that year's share contribution), `gross_dividend` (Decimal), `offset_to_loan_arrears` (Decimal), `offset_to_share_arrears` (Decimal), `net_payable` (Decimal), `payout_voucher` (FK, nullable), `status` (`CALCULATED`, `OFFSET_APPLIED`, `PAID`).
- **`AGMArrearsDeduction`:** `agm_meeting` (FK `meetings.Meeting`), `member` (FK), `loan` (FK `loans.LoanApplication`), `months_in_arrears` (validated `> 6`), `arrears_amount_deducted` (Decimal), `share_transaction` (FK `contributions.ShareTransaction`), `loan_repayment` (FK `loans.LoanRepayment`), `executed_at`.
- **`ExitRefundSettlement`:** `exit_case` (OneToOne `members.MembershipExitCase`), `member` (FK), `gross_shares` (Decimal), `deduction_rate` (Decimal: `0.1000` for Resignation/Expulsion, `0.0000` for Death/Dissolution), `forfeiture_deduction` (Decimal), `loan_obligations_deducted` (Decimal), `welfare_obligations_deducted` (Decimal), `fines_obligations_deducted` (Decimal), `net_refund_amount` (Decimal), `recipient_name` (Member or Next of Kin / Trustee), `payout_voucher` (FK), `status` (`CALCULATED`, `APPROVED`, `PAID`).

### 3.10 `governance`
- **`OfficerTerm`:** `member` (FK `members.Member`), `office` (`CHAIRPERSON`, `SECRETARY`, `TREASURER`, `CHIEF_WHIP`), `elected_at_agm` (FK `meetings.Meeting`), `start_date`, `end_date` (2 years), `is_re_elected` (Boolean), `is_active` (Boolean).
- **`OfficerHandover`:** `outgoing_term` (FK `OfficerTerm`), `incoming_term` (FK `OfficerTerm`), `handover_date`, `checklist_summary`, `documents_handed_over` (FileField), `outgoing_signed` (Boolean), `incoming_signed` (Boolean), `witnessed_by_chair` (FK User).
- **`AuditCommittee`:** `name`, `formed_by_chair` (FK User), `formed_date`, `approval_resolution` (FK `Resolution` — requires members' approval), `term_end_date`, `is_active`.
- **`AuditCommitteeMember`:** `committee` (FK), `member` (FK `members.Member`), `is_chair` (Boolean).
- **`AuditReport`:** `committee` (FK), `financial_year`, `period_start`, `period_end`, `title`, `findings`, `recommendations`, `report_file` (FileField), `presented_at_meeting` (FK `meetings.Meeting`), `submitted_at`.
- **`Resolution` (Group Voting Engine):** `resolution_number`, `category` (`MEMBER_EXPANSION`, `EXPULSION`, `AUDIT_COMMITTEE_APPROVAL`, `AMENDMENT`, `DISSOLUTION`, `INVESTMENT_APPROVAL`, `GENERAL`), `title`, `description`, `meeting` (FK `meetings.Meeting` — Dissolution strictly restricted to `AGM`), `threshold_type` (`SIMPLE_MAJORITY`, `TWO_THIRDS`, `UNANIMOUS`), `eligible_voters_count`, `votes_for`, `votes_against`, `votes_abstain`, `status` (`OPEN`, `PASSED`, `FAILED`, `PENDING_REGISTRAR`, `ENACTED`).
- **`ResolutionVote`:** `resolution` (FK), `member` (FK `members.Member`), `choice` (`FOR`, `AGAINST`, `ABSTAIN`), `voted_at`. Unique together: `(resolution, member)`.
- **`ConstitutionalAmendment`:** `resolution` (OneToOne `Resolution` — requires `TWO_THIRDS` at a general meeting), `clause_reference`, `previous_text`, `proposed_text`, `submitted_to_registrar_date`, `registrar_reference`, `registrar_approval_status` (`NOT_SUBMITTED`, `SUBMITTED`, `APPROVED`, `REJECTED`), `registrar_approval_date`, `approval_certificate` (FileField).
- **`DissolutionRecord`:** `resolution` (OneToOne `Resolution` — strictly `AGM` + `TWO_THIRDS`), `registrar_approval_status` (`PENDING`, `APPROVED`, `REJECTED`), `registrar_approval_date`, `registrar_certificate` (FileField), `distribution_schedule_notes`, `completed_at`.

### 3.11 `reports`
- **`ReportSnapshot`:** `report_type` (`MEMBER_STATEMENT`, `TREASURER_MONTHLY`, `AGM_PACK`, `LOAN_AGING`, `WELFARE_SUMMARY`, `INVESTMENT_CAP`, `DIVIDEND_SCHEDULE`, `AUDIT_PACK`, `COMPLIANCE_ALERTS`), `period_start`, `period_end`, `generated_by` (FK User), `generated_at`, `parameters` (JSON), `exported_file` (FileField — PDF/CSV).

---

## 4. User Roles & Permissions Matrix

Roles are implemented via **Django Groups + active `OfficerTerm` / `BankSignatory` / Committee assignments**, allowing a member to hold ordinary member privileges alongside elected or appointed roles cleanly across 2-year election cycles.

| Role | Primary System Capabilities & Restrictions |
|---|---|
| **System Admin (Superuser)** | Full technical administration, initial group setup, user provisioning, backups; all actions logged in `AuditLog`. |
| **Chairperson** | Convenes Regular/AGM/Emergency meetings; forms Interim Welfare Committees & proposes Audit Committees (for member approval); co-signs I&M Bank vouchers (1 of 4; any 3 sign); oversees handovers, resolutions, and governance compliance. |
| **Secretary** | Exclusive officer custodian of **Confidential Next of Kin** records; receives resignation letters (starts 3-month notice); sends AGM (>=30 days) and meeting notices; records & circulates minutes; manages Registrar of Societies filings (amendments/dissolution) and handover documentation; main bank signatory (1 of 4). |
| **Treasurer** | Records share contributions, welfare contributions, loan disbursements/repayments, **welfare refunds**, and fine payments; prepares payment vouchers & bank transfers (main -> project account); computes annual dividends, arrears offsets, exit refunds, and AGM >6-month share deductions; generates monthly & AGM financial reports; main bank signatory (1 of 4). |
| **Chief Whip** | Records meeting attendance, arrival times, apologies, and conduct; issues constitutional fines (Ksh 500 / 1,000 / 2,000 / 5,000); monitors 3-consecutive-absence triggers and disciplinary cases; submits Time-Keeper's Report at Regular Meetings. |
| **Appointed Member Signatory** | Regular member elected as the 4th signatory on the I&M Bank Kitale main account; reviews and co-signs `PaymentVoucher` items (any 3 of the 4 signatories required). |
| **Project Signatory** | Appointed signatory on a specific `InvestmentProject` separate bank account; co-signs project account disbursements once the Ksh 5,000,000 start threshold is met. |
| **Audit Committee Member** | Read-only access to financial ledgers, vouchers, loan files, welfare advances/refunds, investment accounts, and `AuditLog` (excluding confidential Next-of-Kin records); drafts and submits `AuditReport`s. |
| **Interim Welfare Committee Member** | Reviews and verifies assigned `WelfareClaim` documentation and tracks Treasurer-led `WelfareRefund` completion. |
| **Ordinary Member** | Self-service view of own shares, loans, welfare, fines, investments, dividends, and meeting minutes; submits loan applications & collateral; votes on other members' loan applications (unanimous rule, recused on own unsecured long-term loan) and group resolutions; submits confidential Next of Kin updates to Secretary; can submit resignation letter. |

---

## 5. Build Phases

| Phase | Scope & Deliverables | Target Apps |
|---|---|---|
| **Phase 0: Project Scaffolding (Current Step)** | Virtual environment, `requirements.txt`, `g10_system` project, `.gitignore`, `.env`-driven settings (SQLite dev, MySQL/PostgreSQL ready, `Africa/Nairobi`, `KES`, media/static), 11 empty registered apps, Bootstrap 5 base layout (responsive sidebar + topbar), login page, placeholder dashboard, initial migrations, `README.md` with superuser instructions, dev server verification. | Project root + all 11 empty apps |
| **Phase 1: Core, Auth & RBAC** | `GroupConfiguration` constitutional constants, `TimeStampedModel`/`AuditedModel`, immutable `AuditLog`, KES currency filters, User & Django Group role setup, role-based access mixins/decorators. | `core`, `accounts` |
| **Phase 2: Membership & Confidential Next of Kin** | Founding vs. Joining member onboarding, 10-member cap check, Secretary-only confidential Next of Kin & Trustee management, Membership Exit workflow (3-month resignation notice, expulsion, 3-month share default, 3-absence rule, death). | `members` |
| **Phase 3: Shares & Monthly Contributions** | Entry share schedules (100k / 3 mo; 200k + 300k / 5 mo), monthly Ksh 15,000 due-before-month-end tracking, automatic Ksh 2,000 monthly default penalty generation, 3-month consecutive default alert, immutable share ledger, and 3-month backdated share calculator. | `contributions` |
| **Phase 4: Loans Engine & Collateral** | Loan application form, 3-month backdated share ceiling, unanimous member voting (borrower absence/recusal on unsecured long-term), Emergency (2%, 1 mo), Short-Term (6%, 3 mo, 0.5% fee), Long-Term reducing balance (15% p.a. / 1.25% monthly, 6–36 mo, 0.5% fee, Unsecured vs. Secured with vehicle logbook/title deed + lawyer's oath), Top-Up loans (>=50% repaid, offsets previous loan, <=36 total months), 5% monthly compounded late penalties, >6-month arrears detection. | `loans` |
| **Phase 5: Meetings, Attendance & Fines** | Regular meetings (1st Sunday, 8-part agenda), AGM (<=4th week Nov, >=30 days notice, fixed agenda), Emergency meetings, Chief Whip attendance/time-keeper capture, auto-generated fines (500 / 1,000 / 2,000 / 5,000), 3-consecutive-absence flags, minutes confirmation workflow. | `meetings`, `finance` (fines) |
| **Phase 6: Welfare & Interim Committee** | Monthly Ksh 1,500 welfare ledger, benefit claims (100k / 50k / 150k / 100k), Chairperson-formed Interim Welfare Committee, mandatory Treasurer-tracked welfare refund schedule. | `welfare` |
| **Phase 7: Banking, Signatories, Dividends & Settlements** | I&M Bank Kitale main & project accounts, 3-of-4 signatory payment voucher engine, unified cashbook, annual dividends (interest + penalties, weighted by year's shares, auto-offsetting loan & share arrears), AGM >6-month arrears share deduction execution, exit/death/dissolution refund settlements. | `finance` |
| **Phase 8: Investments & Project Accounts** | Investment projects, separate project bank accounts & appointed signatories, Ksh 500,000 member contributions, Ksh 5,000,000 start gate, strict no-deviation scope lock after start, 20% single-member holding cap, next-of-kin share vesting on death. | `investments` |
| **Phase 9: Governance, Elections, Audit & Amendments** | 2-year AGM officer elections (re-electable) & handover records, Chairperson-proposed / member-approved Audit Committee & Audit Reports, 2/3 supermajority voting for member expansion, expulsion, constitutional amendments (+ Registrar approval), and AGM-only dissolution (+ Registrar approval & proportional refund). | `governance` |
| **Phase 10: Reports, Exports & Hardening** | Member statements, Treasurer monthly reports, AGM financial packs, loan aging, compliance dashboards, PDF/CSV exports, full constitutional test suite, PostgreSQL/MySQL validation, security hardening. | `reports` + all apps |

---

## 6. Constitutional Rules to Confirm Before Business Logic Phases

The following small constitutional nuances are flagged for confirmation when we reach their respective phases (they do not block Phase 0 scaffolding):
1. **Long-Term Unsecured vs. Secured Threshold:** The constitution specifies *Unsecured (50% on top of total shares)* and *Secured (above 50% of shares)*. We plan to model Unsecured as up to **150% of 3-month backdated shares** (100% shares + 50% on top), and Secured for amounts exceeding **150% of backdated shares** (requiring vehicle logbook or land title deed + lawyer's written oath).
2. **Welfare Refund Mechanism:** Whether welfare refunds through the Treasurer are repaid solely by the beneficiary member (on an installment schedule) or replenished collectively by all active members (per-event levy), or both supported as modes.
3. **Custom `User` Model (`accounts.User`):** Whether you prefer a bare `AbstractUser` subclass in `accounts` from Phase 1 or Django's built-in `auth.User` paired with `members.Member` and Django `Group`s.

