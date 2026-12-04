"""
Excel (.xlsx) Template Generator & Validation Error Report Exporter for G-10 Data Migration.

Produces 14 ready-to-use Excel workbooks covering all 13 migration categories (splitting Loans
and Loan Repayments cleanly), each containing:
- Styled G-10 Brand Navy header row (frozen)
- Realistic example row showing exact expected formats
- Native Excel DataValidation dropdown lists on every enumerated column
- Dedicated `Instructions` worksheet explaining every column, required rule, and recommended order
"""

from dataclasses import dataclass
from io import BytesIO
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from data_migration.models import MigrationDataType

NAVY_FILL = PatternFill(start_color="0B1F4D", end_color="0B1F4D", fill_type="solid")
EXAMPLE_FILL = PatternFill(start_color="EFF6FF", end_color="EFF6FF", fill_type="solid")
SUBHEAD_FILL = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")
ERR_FILL = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")
HEADER_FONT = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
BOLD_FONT = Font(name="Calibri", size=11, bold=True, color="0F172A")
EXAMPLE_FONT = Font(name="Calibri", size=10, italic=True, color="1E3A8A")
THIN_BORDER = Border(
    left=Side(style="thin", color="CBD5E1"),
    right=Side(style="thin", color="CBD5E1"),
    top=Side(style="thin", color="CBD5E1"),
    bottom=Side(style="thin", color="CBD5E1"),
)


@dataclass(frozen=True)
class ColumnSpec:
    name: str
    required: bool
    example: Any
    description: str
    dropdown: tuple[str, ...] = ()
    width: int = 20


@dataclass(frozen=True)
class TemplateSpec:
    data_type: str
    filename: str
    sheet_name: str
    title: str
    notes: str
    columns: tuple[ColumnSpec, ...]


PAYMENT_METHOD_CHOICES = ("BANK_DEPOSIT", "MPESA", "EFT", "CHEQUE", "CASH")
YES_NO_CHOICES = ("YES", "NO")

TEMPLATE_SPECS: dict[str, TemplateSpec] = {
    MigrationDataType.MEMBERS: TemplateSpec(
        data_type=MigrationDataType.MEMBERS,
        filename="01_g10_members_template.xlsx",
        sheet_name="Members",
        title="1. Members Registry Import Template",
        notes=(
            "Import Members FIRST before any financial or governance sheet. "
            "Phone numbers are automatically normalized to 2547XXXXXXXX / +2547XXXXXXXX. "
            "ID numbers, phone numbers, emails, and member numbers must be unique."
        ),
        columns=(
            ColumnSpec("member_number", True, "G10-001", "Unique G-10 member number (e.g. G10-001).", width=18),
            ColumnSpec("full_name", True, "John Kamau Mwangi", "Member's full legal name.", width=26),
            ColumnSpec("id_number", True, "22445566", "Unique Kenyan National ID or Passport number.", width=18),
            ColumnSpec("phone", True, "254712345678", "Kenyan mobile number (07... or 2547... or +2547...).", width=18),
            ColumnSpec("email", True, "john.kamau@example.com", "Unique email address for login & statements.", width=28),
            ColumnSpec(
                "membership_type",
                True,
                "FOUNDING",
                "FOUNDING (Ksh 100,000 entry share) or JOINING (Ksh 500,000 entry share).",
                dropdown=("FOUNDING", "JOINING"),
                width=18,
            ),
            ColumnSpec("date_joined", True, "2019-04-28", "Date joined (YYYY-MM-DD, not in the future).", width=16),
            ColumnSpec(
                "status",
                True,
                "ACTIVE",
                "Current membership status.",
                dropdown=("ACTIVE", "SUSPENDED", "RESIGNED", "EXPELLED", "DECEASED"),
                width=16,
            ),
        ),
    ),
    MigrationDataType.NEXT_OF_KIN: TemplateSpec(
        data_type=MigrationDataType.NEXT_OF_KIN,
        filename="02_g10_next_of_kin_template.xlsx",
        sheet_name="NextOfKin",
        title="2. Confidential Next of Kin Import Template",
        notes=(
            "Confidential records stored encrypted at rest (Secretary & own member only). "
            "Cumulative allocation_percentage per member must not exceed 100.00%."
        ),
        columns=(
            ColumnSpec("member_number", True, "G10-001", "Existing member number.", width=18),
            ColumnSpec("full_name", True, "Mary Wanjiku Kamau", "Full name of nominee / trustee.", width=26),
            ColumnSpec(
                "relationship",
                True,
                "SPOUSE",
                "Relationship to member.",
                dropdown=("SPOUSE", "CHILD", "PARENT", "SIBLING", "TRUSTEE", "OTHER"),
                width=16,
            ),
            ColumnSpec("phone", True, "254722112233", "Nominee phone number.", width=18),
            ColumnSpec("id_number", False, "25667788", "Nominee National ID / Passport (encrypted at rest).", width=18),
            ColumnSpec("allocation_percentage", False, "100.00", "Benefit percentage (1 to 100; default 100.00).", width=20),
            ColumnSpec("is_primary", False, "YES", "Primary nominee? YES or NO.", dropdown=YES_NO_CHOICES, width=14),
            ColumnSpec("is_trustee", False, "NO", "Appointed trustee? YES or NO.", dropdown=YES_NO_CHOICES, width=14),
            ColumnSpec("email", False, "mary.kamau@example.com", "Optional email address.", width=24),
            ColumnSpec("address", False, "P.O. Box 2250-30200, Kitale", "Optional postal / physical address.", width=28),
        ),
    ),
    MigrationDataType.ENTRY_SHARES: TemplateSpec(
        data_type=MigrationDataType.ENTRY_SHARES,
        filename="03_g10_entry_shares_template.xlsx",
        sheet_name="EntryShares",
        title="3. Entry Shares & Instalments Import Template",
        notes=(
            "Use this sheet for detailed historical entry share payments (Founding Ksh 100,000 or "
            "Joining Ksh 500,000). Skip if entry shares are already included in Opening Balances."
        ),
        columns=(
            ColumnSpec("member_number", True, "G10-001", "Existing member number.", width=18),
            ColumnSpec("total_entry_share", True, "100000.00", "Total entry share obligation (e.g. 100000 or 500000).", width=20),
            ColumnSpec("amount_paid", True, "100000.00", "Positive payment amount recorded on this date.", width=18),
            ColumnSpec("payment_date", True, "2019-06-30", "Actual historical payment date (YYYY-MM-DD).", width=16),
            ColumnSpec("payment_method", True, "BANK_DEPOSIT", "Payment channel.", dropdown=PAYMENT_METHOD_CHOICES, width=18),
            ColumnSpec("receipt_number", False, "OLD-RCT-0001", "Original unique paper receipt number (auto-generated if blank).", width=20),
            ColumnSpec("reference", False, "IM-SLIP-1001", "Bank slip / M-Pesa / EFT reference.", width=20),
            ColumnSpec("notes", False, "Founding entry share paid in full", "Optional remarks.", width=28),
        ),
    ),
    MigrationDataType.MONTHLY_CONTRIBUTIONS: TemplateSpec(
        data_type=MigrationDataType.MONTHLY_CONTRIBUTIONS,
        filename="04_g10_monthly_contributions_template.xlsx",
        sheet_name="MonthlyContributions",
        title="4. Monthly Contributions History Import Template",
        notes=(
            "Recommended for the current financial year (detailed history). "
            "Uses ConstitutionSetting effective_from rate for each historic month. "
            "Duplicate (member_number + month + amounts) rows are automatically flagged."
        ),
        columns=(
            ColumnSpec("member_number", True, "G10-001", "Existing member number.", width=18),
            ColumnSpec("month", True, "2026-01", "Contribution period in YYYY-MM format (e.g. 2026-01).", width=14),
            ColumnSpec("share_paid", False, "15000.00", "Monthly share amount paid (KES; >= 0, at least share or welfare > 0).", width=16),
            ColumnSpec("welfare_paid", False, "1500.00", "Monthly welfare amount paid (KES; >= 0).", width=16),
            ColumnSpec("payment_date", True, "2026-01-25", "Actual payment date (YYYY-MM-DD).", width=16),
            ColumnSpec("payment_method", True, "BANK_DEPOSIT", "Payment method.", dropdown=PAYMENT_METHOD_CHOICES, width=18),
            ColumnSpec("receipt_number", False, "G10-RCT-2026-0001", "Original unique paper receipt number (preserved if provided).", width=22),
            ColumnSpec("reference", False, "MPESA-UAB12345", "Bank slip or M-Pesa code.", width=20),
            ColumnSpec("notes", False, "January 2026 contribution", "Optional notes.", width=26),
        ),
    ),
    MigrationDataType.OPENING_BALANCES: TemplateSpec(
        data_type=MigrationDataType.OPENING_BALANCES,
        filename="05_g10_opening_balances_template.xlsx",
        sheet_name="OpeningBalances",
        title="5. Opening Balances per Member Import Template",
        notes=(
            "Fast cut-over for closed prior years: posts one Opening Balance ledger + balanced GL journal "
            "per member against GL 3095 (Opening Balance Equity) as at as_of_date (recommended: day before "
            "current year starts, or Go-Live Date)."
        ),
        columns=(
            ColumnSpec("member_number", True, "G10-001", "Existing member number.", width=18),
            ColumnSpec("as_of_date", True, "2025-12-31", "Opening balance valuation date (YYYY-MM-DD).", width=16),
            ColumnSpec("shares_balance", False, "850000.00", "Cumulative member shares balance as at date (>= 0).", width=18),
            ColumnSpec("welfare_balance", False, "72000.00", "Cumulative member welfare contributions as at date (>= 0).", width=18),
            ColumnSpec("fines_owed", False, "1000.00", "Unpaid historical fines owed as at date (>= 0).", width=16),
            ColumnSpec("notes", False, "Opening balance brought forward from 2025 audited books", "Optional audit note.", width=32),
        ),
    ),
    MigrationDataType.LOANS: TemplateSpec(
        data_type=MigrationDataType.LOANS,
        filename="06a_g10_loans_template.xlsx",
        sheet_name="Loans",
        title="6a. Loans Import Template (Full History or Opening Balance)",
        notes=(
            "Supports BOTH modes:\n"
            "(A) Full History (opening_balance_only = NO): creates loan with original terms & full schedule; "
            "then import past repayments using Template 6b.\n"
            "(B) Running Loan Opening Balance (opening_balance_only = YES): supply opening_principal, "
            "opening_interest, opening_penalty, next_due_date, remaining_installments to generate only remaining schedule.\n"
            "Set legacy_terms = YES to preserve historical interest rate/instalment without applying current rules."
        ),
        columns=(
            ColumnSpec("loan_number", True, "G10-LN-2025-0012", "Unique original loan number.", width=20),
            ColumnSpec("member_number", True, "G10-001", "Existing borrower member number.", width=18),
            ColumnSpec(
                "loan_type",
                True,
                "LONG_TERM_SECURED",
                "Constitutional loan type.",
                dropdown=("EMERGENCY", "SHORT_TERM", "LONG_TERM_UNSECURED", "LONG_TERM_SECURED"),
                width=22,
            ),
            ColumnSpec("amount", True, "600000.00", "Original approved/disbursed principal (KES).", width=16),
            ColumnSpec("rate_pct", True, "15.00", "Original rate (% flat for Emergency/Short-Term; % annual for Long-Term).", width=14),
            ColumnSpec("term_months", True, "24", "Original tenure in months.", width=14),
            ColumnSpec("start_date", True, "2025-06-01", "Original disbursement/start date (YYYY-MM-DD).", width=16),
            ColumnSpec("processing_fee", False, "3000.00", "Original processing fee charged (KES; >= 0).", width=16),
            ColumnSpec(
                "status",
                True,
                "ACTIVE",
                "Current loan status.",
                dropdown=("ACTIVE", "CLEARED", "DEFAULTED"),
                width=14,
            ),
            ColumnSpec("collateral_note", False, "Logbook KDC 123A verified by advocate", "Collateral summary / note.", width=28),
            ColumnSpec(
                "interest_method",
                False,
                "REDUCING_BALANCE_EQUAL_PRINCIPAL",
                "Interest calculation method.",
                dropdown=("FLAT", "REDUCING_BALANCE_EQUAL_PRINCIPAL", "REDUCING_BALANCE_EMI"),
                width=30,
            ),
            ColumnSpec("legacy_terms", False, "YES", "Flag as Legacy Terms (preserve historic rate/instalment)? YES/NO.", dropdown=YES_NO_CHOICES, width=14),
            ColumnSpec("legacy_installment_amount", False, "", "Optional fixed historic monthly instalment (KES).", width=22),
            ColumnSpec("opening_balance_only", False, "NO", "YES = generate remaining schedule from opening balances; NO = full schedule.", dropdown=YES_NO_CHOICES, width=20),
            ColumnSpec("opening_principal", False, "", "Required if opening_balance_only=YES: outstanding principal.", width=18),
            ColumnSpec("opening_interest", False, "", "If opening_balance_only=YES: unpaid/remaining interest.", width=18),
            ColumnSpec("opening_penalty", False, "", "If opening_balance_only=YES: unpaid penalty to date.", width=18),
            ColumnSpec("next_due_date", False, "", "Required if opening_balance_only=YES: next instalment due date (YYYY-MM-DD).", width=18),
            ColumnSpec("remaining_installments", False, "", "Required if opening_balance_only=YES: count of remaining instalments.", width=22),
        ),
    ),
    MigrationDataType.LOAN_REPAYMENTS: TemplateSpec(
        data_type=MigrationDataType.LOAN_REPAYMENTS,
        filename="06b_g10_loan_repayments_template.xlsx",
        sheet_name="LoanRepayments",
        title="6b. Loan Repayments History Import Template",
        notes=(
            "Import AFTER Template 6a (Loans). If penalty, interest, and principal are entered, "
            "their sum MUST equal amount exactly. Cumulative repayments must not exceed loan balance."
        ),
        columns=(
            ColumnSpec("loan_number", True, "G10-LN-2025-0012", "Existing loan number from Template 6a.", width=20),
            ColumnSpec("payment_date", True, "2025-07-01", "Actual repayment date (YYYY-MM-DD).", width=16),
            ColumnSpec("amount", True, "32500.00", "Total repayment amount (KES, > 0).", width=16),
            ColumnSpec("penalty", False, "0.00", "Penalty portion (KES >= 0).", width=14),
            ColumnSpec("interest", False, "7500.00", "Interest portion (KES >= 0).", width=14),
            ColumnSpec("principal", False, "25000.00", "Principal portion (KES >= 0). Penalty+Interest+Principal = amount.", width=16),
            ColumnSpec("payment_method", True, "BANK_DEPOSIT", "Payment channel.", dropdown=PAYMENT_METHOD_CHOICES, width=18),
            ColumnSpec("receipt_number", False, "OLD-LRCT-0001", "Original unique repayment receipt number.", width=20),
            ColumnSpec("reference", False, "IM-DEP-7721", "Bank slip or M-Pesa reference.", width=20),
            ColumnSpec("notes", False, "Instalment #1 repayment", "Optional remarks.", width=26),
        ),
    ),
    MigrationDataType.FINES: TemplateSpec(
        data_type=MigrationDataType.FINES,
        filename="07_g10_fines_template.xlsx",
        sheet_name="Fines",
        title="7. Fines & Penalties Import Template",
        notes=(
            "Import historical paid or unpaid constitutional fines. Paid fines also post a balanced "
            "double-entry journal (DR Bank/M-Pesa / CR 4030 Penalty & Fine Income)."
        ),
        columns=(
            ColumnSpec("member_number", True, "G10-001", "Existing member number.", width=18),
            ColumnSpec(
                "fine_type",
                True,
                "LATENESS",
                "Fine category.",
                dropdown=(
                    "LATENESS",
                    "ABSENT_WITH_APOLOGY",
                    "ABSENT_WITHOUT_APOLOGY",
                    "DRUNK_AND_DISORDERLY",
                    "MONTHLY_SHARE_DEFAULT",
                ),
                width=24,
            ),
            ColumnSpec("amount", True, "500.00", "Fine amount (KES, > 0; preserves historical rate).", width=16),
            ColumnSpec("incident_date", True, "2026-01-04", "Incident / meeting date (YYYY-MM-DD).", width=16),
            ColumnSpec("status", True, "PAID", "PAID or UNPAID.", dropdown=("PAID", "UNPAID"), width=14),
            ColumnSpec("paid_date", False, "2026-01-04", "Required if status=PAID (YYYY-MM-DD).", width=16),
            ColumnSpec("payment_method", False, "CASH", "Payment method if PAID.", dropdown=PAYMENT_METHOD_CHOICES, width=18),
            ColumnSpec("receipt_number", False, "OLD-FN-001", "Original fine receipt number if PAID.", width=18),
            ColumnSpec("meeting_reference", False, "Regular Meeting Jan 2026", "Meeting reference.", width=24),
            ColumnSpec("description", False, "Arrived 25 minutes late", "Description / remarks.", width=28),
        ),
    ),
    MigrationDataType.WELFARE: TemplateSpec(
        data_type=MigrationDataType.WELFARE,
        filename="08_g10_welfare_claims_refunds_template.xlsx",
        sheet_name="WelfareClaimsRefunds",
        title="8. Welfare Claims & Refunds Import Template",
        notes=(
            "Import historical welfare payouts (refundable advances) and any refunds already collected. "
            "Posts balanced GL entries (1120 Welfare Advances Receivable vs Bank/M-Pesa)."
        ),
        columns=(
            ColumnSpec("claim_number", True, "G10-WLF-2025-0001", "Unique claim code.", width=20),
            ColumnSpec("member_number", True, "G10-001", "Existing member number.", width=18),
            ColumnSpec(
                "event_type",
                True,
                "SICK_MEMBER",
                "Constitutional welfare event type.",
                dropdown=("SICK_MEMBER", "SICK_SPOUSE", "DEATH_MEMBER", "DEATH_SPOUSE", "DEATH_PARENT", "DEATH_CHILD"),
                width=20,
            ),
            ColumnSpec("beneficiary_name", True, "John Kamau Mwangi", "Recipient name.", width=24),
            ColumnSpec("event_date", True, "2025-08-10", "Date of admission / event (YYYY-MM-DD).", width=16),
            ColumnSpec("entitled_amount", True, "100000.00", "Payout amount advanced (KES, > 0).", width=18),
            ColumnSpec("disbursed_date", False, "2025-08-12", "Payout disbursement date (YYYY-MM-DD).", width=16),
            ColumnSpec("refund_amount", False, "40000.00", "Total refunded so far (KES, >= 0, <= entitled_amount).", width=18),
            ColumnSpec("refund_date", False, "2025-11-30", "Date of refund (required if refund_amount > 0).", width=16),
            ColumnSpec("payment_method", False, "BANK_DEPOSIT", "Payout / refund payment channel.", dropdown=PAYMENT_METHOD_CHOICES, width=18),
            ColumnSpec("reference", False, "IM-WLF-2025-01", "Bank / M-Pesa reference.", width=20),
            ColumnSpec("description", False, "Hospital admission support", "Claim summary.", width=28),
        ),
    ),
    MigrationDataType.INVESTMENTS: TemplateSpec(
        data_type=MigrationDataType.INVESTMENTS,
        filename="09_g10_investments_template.xlsx",
        sheet_name="Investments",
        title="9. Investment Projects & Member Contributions Import Template",
        notes=(
            "Creates each unique project_code automatically (or appends to an existing project) "
            "and records each member's investment contribution with balanced GL postings (DR 1020 / CR 3020)."
        ),
        columns=(
            ColumnSpec("project_code", True, "G10-INV-2024-01", "Unique project code.", width=18),
            ColumnSpec("project_name", True, "Kitale Prime Plots Phase 1", "Investment project title.", width=28),
            ColumnSpec(
                "category",
                True,
                "LAND_ACQUISITION",
                "Investment category.",
                dropdown=("REAL_ESTATE", "LAND_ACQUISITION", "COMMERCIAL_PROPERTY", "AGRICULTURE", "TREASURY_SECURITIES", "OTHER"),
                width=22,
            ),
            ColumnSpec("location", False, "Kitale Town, Trans-Nzoia", "Project location.", width=24),
            ColumnSpec("target_capital", True, "5000000.00", "Target total project capital (KES).", width=18),
            ColumnSpec(
                "project_status",
                True,
                "COMMENCED",
                "Current project status.",
                dropdown=("PROPOSED", "FUNDRAISING", "COMMENCED", "COMPLETED"),
                width=18,
            ),
            ColumnSpec("member_number", True, "G10-001", "Existing contributing member number.", width=18),
            ColumnSpec("contribution_amount", True, "500000.00", "Member contribution amount (KES, > 0).", width=20),
            ColumnSpec("contribution_date", True, "2024-10-15", "Actual contribution date (YYYY-MM-DD).", width=16),
            ColumnSpec("payment_method", True, "BANK_DEPOSIT", "Payment channel.", dropdown=PAYMENT_METHOD_CHOICES, width=18),
            ColumnSpec("reference", False, "PROJ-SLIP-001", "Bank slip / transfer ref.", width=20),
            ColumnSpec("notes", False, "Full plot share contribution", "Optional notes.", width=26),
        ),
    ),
    MigrationDataType.MEETINGS: TemplateSpec(
        data_type=MigrationDataType.MEETINGS,
        filename="10_g10_meetings_attendance_template.xlsx",
        sheet_name="MeetingsAttendance",
        title="10. Meetings, Attendance & Minutes Import Template",
        notes=(
            "Rows sharing the same (meeting_date + meeting_type) are automatically grouped into one Meeting. "
            "Imported historical attendance NEVER auto-generates new fines or notifications."
        ),
        columns=(
            ColumnSpec("meeting_date", True, "2026-01-04", "Date the meeting was held (YYYY-MM-DD).", width=16),
            ColumnSpec(
                "meeting_type",
                True,
                "REGULAR",
                "Meeting type.",
                dropdown=("REGULAR", "AGM", "SPECIAL_GM", "EMERGENCY"),
                width=18,
            ),
            ColumnSpec("title", True, "Regular Monthly Meeting — Jan 2026", "Meeting title.", width=30),
            ColumnSpec("venue", False, "Kitale", "Venue (defaults to Kitale).", width=18),
            ColumnSpec("minutes_summary", False, "Confirmed previous minutes; reviewed 2026 budget.", "Summary of minutes/resolutions.", width=34),
            ColumnSpec("member_number", True, "G10-001", "Existing member number for attendance row.", width=18),
            ColumnSpec(
                "attendance_status",
                True,
                "PRESENT_ON_TIME",
                "Roll call attendance status.",
                dropdown=("PRESENT_ON_TIME", "LATE", "ABSENT_WITH_APOLOGY", "ABSENT_WITHOUT_APOLOGY"),
                width=24,
            ),
            ColumnSpec("apology_reason", False, "", "Optional apology note.", width=24),
        ),
    ),
    MigrationDataType.OFFICE_BEARERS: TemplateSpec(
        data_type=MigrationDataType.OFFICE_BEARERS,
        filename="11_g10_office_bearers_template.xlsx",
        sheet_name="OfficeBearers",
        title="11. Office Bearers & Terms Import Template",
        notes="Import past and current elected office bearer terms (2-year constitutional tenure).",
        columns=(
            ColumnSpec(
                "office",
                True,
                "CHAIRPERSON",
                "Constitutional elected office.",
                dropdown=("CHAIRPERSON", "SECRETARY", "TREASURER", "CHIEF_WHIP"),
                width=18,
            ),
            ColumnSpec("member_number", True, "G10-001", "Existing member number.", width=18),
            ColumnSpec("start_date", True, "2025-01-01", "Term start date (YYYY-MM-DD).", width=16),
            ColumnSpec("end_date", True, "2026-12-31", "Expected or actual end date (YYYY-MM-DD).", width=16),
            ColumnSpec(
                "term_status",
                True,
                "ACTIVE",
                "Status of this term.",
                dropdown=("ACTIVE", "COMPLETED", "RESIGNED", "REMOVED"),
                width=16,
            ),
            ColumnSpec("notes", False, "Elected at Nov 2024 AGM", "Optional term notes.", width=28),
        ),
    ),
    MigrationDataType.DIVIDENDS: TemplateSpec(
        data_type=MigrationDataType.DIVIDENDS,
        filename="12_g10_dividends_template.xlsx",
        sheet_name="PastDividends",
        title="12. Past Years Dividends Paid Import Template",
        notes=(
            "Groups rows by financial_year into historical PAID DividendCycle records, "
            "creates DividendAllocation rows per member, and posts balanced GL dividend payout entries."
        ),
        columns=(
            ColumnSpec("financial_year", True, "2025", "Financial year (e.g. 2024 or 2025).", width=16),
            ColumnSpec("member_number", True, "G10-001", "Existing member number.", width=18),
            ColumnSpec("amount", True, "24500.00", "Net dividend paid to member (KES, > 0).", width=18),
            ColumnSpec("paid_date", True, "2025-12-15", "Date dividend was paid (YYYY-MM-DD).", width=16),
            ColumnSpec("payment_method", True, "EFT", "Payout channel.", dropdown=PAYMENT_METHOD_CHOICES, width=18),
            ColumnSpec("receipt_number", False, "DIV-2025-001", "Optional payout receipt/voucher ref.", width=20),
            ColumnSpec("notes", False, "FY 2025 AGM approved dividend", "Optional notes.", width=28),
        ),
    ),
    MigrationDataType.ACCOUNT_OPENING_BALANCES: TemplateSpec(
        data_type=MigrationDataType.ACCOUNT_OPENING_BALANCES,
        filename="13_g10_account_opening_balances_template.xlsx",
        sheet_name="AccountBalances",
        title="13. Bank, Project & M-Pesa Account Opening Balances Template",
        notes=(
            "Posts opening cash/bank balances as at the cut-over date against GL 3095 (Opening Balance Equity): "
            "DR Main Bank (1010) / Project Bank (1020) / M-Pesa Clearing (1015) / Petty Cash (1030) / CR 3095."
        ),
        columns=(
            ColumnSpec(
                "account_type",
                True,
                "MAIN_BANK",
                "Bank / cash account code.",
                dropdown=("MAIN_BANK", "PROJECT_BANK", "MPESA_CLEARING", "PETTY_CASH"),
                width=22,
            ),
            ColumnSpec("as_of_date", True, "2025-12-31", "Opening balance date (YYYY-MM-DD).", width=16),
            ColumnSpec("balance", True, "2450000.00", "Verified cash/bank statement balance (KES, > 0).", width=20),
            ColumnSpec("reference", False, "IM-STMT-2025-12-31", "Bank statement / M-Pesa statement reference.", width=24),
            ColumnSpec("notes", False, "Closing I&M Kitale bank statement balance as at 31 Dec 2025", "Optional note.", width=34),
        ),
    ),
}


def get_template_spec(data_type: str) -> TemplateSpec:
    if data_type not in TEMPLATE_SPECS:
        raise KeyError(f"Unknown migration data type: {data_type}")
    return TEMPLATE_SPECS[data_type]


def build_template_xlsx(data_type: str) -> tuple[str, bytes]:
    """Generate a styled Excel template workbook with dropdowns, example row & Instructions sheet."""
    spec = get_template_spec(data_type)
    wb = Workbook()

    # Sheet 1: Data Sheet
    ws = wb.active
    ws.title = spec.sheet_name
    ws.freeze_panes = "A2"

    for col_idx, col in enumerate(spec.columns, start=1):
        cell = ws.cell(row=1, column=col_idx, value=col.name)
        cell.fill = NAVY_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = THIN_BORDER

        ex_cell = ws.cell(row=2, column=col_idx, value=col.example)
        ex_cell.fill = EXAMPLE_FILL
        ex_cell.font = EXAMPLE_FONT
        ex_cell.border = THIN_BORDER

        col_letter = get_column_letter(col_idx)
        ws.column_dimensions[col_letter].width = col.width

        if col.dropdown:
            formula = '"' + ",".join(col.dropdown) + '"'
            dv = DataValidation(type="list", formula1=formula, allow_blank=not col.required)
            dv.errorTitle = "Invalid Selection"
            dv.error = f"Select one of: {', '.join(col.dropdown)}"
            ws.add_data_validation(dv)
            dv.add(f"{col_letter}2:{col_letter}500")

    ws.row_dimensions[1].height = 26

    # Sheet 2: Instructions Sheet
    inst = wb.create_sheet(title="Instructions")
    inst.merge_cells("A1:E1")
    title_cell = inst["A1"]
    title_cell.value = f"G-10 Self Help Group — {spec.title}"
    title_cell.fill = NAVY_FILL
    title_cell.font = Font(name="Calibri", size=13, bold=True, color="FFFFFF")
    title_cell.alignment = Alignment(horizontal="left", vertical="center")
    inst.row_dimensions[1].height = 28

    inst.merge_cells("A2:E2")
    note_cell = inst["A2"]
    note_cell.value = spec.notes
    note_cell.alignment = Alignment(wrap_text=True, vertical="top")
    inst.row_dimensions[2].height = 46

    headers = ["Column Name", "Required?", "Example Value", "Allowed Dropdown Values", "Field Description"]
    for idx, h in enumerate(headers, start=1):
        c = inst.cell(row=4, column=idx, value=h)
        c.fill = SUBHEAD_FILL
        c.font = BOLD_FONT
        c.border = THIN_BORDER

    for r_offset, col in enumerate(spec.columns, start=5):
        vals = [
            col.name,
            "YES" if col.required else "Optional",
            str(col.example),
            ", ".join(col.dropdown) if col.dropdown else "Free text / Date / Amount",
            col.description,
        ]
        for c_idx, val in enumerate(vals, start=1):
            c = inst.cell(row=r_offset, column=c_idx, value=val)
            c.border = THIN_BORDER
            c.alignment = Alignment(wrap_text=True, vertical="top")

    inst.column_dimensions["A"].width = 26
    inst.column_dimensions["B"].width = 12
    inst.column_dimensions["C"].width = 24
    inst.column_dimensions["D"].width = 34
    inst.column_dimensions["E"].width = 52

    buf = BytesIO()
    wb.save(buf)
    return spec.filename, buf.getvalue()


def build_error_report_xlsx(
    *,
    data_type: str,
    errors: list[dict],
    source_filename: str = "",
) -> bytes:
    """Export row-by-row validation errors (Row, Column, Value, Reason) as a clean Excel report."""
    wb = Workbook()
    ws = wb.active
    ws.title = "ValidationErrors"
    ws.freeze_panes = "A4"

    ws.merge_cells("A1:D1")
    t = ws["A1"]
    t.value = f"G-10 Data Migration Validation Error Report — {data_type}"
    t.fill = NAVY_FILL
    t.font = HEADER_FONT
    ws.row_dimensions[1].height = 24

    ws.merge_cells("A2:D2")
    ws["A2"] = f"Source file: {source_filename or 'Uploaded file'} | Total errors: {len(errors)}"

    cols = [("Row #", 10), ("Column / Cell", 24), ("Entered Value", 28), ("Error Reason", 64)]
    for idx, (label, width) in enumerate(cols, start=1):
        c = ws.cell(row=3, column=idx, value=label)
        c.fill = SUBHEAD_FILL
        c.font = BOLD_FONT
        c.border = THIN_BORDER
        ws.column_dimensions[get_column_letter(idx)].width = width

    for r_idx, err in enumerate(errors, start=4):
        vals = [
            err.get("row", ""),
            err.get("column", ""),
            str(err.get("value", "")),
            err.get("reason", ""),
        ]
        for c_idx, val in enumerate(vals, start=1):
            c = ws.cell(row=r_idx, column=c_idx, value=val)
            c.fill = ERR_FILL
            c.border = THIN_BORDER
            c.alignment = Alignment(wrap_text=True, vertical="top")

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()

