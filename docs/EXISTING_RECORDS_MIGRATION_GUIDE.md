# How to Enter Existing Records (Data Migration Guide) — G-10 Self Help Group

This guide walks the **System Admin** and **Treasurer** through migrating G-10 Self Help Group's paper and Excel records safely into the portal without triggering false fines, retroactive penalties, notifications, or M-Pesa charges.

---

## Choose Your Migration Strategy

You can combine **two approaches** cleanly:

1. **Opening Balances (Fast — Closed Prior Years)**
   Enter each member's closing shares, welfare, unpaid fines, and cash/bank balances as at a cut-over date (e.g. `2025-12-31`). Each entry posts a balanced double-entry journal against `3095 — Opening Balance Equity`.
2. **Full History (Detailed — Current Year & Running Loans)**
   Enter individual dated payments, loans, repayments, fines, welfare claims, investments, and meetings using their original dates and paper receipt numbers.

**Recommended Default for G-10:**
- **Opening Balances** as at the end of the last audited financial year (e.g. `31 Dec 2025`) for all older closed years.
- **Full History** for the current financial year (monthly contributions, fines, meetings) and for every loan that is still running (or use Running Loan Opening Balance mode to generate only remaining instalments).

---

## Exact Recommended Order of Imports

Follow this exact sequence so parent records always exist before child records reference them:

1. **Enable Data Migration Mode** — Go to **System Settings → Data & Maintenance**, toggle **Data Migration Mode ON**, and set the **Go-Live / Cut-Over Date**. While ON:
   - Zero SMS, zero email, and zero in-app notifications are sent.
   - Automatic month-end penalties, 5% loan late penalties, reminders, and crons are suppressed.
   - M-Pesa Daraja API calls are disabled.
2. **Import 1 — Members** (`01_g10_members_template.xlsx`) — Member numbers, full names, unique National IDs, Kenyan phones (`2547XXXXXXXX`), emails, `FOUNDING` / `JOINING`, join dates, and statuses.
3. **Import 2 — Confidential Next of Kin** (`02_g10_next_of_kin_template.xlsx`) — Encrypted at rest; cumulative allocation per member <= 100%.
4. **Import 3 — Bank, Project & M-Pesa Account Opening Balances** (`13_g10_account_opening_balances_template.xlsx`) — Verified bank statement balances for I&M Main Account (`1010`), Project Bank (`1020`), M-Pesa Clearing (`1015`), and Petty Cash (`1030`).
5. **Import 4 — Member Opening Balances** (`05_g10_opening_balances_template.xlsx`) *and/or* **Entry Shares** (`03_g10_entry_shares_template.xlsx`) — Prior closed years' shares, welfare, and unpaid fines per member.
6. **Import 5 — Monthly Contributions History** (`04_g10_monthly_contributions_template.xlsx`) *or* **Fast Bulk-Entry Grid** (`/migration/bulk-entry/`) — Current year monthly share & welfare receipts (honors historic constitutional rates via `effective_from`, preserves original paper receipt numbers).
7. **Import 6a — Loans** (`06a_g10_loans_template.xlsx`) — Both full-history loans and running loans with `opening_balance_only = YES` and `legacy_terms = YES`.
8. **Import 6b — Loan Repayments** (`06b_g10_loan_repayments_template.xlsx`) — Past repayments for full-history loans; validates `penalty + interest + principal == amount` and balances.
9. **Import 7 — Fines & Penalties** (`07_g10_fines_template.xlsx`) — Paid and unpaid fines with original dates & amounts.
10. **Import 8 — Welfare Claims & Refunds** (`08_g10_welfare_claims_refunds_template.xlsx`) — Disbursed refundable welfare advances and refunds collected.
11. **Import 9 — Investment Projects & Member Contributions** (`09_g10_investments_template.xlsx`) — Projects and per-member equity holdings.
12. **Import 10 — Meetings, Attendance & Minutes** (`10_g10_meetings_attendance_template.xlsx`) — Past meetings and roll-call history (never generates retroactive fines).
13. **Import 11 — Office Bearers & Terms** (`11_g10_office_bearers_template.xlsx`) — Historical and active elected officers.
14. **Import 12 — Past Years Dividends Paid** (`12_g10_dividends_template.xlsx`) — Historical AGM dividend cycles & payouts.

---

## Reconciliation, Member Verification & Finalization Checklist

- [ ] Run **Dry Run** on every upload first and inspect the preview totals.
- [ ] If a batch has an error, click **Download Error Report (.xlsx)**, fix the highlighted rows, or click **Rollback Batch** on any imported batch before finalization.
- [ ] Open **Reconciliation** (`/migration/reconciliation/`) and enter the **7 Control Totals** from G-10's audited books (Total Shares, Welfare Fund, Loans Outstanding, Fines Owed, Main Bank, Project Bank, M-Pesa).
- [ ] Export the Reconciliation Report (**Excel** and **PDF**) and share with the **Auditor** for independent verification.
- [ ] Resolve every non-zero variance by fixing the import OR posting an explained adjustment approved by **both the Treasurer and the Chairperson**.
- [ ] Ask every member to review their **Pre-Go-Live Statement Preview** (`/migration/statements/`) and click **Confirm my statement** (or **Dispute** with comment for the Treasurer to resolve).
- [ ] Click **Finalize Migration**. Data Migration Mode switches OFF and all records dated on or before the Go-Live Date become read-only (correctable only via audited reversal entries).

---

## CLI Commands (Large Files & Sandbox Testing on cPanel)

```bash
# Dry-run validate a large Excel or CSV file in 200-row chunks
python manage.py import_records monthly_contributions /path/to/2026_contribs.xlsx --dry-run

# Commit the import atomically
python manage.py import_records monthly_contributions /path/to/2026_contribs.xlsx --chunk-size 200 --user treasurer@g10.or.ke

# Load a small fake dataset on a staging/test copy to practice the workflow
python manage.py load_sample_data --go-live-date 2025-12-31
```

