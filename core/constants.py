"""Canonical keys and initial defaults for every rule in the G-10 Constitution."""

from dataclasses import dataclass
from datetime import date

from django.db import models

# Official group formation date (28 April 2019, Kitale, Kenya)
GROUP_FORMATION_DATE = date(2019, 4, 28)


class RecordSource(models.TextChoices):
    """Provenance tag distinguishing live operational entries from migrated/backdated history."""

    LIVE = "LIVE", "Live"
    IMPORTED = "IMPORTED", "Imported"
    BACKDATED = "BACKDATED", "Backdated"


class ConstitutionKey:
    """Canonical machine-readable keys for all G-10 constitutional rules."""

    # Shares & Monthly Contributions
    FOUNDING_ENTRY_SHARE = "FOUNDING_ENTRY_SHARE"
    FOUNDING_ENTRY_SHARE_MONTHS = "FOUNDING_ENTRY_SHARE_MONTHS"
    JOINING_ENTRY_SHARE = "JOINING_ENTRY_SHARE"
    JOINING_CASH_DEPOSIT = "JOINING_CASH_DEPOSIT"
    JOINING_SHARE_BALANCE = "JOINING_SHARE_BALANCE"
    JOINING_BALANCE_MONTHS = "JOINING_BALANCE_MONTHS"
    MONTHLY_SHARE_CONTRIBUTION = "MONTHLY_SHARE_CONTRIBUTION"
    SHARE_DEFAULT_EXPULSION_MONTHS = "SHARE_DEFAULT_EXPULSION_MONTHS"

    # Loans, Interest Rates, Fees, Penalties & Caps
    LOAN_BACKDATE_MONTHS = "LOAN_BACKDATE_MONTHS"
    LOAN_PROCESSING_FEE_PCT = "LOAN_PROCESSING_FEE_PCT"
    LOAN_LATE_PENALTY_MONTHLY_PCT = "LOAN_LATE_PENALTY_MONTHLY_PCT"
    EMERGENCY_LOAN_INTEREST_PCT = "EMERGENCY_LOAN_INTEREST_PCT"
    EMERGENCY_LOAN_MAX_MONTHS = "EMERGENCY_LOAN_MAX_MONTHS"
    SHORT_TERM_LOAN_INTEREST_PCT = "SHORT_TERM_LOAN_INTEREST_PCT"
    SHORT_TERM_LOAN_MAX_MONTHS = "SHORT_TERM_LOAN_MAX_MONTHS"
    LONG_TERM_LOAN_ANNUAL_INTEREST_PCT = "LONG_TERM_LOAN_ANNUAL_INTEREST_PCT"
    LONG_TERM_LOAN_MONTHLY_INTEREST_PCT = "LONG_TERM_LOAN_MONTHLY_INTEREST_PCT"
    LONG_TERM_LOAN_MIN_MONTHS = "LONG_TERM_LOAN_MIN_MONTHS"
    LONG_TERM_LOAN_MAX_MONTHS = "LONG_TERM_LOAN_MAX_MONTHS"
    LONG_TERM_UNSECURED_CAP_PCT = "LONG_TERM_UNSECURED_CAP_PCT"
    LONG_TERM_SECURED_MIN_PCT = "LONG_TERM_SECURED_MIN_PCT"
    LONG_TERM_50PCT_INTERPRETATION = "LONG_TERM_50PCT_INTERPRETATION"
    TOP_UP_MIN_REPAID_PCT = "TOP_UP_MIN_REPAID_PCT"
    TOP_UP_MAX_TOTAL_MONTHS = "TOP_UP_MAX_TOTAL_MONTHS"
    LOAN_ARREARS_AGM_DEDUCTION_MONTHS = "LOAN_ARREARS_AGM_DEDUCTION_MONTHS"

    # Welfare Contribution & Payouts
    MONTHLY_WELFARE_CONTRIBUTION = "MONTHLY_WELFARE_CONTRIBUTION"
    WELFARE_SICK_MEMBER_PAYOUT = "WELFARE_SICK_MEMBER_PAYOUT"
    WELFARE_SICK_SPOUSE_PAYOUT = "WELFARE_SICK_SPOUSE_PAYOUT"
    WELFARE_DEATH_MEMBER_PAYOUT = "WELFARE_DEATH_MEMBER_PAYOUT"
    WELFARE_DEATH_DEPENDENT_PAYOUT = "WELFARE_DEATH_DEPENDENT_PAYOUT"

    # Investments & Projects
    INVESTMENT_MEMBER_CONTRIBUTION = "INVESTMENT_MEMBER_CONTRIBUTION"
    INVESTMENT_PROJECT_START_THRESHOLD = "INVESTMENT_PROJECT_START_THRESHOLD"
    INVESTMENT_MAX_MEMBER_HOLDING_PCT = "INVESTMENT_MAX_MEMBER_HOLDING_PCT"

    # Fines & Penalties
    FINE_LATENESS = "FINE_LATENESS"
    FINE_ABSENT_WITH_APOLOGY = "FINE_ABSENT_WITH_APOLOGY"
    FINE_ABSENT_WITHOUT_APOLOGY = "FINE_ABSENT_WITHOUT_APOLOGY"
    FINE_DRUNK_AND_DISORDERLY = "FINE_DRUNK_AND_DISORDERLY"
    FINE_MONTHLY_SHARE_DEFAULT = "FINE_MONTHLY_SHARE_DEFAULT"

    # Membership Limits, Notices & Exit Refunds
    MAX_MEMBER_LIMIT = "MAX_MEMBER_LIMIT"
    RESIGNATION_NOTICE_MONTHS = "RESIGNATION_NOTICE_MONTHS"
    CONSECUTIVE_ABSENCE_EXPULSION_COUNT = "CONSECUTIVE_ABSENCE_EXPULSION_COUNT"
    EXIT_SHARE_DEDUCTION_PCT = "EXIT_SHARE_DEDUCTION_PCT"
    DEATH_SHARE_REFUND_PCT = "DEATH_SHARE_REFUND_PCT"

    # Meetings & AGM Schedule
    REGULAR_MEETING_DAY = "REGULAR_MEETING_DAY"
    AGM_DEADLINE_RULE = "AGM_DEADLINE_RULE"
    AGM_NOTICE_DAYS = "AGM_NOTICE_DAYS"

    # Governance, Officers & Banking
    OFFICER_TERM_YEARS = "OFFICER_TERM_YEARS"
    BANK_ACCOUNT_INSTITUTION = "BANK_ACCOUNT_INSTITUTION"
    BANK_MAIN_TOTAL_SIGNATORIES = "BANK_MAIN_TOTAL_SIGNATORIES"
    BANK_MAIN_REQUIRED_SIGNATORIES = "BANK_MAIN_REQUIRED_SIGNATORIES"


@dataclass(frozen=True)
class SettingDefault:
    """Seed blueprint for a single constitutional rule."""

    key: str
    label: str
    category: str
    value_type: str
    raw_value: str
    unit: str
    clause_reference: str
    description: str


# Authoritative constitutional defaults seeded into `ConstitutionSetting`.
# Application code MUST read live values from `core.services`, never hard-code amounts.
CONSTITUTION_DEFAULTS: tuple[SettingDefault, ...] = (
    # --- SHARES ---
    SettingDefault(
        key=ConstitutionKey.FOUNDING_ENTRY_SHARE,
        label="Founding Member Entry Share",
        category="SHARES",
        value_type="DECIMAL_AMOUNT",
        raw_value="100000.00",
        unit="KES",
        clause_reference="Constitution — Shares",
        description="Entry share payable by each founding member (formed 28 April 2019).",
    ),
    SettingDefault(
        key=ConstitutionKey.FOUNDING_ENTRY_SHARE_MONTHS,
        label="Founding Entry Share Payment Window",
        category="SHARES",
        value_type="INTEGER",
        raw_value="3",
        unit="months",
        clause_reference="Constitution — Shares",
        description="Number of months from group formation within which founding members pay their entry share.",
    ),
    SettingDefault(
        key=ConstitutionKey.JOINING_ENTRY_SHARE,
        label="Joining Member Total Entry Share",
        category="SHARES",
        value_type="DECIMAL_AMOUNT",
        raw_value="500000.00",
        unit="KES",
        clause_reference="Constitution — Shares",
        description="Total entry share required from a new joining member (cash deposit + balance).",
    ),
    SettingDefault(
        key=ConstitutionKey.JOINING_CASH_DEPOSIT,
        label="Joining Member Cash Deposit",
        category="SHARES",
        value_type="DECIMAL_AMOUNT",
        raw_value="200000.00",
        unit="KES",
        clause_reference="Constitution — Shares",
        description="Upfront cash deposit payable upon joining the group.",
    ),
    SettingDefault(
        key=ConstitutionKey.JOINING_SHARE_BALANCE,
        label="Joining Member Entry Share Balance",
        category="SHARES",
        value_type="DECIMAL_AMOUNT",
        raw_value="300000.00",
        unit="KES",
        clause_reference="Constitution — Shares",
        description="Remaining entry share balance after the upfront joining deposit.",
    ),
    SettingDefault(
        key=ConstitutionKey.JOINING_BALANCE_MONTHS,
        label="Joining Entry Share Balance Deadline",
        category="SHARES",
        value_type="INTEGER",
        raw_value="5",
        unit="months",
        clause_reference="Constitution — Shares",
        description="Months allowed for a joining member to clear the entry share balance.",
    ),
    SettingDefault(
        key=ConstitutionKey.MONTHLY_SHARE_CONTRIBUTION,
        label="Monthly Share Contribution",
        category="SHARES",
        value_type="DECIMAL_AMOUNT",
        raw_value="15000.00",
        unit="KES",
        clause_reference="Constitution — Shares",
        description="Minimum monthly share contribution per member, due before month end.",
    ),
    SettingDefault(
        key=ConstitutionKey.SHARE_DEFAULT_EXPULSION_MONTHS,
        label="Consecutive Share Default Limit",
        category="SHARES",
        value_type="INTEGER",
        raw_value="3",
        unit="months",
        clause_reference="Constitution — Membership",
        description="Consecutive months of non-payment of minimum monthly shares without valid reason triggering loss of membership.",
    ),
    # --- LOANS ---
    SettingDefault(
        key=ConstitutionKey.LOAN_BACKDATE_MONTHS,
        label="Loan Share Backdate Period",
        category="LOANS",
        value_type="INTEGER",
        raw_value="3",
        unit="months",
        clause_reference="Constitution — Loans",
        description="Number of months backdated when computing total shares for loan eligibility.",
    ),
    SettingDefault(
        key=ConstitutionKey.LOAN_PROCESSING_FEE_PCT,
        label="Loan Processing Fee Rate",
        category="LOANS",
        value_type="DECIMAL_RATE",
        raw_value="0.50",
        unit="%",
        clause_reference="Constitution — Loans",
        description="Processing fee percentage charged on approved Short-Term and Long-Term loan amounts.",
    ),
    SettingDefault(
        key=ConstitutionKey.LOAN_LATE_PENALTY_MONTHLY_PCT,
        label="Late Loan Installment Penalty Rate",
        category="LOANS",
        value_type="DECIMAL_RATE",
        raw_value="5.00",
        unit="% / month",
        clause_reference="Constitution — Loans",
        description="Monthly compounded penalty percentage applied to overdue loan installments.",
    ),
    SettingDefault(
        key=ConstitutionKey.EMERGENCY_LOAN_INTEREST_PCT,
        label="Emergency Loan Interest Rate",
        category="LOANS",
        value_type="DECIMAL_RATE",
        raw_value="2.00",
        unit="%",
        clause_reference="Constitution — Loan Types",
        description="Interest rate charged on Emergency loans.",
    ),
    SettingDefault(
        key=ConstitutionKey.EMERGENCY_LOAN_MAX_MONTHS,
        label="Emergency Loan Repayment Period",
        category="LOANS",
        value_type="INTEGER",
        raw_value="1",
        unit="months",
        clause_reference="Constitution — Loan Types",
        description="Maximum repayment duration for Emergency loans.",
    ),
    SettingDefault(
        key=ConstitutionKey.SHORT_TERM_LOAN_INTEREST_PCT,
        label="Short-Term Loan Interest Rate",
        category="LOANS",
        value_type="DECIMAL_RATE",
        raw_value="6.00",
        unit="%",
        clause_reference="Constitution — Loan Types",
        description="Interest rate charged on the approved Short-Term loan amount.",
    ),
    SettingDefault(
        key=ConstitutionKey.SHORT_TERM_LOAN_MAX_MONTHS,
        label="Short-Term Loan Repayment Period",
        category="LOANS",
        value_type="INTEGER",
        raw_value="3",
        unit="months",
        clause_reference="Constitution — Loan Types",
        description="Maximum repayment duration for Short-Term loans.",
    ),
    SettingDefault(
        key=ConstitutionKey.LONG_TERM_LOAN_ANNUAL_INTEREST_PCT,
        label="Long-Term Loan Annual Interest Rate",
        category="LOANS",
        value_type="DECIMAL_RATE",
        raw_value="15.00",
        unit="% p.a.",
        clause_reference="Constitution — Loan Types",
        description="Annual reducing-balance interest rate for Long-Term loans.",
    ),
    SettingDefault(
        key=ConstitutionKey.LONG_TERM_LOAN_MONTHLY_INTEREST_PCT,
        label="Long-Term Loan Monthly Interest Rate",
        category="LOANS",
        value_type="DECIMAL_RATE",
        raw_value="1.25",
        unit="% / month",
        clause_reference="Constitution — Loan Types",
        description="Monthly reducing-balance interest rate (15% p.a. / 12) for Long-Term loans.",
    ),
    SettingDefault(
        key=ConstitutionKey.LONG_TERM_LOAN_MIN_MONTHS,
        label="Long-Term Loan Minimum Period",
        category="LOANS",
        value_type="INTEGER",
        raw_value="6",
        unit="months",
        clause_reference="Constitution — Loan Types",
        description="Minimum repayment duration for Long-Term loans.",
    ),
    SettingDefault(
        key=ConstitutionKey.LONG_TERM_LOAN_MAX_MONTHS,
        label="Long-Term Loan Maximum Period",
        category="LOANS",
        value_type="INTEGER",
        raw_value="36",
        unit="months",
        clause_reference="Constitution — Loan Types",
        description="Maximum repayment duration for Long-Term loans.",
    ),
    SettingDefault(
        key=ConstitutionKey.LONG_TERM_UNSECURED_CAP_PCT,
        label="Unsecured Long-Term Loan Cap Above Shares",
        category="LOANS",
        value_type="DECIMAL_RATE",
        raw_value="50.00",
        unit="% on top of shares",
        clause_reference="Constitution — Loan Types",
        description="Maximum unsecured long-term loan allowance on top of 3-month backdated shares (approved in borrower's absence).",
    ),
    SettingDefault(
        key=ConstitutionKey.LONG_TERM_SECURED_MIN_PCT,
        label="Secured Long-Term Loan Collateral Threshold",
        category="LOANS",
        value_type="DECIMAL_RATE",
        raw_value="50.00",
        unit="% of shares",
        clause_reference="Constitution — Loan Types",
        description="Threshold above which a Long-Term loan requires collateral (vehicle logbook or land title deed with lawyer's written oath).",
    ),
    SettingDefault(
        key=ConstitutionKey.LONG_TERM_50PCT_INTERPRETATION,
        label="Long-Term 50% Rule Interpretation Mode",
        category="LOANS",
        value_type="TEXT",
        raw_value="SHARES_PLUS_50_PCT",
        unit="",
        clause_reference="Constitution — Loan Types",
        description=(
            "Controls how the 50% unsecured/secured long-term boundary is calculated against 3-month backdated shares: "
            "'SHARES_PLUS_50_PCT' (unsecured up to 100% + 50% = 150% of shares; secured above 150%) or "
            "'PCT_OF_SHARES' (unsecured up to 50% of shares; secured above 50%)."
        ),
    ),
    SettingDefault(
        key=ConstitutionKey.TOP_UP_MIN_REPAID_PCT,
        label="Top-Up Loan Minimum Repaid Threshold",
        category="LOANS",
        value_type="DECIMAL_RATE",
        raw_value="50.00",
        unit="%",
        clause_reference="Constitution — Loan Types",
        description="Minimum percentage of an existing loan that must be repaid before a Top-Up loan is permitted.",
    ),
    SettingDefault(
        key=ConstitutionKey.TOP_UP_MAX_TOTAL_MONTHS,
        label="Top-Up Loan Maximum Combined Period",
        category="LOANS",
        value_type="INTEGER",
        raw_value="36",
        unit="months",
        clause_reference="Constitution — Loan Types",
        description="Maximum total period for a Top-Up loan including months already paid on the offset loan.",
    ),
    SettingDefault(
        key=ConstitutionKey.LOAN_ARREARS_AGM_DEDUCTION_MONTHS,
        label="Loan Arrears AGM Share Deduction Threshold",
        category="LOANS",
        value_type="INTEGER",
        raw_value="6",
        unit="months",
        clause_reference="Constitution — Fines",
        description="Loan arrears exceeding this number of months are deducted from member shares at each AGM.",
    ),
    # --- WELFARE ---
    SettingDefault(
        key=ConstitutionKey.MONTHLY_WELFARE_CONTRIBUTION,
        label="Monthly Welfare Contribution",
        category="WELFARE",
        value_type="DECIMAL_AMOUNT",
        raw_value="1500.00",
        unit="KES",
        clause_reference="Constitution — Welfare",
        description="Monthly welfare contribution payable by each member.",
    ),
    SettingDefault(
        key=ConstitutionKey.WELFARE_SICK_MEMBER_PAYOUT,
        label="Welfare Payout — Sick & Admitted Member",
        category="WELFARE",
        value_type="DECIMAL_AMOUNT",
        raw_value="100000.00",
        unit="KES",
        clause_reference="Constitution — Welfare",
        description="Refundable welfare advance when a member is sick and admitted to hospital.",
    ),
    SettingDefault(
        key=ConstitutionKey.WELFARE_SICK_SPOUSE_PAYOUT,
        label="Welfare Payout — Sick & Admitted Spouse",
        category="WELFARE",
        value_type="DECIMAL_AMOUNT",
        raw_value="50000.00",
        unit="KES",
        clause_reference="Constitution — Welfare",
        description="Refundable welfare advance when a member's spouse is sick and admitted.",
    ),
    SettingDefault(
        key=ConstitutionKey.WELFARE_DEATH_MEMBER_PAYOUT,
        label="Welfare Payout — Death of Member",
        category="WELFARE",
        value_type="DECIMAL_AMOUNT",
        raw_value="150000.00",
        unit="KES",
        clause_reference="Constitution — Welfare",
        description="Refundable welfare advance paid to the family upon the death of a member.",
    ),
    SettingDefault(
        key=ConstitutionKey.WELFARE_DEATH_DEPENDENT_PAYOUT,
        label="Welfare Payout — Death of Spouse, Parent or Child",
        category="WELFARE",
        value_type="DECIMAL_AMOUNT",
        raw_value="100000.00",
        unit="KES",
        clause_reference="Constitution — Welfare",
        description="Refundable welfare advance upon the death of a member's spouse, parent, or child.",
    ),
    # --- INVESTMENTS ---
    SettingDefault(
        key=ConstitutionKey.INVESTMENT_MEMBER_CONTRIBUTION,
        label="Investment Per-Member Contribution",
        category="INVESTMENTS",
        value_type="DECIMAL_AMOUNT",
        raw_value="500000.00",
        unit="KES",
        clause_reference="Constitution — Investment",
        description="Standard investment contribution per member into a separate project account.",
    ),
    SettingDefault(
        key=ConstitutionKey.INVESTMENT_PROJECT_START_THRESHOLD,
        label="Investment Project Start Threshold",
        category="INVESTMENTS",
        value_type="DECIMAL_AMOUNT",
        raw_value="5000000.00",
        unit="KES",
        clause_reference="Constitution — Investment",
        description="Minimum balance required in the separate project account before a project may start.",
    ),
    SettingDefault(
        key=ConstitutionKey.INVESTMENT_MAX_MEMBER_HOLDING_PCT,
        label="Investment Single-Member Holding Cap",
        category="INVESTMENTS",
        value_type="DECIMAL_RATE",
        raw_value="20.00",
        unit="%",
        clause_reference="Constitution — Investment",
        description="Maximum share of total project sum any single member may hold.",
    ),
    # --- FINES ---
    SettingDefault(
        key=ConstitutionKey.FINE_LATENESS,
        label="Fine — Meeting Lateness",
        category="FINES",
        value_type="DECIMAL_AMOUNT",
        raw_value="500.00",
        unit="KES",
        clause_reference="Constitution — Fines",
        description="Fine imposed by the Chief Whip for arriving late to a meeting.",
    ),
    SettingDefault(
        key=ConstitutionKey.FINE_ABSENT_WITH_APOLOGY,
        label="Fine — Absent With Apology",
        category="FINES",
        value_type="DECIMAL_AMOUNT",
        raw_value="1000.00",
        unit="KES",
        clause_reference="Constitution — Fines",
        description="Fine imposed for missing a meeting with prior apology.",
    ),
    SettingDefault(
        key=ConstitutionKey.FINE_ABSENT_WITHOUT_APOLOGY,
        label="Fine — Absent Without Apology",
        category="FINES",
        value_type="DECIMAL_AMOUNT",
        raw_value="2000.00",
        unit="KES",
        clause_reference="Constitution — Fines",
        description="Fine imposed for missing a meeting without apology.",
    ),
    SettingDefault(
        key=ConstitutionKey.FINE_DRUNK_AND_DISORDERLY,
        label="Fine — Drunk and Disorderly",
        category="FINES",
        value_type="DECIMAL_AMOUNT",
        raw_value="5000.00",
        unit="KES",
        clause_reference="Constitution — Fines",
        description="Fine imposed for drunk and disorderly conduct during group meetings/business.",
    ),
    SettingDefault(
        key=ConstitutionKey.FINE_MONTHLY_SHARE_DEFAULT,
        label="Fine — Monthly Share Default Penalty",
        category="FINES",
        value_type="DECIMAL_AMOUNT",
        raw_value="2000.00",
        unit="KES",
        clause_reference="Constitution — Fines",
        description="Penalty charged when a member defaults on the monthly share contribution due before month end.",
    ),
    # --- MEMBERSHIP ---
    SettingDefault(
        key=ConstitutionKey.MAX_MEMBER_LIMIT,
        label="Maximum Membership Limit",
        category="MEMBERSHIP",
        value_type="INTEGER",
        raw_value="10",
        unit="members",
        clause_reference="Constitution — Membership",
        description="Maximum group membership size (expandable only by a 2/3 majority vote).",
    ),
    SettingDefault(
        key=ConstitutionKey.RESIGNATION_NOTICE_MONTHS,
        label="Resignation Written Notice Period",
        category="MEMBERSHIP",
        value_type="INTEGER",
        raw_value="3",
        unit="months",
        clause_reference="Constitution — Membership",
        description="Mandatory advance written notice period submitted to the Secretary upon resignation.",
    ),
    SettingDefault(
        key=ConstitutionKey.CONSECUTIVE_ABSENCE_EXPULSION_COUNT,
        label="Consecutive Regular Meeting Absences Limit",
        category="MEMBERSHIP",
        value_type="INTEGER",
        raw_value="3",
        unit="meetings",
        clause_reference="Constitution — Membership",
        description="Number of consecutive regular meetings missed resulting in loss of membership.",
    ),
    SettingDefault(
        key=ConstitutionKey.EXIT_SHARE_DEDUCTION_PCT,
        label="Resignation / Expulsion Share Deduction",
        category="MEMBERSHIP",
        value_type="DECIMAL_RATE",
        raw_value="10.00",
        unit="%",
        clause_reference="Constitution — Refunds",
        description="Percentage deducted from total shares upon resignation or expulsion.",
    ),
    SettingDefault(
        key=ConstitutionKey.DEATH_SHARE_REFUND_PCT,
        label="Death Share Refund Percentage",
        category="MEMBERSHIP",
        value_type="DECIMAL_RATE",
        raw_value="100.00",
        unit="%",
        clause_reference="Constitution — Refunds",
        description="Percentage of shares (less obligations) refunded to next of kin or trustee upon a member's death.",
    ),
    # --- MEETINGS ---
    SettingDefault(
        key=ConstitutionKey.REGULAR_MEETING_DAY,
        label="Regular Meeting Day",
        category="MEETINGS",
        value_type="TEXT",
        raw_value="First Sunday of every month",
        unit="",
        clause_reference="Constitution — Meetings",
        description="Constitutional schedule for regular monthly group meetings.",
    ),
    SettingDefault(
        key=ConstitutionKey.AGM_DEADLINE_RULE,
        label="AGM Annual Deadline",
        category="MEETINGS",
        value_type="TEXT",
        raw_value="No later than 4th week of November",
        unit="",
        clause_reference="Constitution — Meetings",
        description="Latest permitted date each year for convening the Annual General Meeting.",
    ),
    SettingDefault(
        key=ConstitutionKey.AGM_NOTICE_DAYS,
        label="AGM Minimum Notice Period",
        category="MEETINGS",
        value_type="INTEGER",
        raw_value="30",
        unit="days",
        clause_reference="Constitution — Meetings",
        description="Minimum advance notice in days required prior to an Annual General Meeting.",
    ),
    # --- GOVERNANCE & BANKING ---
    SettingDefault(
        key=ConstitutionKey.OFFICER_TERM_YEARS,
        label="Elected Officer Term Duration",
        category="GOVERNANCE",
        value_type="INTEGER",
        raw_value="2",
        unit="years",
        clause_reference="Constitution — Officers",
        description="Term length for Chairperson, Secretary, Treasurer, and Chief Whip (elected at AGM, re-electable).",
    ),
    SettingDefault(
        key=ConstitutionKey.BANK_ACCOUNT_INSTITUTION,
        label="Official Bank & Branch",
        category="GOVERNANCE",
        value_type="TEXT",
        raw_value="I&M Bank, Kitale",
        unit="",
        clause_reference="Constitution — Banking",
        description="Primary banking institution and branch holding the group's main account.",
    ),
    SettingDefault(
        key=ConstitutionKey.BANK_MAIN_TOTAL_SIGNATORIES,
        label="Main Account Total Signatories",
        category="GOVERNANCE",
        value_type="INTEGER",
        raw_value="4",
        unit="signatories",
        clause_reference="Constitution — Banking",
        description="Total designated signatories on the main bank account (Chairperson, Treasurer, Secretary, and one member).",
    ),
    SettingDefault(
        key=ConstitutionKey.BANK_MAIN_REQUIRED_SIGNATORIES,
        label="Main Account Required Signatories",
        category="GOVERNANCE",
        value_type="INTEGER",
        raw_value="3",
        unit="signatories",
        clause_reference="Constitution — Banking",
        description="Minimum number of designated signatories required to sign main bank transactions.",
    ),
)

CONSTITUTION_DEFAULTS_BY_KEY: dict[str, SettingDefault] = {
    item.key: item for item in CONSTITUTION_DEFAULTS
}

