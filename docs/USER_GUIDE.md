# G-10 Self Help Group Management System — User Guide

Welcome to the official user manual for the **G-10 Self Help Group Management System** (Kitale, Kenya — established **28 April 2019**). Every rule in this system reads dynamically from the group's **Constitution Rules** and enforces the separation of powers set out in the G-10 Constitution.

---

## 1. Getting Started

### Signing In
1. Open the portal URL in your phone, tablet, or computer browser.
2. Enter your **registered email address** *or* **Kenyan mobile number** (`07XXXXXXXX` or `+2547XXXXXXXX`) and password.
3. Click **Sign In**.

> **Security Notes:**
> - **Brute-Force Lockout:** 5 consecutive failed logins temporarily lock login for 15 minutes.
> - **Automatic Idle Timeout:** For privacy protection, inactive sessions automatically sign out after **30 minutes**.
> - **Light / Dark Theme:** Click the **Moon / Sun** button in the top bar (or press `Alt + T`) to switch between Light and Dark mode at any time. Printed statements, receipts, and certificates always print cleanly on a white background.
> - **Mobile Menu:** On phones and tablets, tap the menu icon (`☰`) at the top left to open the navigation drawer.

---

## 2. Constitutional Roles & Separation of Powers

| Role | Exclusive Constitutional Authorities | Shared Authorities |
|---|---|---|
| **Chairperson** | Call **Emergency Meetings**; constitute **Interim Welfare Committees** and **Audit Committees** | Co-sign Member Certificates & I&M Bank Vouchers (3-of-4); preside over AGM elections, handovers & governance votes |
| **Secretary** | Custody & editing of confidential **Next of Kin** records; acknowledge 3-month **Resignation Notices**; vest deceased members' **Investment Shares** to Next of Kin | Member register, meeting notices & minutes, co-sign Member Certificates & Bank Vouchers (3-of-4), Registrar of Societies filings |
| **Treasurer** | **ONLY role permitted to record money**: share & welfare collections, numbered PDF receipts, loan disbursements & repayments, fine collections, welfare payouts/refunds, project transfers, petty cash, bank reconciliations, dividend & exit payouts | Sign I&M Bank Vouchers (3-of-4); generate annual financial & dividend reports |
| **Chief Whip** | **ONLY role permitted to issue fines** (Lateness Ksh 500, Absence w/ apology Ksh 1,000, Without apology Ksh 2,000, Drunk & disorderly Ksh 5,000, Default Ksh 2,000) | Meeting roll call, discipline & suspension tracking |
| **Auditor** | Independent review of General Ledger, books & audit findings; **ONLY role (or member-approved Audit Committee) to upload Audit Reports & mark findings Verified Closed** | Read-only access to all statements, financial reports, and the **Immutable Security Audit Log** |
| **Member** | Cast unanimous approval votes on fellow members' loans; view & update **own** Next of Kin; download own Statement & Certificate | Apply for loans, submit welfare claims, file resignation notice, vote in AGM elections & Audit Committee approvals |
| **System Admin** | Manage login accounts & assign constitutional roles (`/accounts/users/`) | View Security Audit Log & perform verified system backups (`backup_g10`) |

> **Privacy Protection:** National ID numbers are masked (`••••XXXX`) for non-authorized roles. Confidential Next of Kin ID numbers and notes are **encrypted at rest** and visible **strictly to the Secretary and the member themselves** (even the Chairperson, Treasurer, and System Admin cannot view another member's Next of Kin).

---

## 3. Ordinary Member Guide

### Viewing Your Statement & Exporting PDF / Excel
- Open **My Statement** from your top-right profile menu (or **Reports & AGM Pack → Member Statement**).
- Review your **Total Shares Held**, **3-Month Backdated Shares** (your loan eligibility base), **Active Loans**, **Welfare Contributions & Refundable Advances**, **Fines**, **Investment Shareholdings**, and **Annual Dividends**.
- Click **Export PDF** or **Export Excel**, or **Print Statement**.

### Applying for a Loan
1. Go to **Loans & Collateral → Apply for Loan**.
2. Choose your loan type (all ceilings are computed from your **total shares backdated 3 months**):
   - **Emergency Loan:** Up to 100% of 3-month backdated shares | **2%** interest | max **1 month** | 0% processing fee.
   - **Short-Term Loan:** Up to 100% of 3-month backdated shares | **6%** on approved amount | max **3 months** | **0.5%** processing fee.
   - **Long-Term Loan:** **15% p.a. (1.25% monthly)** reducing balance | **6–36 months** | **0.5%** processing fee:
     - **Unsecured:** Up to **50% on top of total 3-month backdated shares**, approved by members **in the absence of the borrower** (borrower excluded from voting).
     - **Secured:** Above the 50% unsecured threshold — requires verified collateral (**vehicle logbook** or **land title deed**) plus a **Lawyer's Written Oath**.
   - **Top-Up Loan:** Offsets the existing active loan; allowed only after at least **50%** of the existing loan is repaid, and combined repayment period (months already paid + new tenure) may not exceed **36 months**.
   - **Late Installment Penalty:** **5% compounded per month** on overdue installments; arrears exceeding **6 months** are deducted from shares at the AGM.
3. Review the automatic 0.5% processing fee (Short-Term & Long-Term) and live amortization preview, then click **Submit Application**.
4. **Voting:** Every eligible active member receives a notification and must vote **Approve** (for unsecured loans, you are excluded from voting on your own loan). Once unanimously approved, the Treasurer disburses the loan into your ledger.

### Voting on Fellow Members' Loans
- Click the notification bell in the top bar or visit **Loans & Collateral**, open any loan with status **Voting**, review the terms, select **Approve** or **Reject** with a comment, and submit.

### Managing Your Confidential Next of Kin
- Click your name at top-right → **My Member Profile** → **Confidential Next of Kin**.
- Add or update your nominees (allocations must total ≤ 100%) and designate a Trustee if applicable.

### Filing a Welfare Claim or Resignation Notice
- **Welfare Claim:** Go to **Welfare & Claims → Submit Welfare Claim** for hospitalization (Member Ksh 100,000; Spouse Ksh 50,000) or bereavement (Member Ksh 150,000; Spouse/Parent/Child Ksh 100,000). Upload a PDF/photo supporting letter if available.
- **Resignation:** Go to **Governance, Elections & Audits → Exits → File Resignation Notice** (initiates the constitutional 3-month written notice period via the Secretary; 10% deduction applies on resignation/expulsion).

---

## 4. Treasurer Guide

### Recording Contributions & Issuing PDF Receipts
1. Navigate to **Shares & Contributions → Record Payment**.
2. Select the member, payment date, payment method (I&M Bank Deposit, EFT, M-Pesa, Cheque), bank reference, and enter amounts for **Entry Shares**, **Monthly Shares** (Ksh 15,000/month), **Monthly Welfare** (Ksh 1,500/month), or **Penalties**.
3. Save to automatically generate a numbered **Contribution Receipt (PDF)**, update the member's ledger, and post balanced double-entry journals to the **General Ledger**.

### Disbursing Loans & Recording Repayments
- Open an **Approved** loan → enter disbursement date & I&M Bank reference → click **Disburse Loan** (posts principal, 1% processing fee, and activates repayment installments automatically).
- To record repayments, open an **Active** loan → **Record Repayment** (automatically settles penalties, interest, and principal in constitutional order).

### Collecting Fines & Managing Welfare Payouts/Refunds
- **Fines:** Open **Fines Register** → select an unpaid fine raised by the Chief Whip → click **Collect Payment**.
- **Welfare:** Open an **Approved** welfare claim → **Disburse Benefit** → record subsequent **Welfare Refunds** as members repay the refundable advance until the balance reaches Ksh 0.00.

### Investments, Project Accounts & 3-of-4 I&M Bank Payment Vouchers
- **Investments:** Record member project contributions (Ksh 500,000 standard; strict **20% per-member cap** enforced), execute Main-to-Project transfers, commence projects once the project account reaches **Ksh 5,000,000** (locking project scope permanently), record rental/project cashflows, and distribute profits proportionally.
- **3-of-4 Bank Vouchers:** Navigate to **Banking & General Ledger → Payment Vouchers → Raise Payment Voucher**. Execution unlocks **only after 3 of the 4 active I&M Bank Kitale signatories** (Chairperson, Treasurer, Secretary, and 4th Appointed Member) approve it.
- **Petty Cash & Bank Reconciliation:** Use **Banking & General Ledger** to track petty cash float, record operating income/expenses, reconcile monthly I&M Bank statements against GL book balances, and generate the **Annual Financial Report**.

### Annual Dividends & Exit Refunds
- **Dividends:** Go to **Annual Dividends → Generate Schedule** (calculates pool = penalties + loan interest for the year, allocates proportionally to that year's share contributions, offsets loan and share arrears before payout, and applies AGM >6-month arrears deductions). After AGM approval, click **Record Dividend Payout**.
- **Exits:** Once an exit is finalized (Resignation after 3-month notice, 2/3 Expulsion, Automatic Trigger, or Death), click **Settle Refund** to record payout and GL posting.

---

## 5. Secretary & Chairperson Guide

### Member Register & Confidential Next of Kin (Secretary)
- **Members & Next of Kin → Add Member** (enforces the 10-member active limit).
- Manage confidential Next of Kin records on any member's profile (all views are logged in the Security Audit Log).
- On a member's death, use **Vest Shares to Next of Kin** inside Investments or the Death Exit dossier to transfer project holdings to the documented nominees.

### Meetings, AGM 30-Day Notice & Emergency Meetings
- Go to **Meetings & AGM**:
  - **Chairperson or Secretary** schedules Regular Monthly Meetings (1st Sunday), Special General Meetings, and AGMs (held no later than the 4th week of November; system tracks the mandatory **30-day advance notice deadline**).
  - **Chairperson ONLY** can schedule an **Emergency Meeting**.
- Click **Issue Official Notice** to notify all active members via In-App, Email, and SMS-ready gateway. After the meeting, upload the signed PDF minutes and mark it **Held**.

### Governance, Office Bearers, Elections, Handovers & Amendments
- **Governance, Elections & Audits**:
  - **Office Bearers & Handovers:** Track 2-year renewable tenures, run AGM Elections (Nominations → Active Member Ballots → Results Declaration → Induction), and complete multi-party Officer Handover checklists.
  - **Committees (Chairperson ONLY):** Constitute **Interim Welfare Committees** and propose **Audit Committees** (Audit Committees require majority active-member approval before activating).
  - **Member Certificates:** Initiate a certificate (first officer signs immediately), then the counterpart officer (**Chairperson + Secretary**) co-signs to unlock the printable Landscape A4 official PDF certificate.
  - **Constitution Amendments:** Draft a proposal → record the **2/3 majority General Meeting vote** → log formal filing with the **Registrar of Societies** → record Registrar approval (automatically enacting any linked live `ConstitutionSetting` with full version history!).
  - **Dissolution:** Prepare proportional refund schedule → record **AGM-only 2/3 vote** → submit to Registrar of Societies → record approval before settlement.

---

## 6. Chief Whip Guide

- **Fines Register → Raise Fine:** Select the member, constitutional violation type (amounts load automatically from `ConstitutionSetting`), meeting date/reference, and remarks. The member is notified immediately and the Treasurer handles cash collection.
- **Governance → Exits → Roll Call:** Record regular 1st-Sunday attendance; missing **3 consecutive meetings** or **3 consecutive unpaid months** automatically flags the member for constitutional review.
- **Discipline & AGM Flags:** Monitor >6-month loan arrears flagged for AGM share deduction, issue/lift suspensions, and initiate **Expulsion Recommendations** (which require a recorded **2/3 majority vote** before enactment).

---

## 7. Auditor & System Admin Guide

### Auditor / Approved Audit Committee
- Review read-only reports under **Reports & AGM Pack** (Group Summary, Consolidated Arrears, Loan Portfolio, Dividends, Banking & General Ledger, Annual Financial Report).
- Under **Governance → Audits**: upload signed **Audit Reports (PDF)**, log **Audit Findings** assigned to responsible officers, and once management responds, inspect evidence and mark findings **Verified & Closed**.
- Inspect **Security Audit Log** (`/constitution/audit-log/`) to verify the **SHA-256 Hash Chain Verified** banner confirming zero tampering across all sensitive actions.

### System Admin
- Manage user accounts and assign constitutional roles under **Users & Roles** (`/accounts/users/`).
- Monitor application liveness at `/health/` and audit log integrity at `/constitution/audit-log/`.
- Schedule daily verified backups via `python manage.py backup_g10 --include-media --include-json-fixture --verify --keep 30`.

