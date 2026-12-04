"""
Streaming Excel/CSV parser & row/cell validation engine for G-10 Existing Records / Data Migration.

Validates all 14 migration types (covering all 13 templates including Loans + Loan Repayments):
- Required fields & column headers
- Existing member numbers (except Members sheet)
- Valid dates (YYYY-MM-DD / DD/MM/YYYY / Excel date) & NOT in the future
- Strictly positive Decimal money amounts (or >= 0 where explicitly optional)
- Kenyan phone normalization to +2547XXXXXXXX (accepts 07..., 2547..., +2547..., 01..., 2541...)
- Unique National IDs, emails, phones, member numbers, receipt numbers, loan numbers
- Duplicate detection (same member + month + amounts, duplicate receipts, duplicate rows)
- Loan repayment tally validation (penalty + interest + principal == amount; total <= balance)
- Produces a Dry-Run preview summary before anything is saved to the database
"""

from collections import defaultdict
import csv
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from io import BytesIO, StringIO
import re
from typing import Any

from django.utils import timezone
from openpyxl import load_workbook

from accounts.validators import normalize_phone_number
from contributions.models import ContributionReceipt, MemberLedgerEntry, MonthlyShareContribution, PaymentMethod
from data_migration.models import MigrationDataType
from data_migration.templates_xlsx import get_template_spec
from finance.models import Fine, FinePayment, FineType
from governance.leadership_models import OfficeTitle, TermStatus
from investments.models import InvestmentCategory, InvestmentProjectStatus
from loans.models import InterestMethod, LoanApplication, LoanRepayment, LoanStatus, LoanType
from meetings.models import MeetingAttendanceStatus, MeetingType
from members.models import Member, MemberStatus, MembershipType, RelationshipChoices
from welfare.models import WelfareClaim, WelfareEventType

ZERO = Decimal("0.00")
TWO_PLACES = Decimal("0.01")


def _q(val: Decimal) -> Decimal:
    return Decimal(val).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


@dataclass
class ValidationResult:
    data_type: str
    total_rows: int = 0
    cleaned_rows: list[dict[str, Any]] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)
    preview_summary: dict[str, Any] = field(default_factory=dict)

    @property
    def is_valid(self) -> bool:
        return len(self.errors) == 0 and len(self.cleaned_rows) > 0

    @property
    def rows_valid(self) -> int:
        return len(self.cleaned_rows)

    @property
    def rows_rejected(self) -> int:
        return len({e["row"] for e in self.errors if isinstance(e.get("row"), int)})


def _clean_str(raw: Any) -> str:
    if raw is None:
        return ""
    if isinstance(raw, float) and raw.is_integer():
        return str(int(raw))
    return str(raw).strip()


def parse_date_value(raw: Any) -> date | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    text = _clean_str(raw)
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d", "%d %b %Y", "%d %B %Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def parse_decimal_value(raw: Any, *, default: Decimal | None = None) -> Decimal | None:
    if raw is None or _clean_str(raw) == "":
        return default
    text = _clean_str(raw).replace(",", "").replace("Ksh", "").replace("KES", "").replace("ksh", "").strip()
    try:
        return _q(Decimal(text))
    except (InvalidOperation, ValueError):
        return None


def parse_bool_value(raw: Any, default: bool = False) -> bool:
    text = _clean_str(raw).upper()
    if not text:
        return default
    return text in {"YES", "Y", "TRUE", "1"}


def normalize_kenyan_phone_strict(raw: str) -> tuple[str | None, str]:
    """
    Validate and normalize Kenyan mobile phone to `+2547XXXXXXXX` / `+2541XXXXXXXX`
    (matching G-10 `Member.phone` storage & `2547XXXXXXXX` display/validation).
    """
    cleaned = re.sub(r"[\s\-()]+", "", _clean_str(raw))
    if not cleaned:
        return None, "Phone number is required."
    try:
        normalized = normalize_phone_number(cleaned)
    except Exception:
        return None, f"Invalid Kenyan phone format '{raw}' (use 07XXXXXXXX or 2547XXXXXXXX)."
    digits = normalized.lstrip("+")
    if not re.match(r"^254[17]\d{8}$", digits):
        return None, f"Phone '{raw}' must be a valid Kenyan mobile number (2547XXXXXXXX or 2541XXXXXXXX)."
    return f"+{digits}", ""


def parse_tabular_file(file_bytes: bytes, filename: str) -> tuple[list[str], list[tuple[int, dict[str, Any]]]]:
    """
    Memory-efficient parser for `.xlsx` (via `openpyxl read_only=True`) and `.csv`.
    Returns `(normalized_headers, [(excel_row_num, row_dict), ...])`, skipping completely blank rows.
    """
    lower = (filename or "").lower()
    rows_out: list[tuple[int, dict[str, Any]]] = []

    if lower.endswith(".csv"):
        text = file_bytes.decode("utf-8-sig", errors="replace")
        reader = csv.reader(StringIO(text))
        raw_rows = list(reader)
        if not raw_rows:
            return [], []
        headers = [_clean_str(h).lower().replace(" ", "_") for h in raw_rows[0]]
        for r_idx, raw_vals in enumerate(raw_rows[1:], start=2):
            if not any(_clean_str(v) for v in raw_vals):
                continue
            row_dict = {headers[i]: (raw_vals[i] if i < len(raw_vals) else "") for i in range(len(headers)) if headers[i]}
            rows_out.append((r_idx, row_dict))
        return headers, rows_out

    # Default: Excel (.xlsx) in streaming read_only mode for cPanel memory safety
    wb = load_workbook(BytesIO(file_bytes), read_only=True, data_only=True)
    try:
        ws = wb.active
        iterator = ws.iter_rows(values_only=True)
        try:
            header_row = next(iterator)
        except StopIteration:
            return [], []
        headers = [_clean_str(h).lower().replace(" ", "_") for h in header_row]
        for r_idx, raw_vals in enumerate(iterator, start=2):
            if not raw_vals or not any(_clean_str(v) for v in raw_vals):
                continue
            row_dict = {
                headers[i]: (raw_vals[i] if i < len(raw_vals) else "")
                for i in range(len(headers))
                if headers[i]
            }
            rows_out.append((r_idx, row_dict))
    finally:
        wb.close()
    return headers, rows_out


def validate_migration_rows(
    *,
    data_type: str,
    headers: list[str],
    raw_rows: list[tuple[int, dict[str, Any]]],
    as_of_today: date | None = None,
) -> ValidationResult:
    """Validate every row and cell for `data_type`, returning cleaned rows + row/cell error list + dry-run preview."""
    spec = get_template_spec(data_type)
    today = as_of_today or timezone.localdate()
    result = ValidationResult(data_type=data_type, total_rows=len(raw_rows))

    def _err(row_num: int, col: str, val: Any, reason: str) -> None:
        result.errors.append(
            {
                "row": row_num,
                "column": col,
                "value": _clean_str(val)[:120],
                "reason": reason,
            }
        )

    # Check required headers exist
    header_set = set(headers)
    missing_cols = [c.name for c in spec.columns if c.required and c.name not in header_set]
    if missing_cols:
        _err(1, ", ".join(missing_cols), "", f"Missing required template column(s): {', '.join(missing_cols)}")
        return result

    if not raw_rows:
        _err(2, "file", "", "The uploaded file contains no data rows.")
        return result

    # Preload authoritative DB lookup sets (O(1) memory checks -> zero N+1 validation queries!)
    existing_members_by_no = {
        m.member_number.upper(): m
        for m in Member.objects.only("id", "member_number", "full_name", "id_number", "phone", "email", "membership_type")
    }
    existing_id_numbers = {m.id_number for m in existing_members_by_no.values() if m.id_number}
    existing_emails = {m.email.lower() for m in existing_members_by_no.values() if m.email}
    existing_phones = {m.phone for m in existing_members_by_no.values() if m.phone}
    existing_receipts = set(ContributionReceipt.objects.values_list("receipt_number", flat=True))
    existing_loan_repay_receipts = set(LoanRepayment.objects.values_list("receipt_number", flat=True))
    existing_fine_receipts = set(FinePayment.objects.values_list("receipt_number", flat=True))
    existing_loans = {
        ln.loan_number.upper(): ln
        for ln in LoanApplication.objects.select_related("member").prefetch_related("installments")
    }
    existing_claims = set(WelfareClaim.objects.values_list("claim_number", flat=True))

    # Preload existing (member_id, year, month, amount) signatures for duplicate contribution detection
    existing_monthly_dups: set[tuple[int, int, int, Decimal, Decimal]] = set()
    if data_type == MigrationDataType.MONTHLY_CONTRIBUTIONS:
        for row in MonthlyShareContribution.objects.filter(amount_paid__gt=0).values_list(
            "member_id", "year", "month", "amount_paid"
        ):
            existing_monthly_dups.add((row[0], row[1], row[2], _q(row[3]), ZERO))

    # File-level duplicate trackers
    seen_member_nos: set[str] = set()
    seen_ids: set[str] = set()
    seen_emails: set[str] = set()
    seen_phones: set[str] = set()
    seen_receipts: set[str] = set()
    seen_loan_nos: set[str] = set()
    seen_contrib_keys: set[tuple[str, str, Decimal, Decimal]] = set()
    seen_opening_keys: set[tuple[str, date]] = set()
    seen_acct_open_keys: set[tuple[str, date]] = set()
    seen_meeting_att_keys: set[tuple[date, str, str]] = set()
    seen_dividend_keys: set[tuple[int, str]] = set()
    loan_repay_totals: dict[str, Decimal] = defaultdict(lambda: ZERO)
    nok_alloc_totals: dict[str, Decimal] = defaultdict(lambda: ZERO)

    def _require_member(row_num: int, raw_no: Any) -> Member | None:
        m_no = _clean_str(raw_no).upper()
        if not m_no:
            _err(row_num, "member_number", raw_no, "member_number is required.")
            return None
        m = existing_members_by_no.get(m_no)
        if m is None:
            _err(row_num, "member_number", m_no, f"Member '{m_no}' does not exist. Import Members first.")
            return None
        return m

    def _require_date(row_num: int, col: str, raw_val: Any, *, required: bool = True) -> date | None:
        if not _clean_str(raw_val) and not isinstance(raw_val, (date, datetime)):
            if required:
                _err(row_num, col, raw_val, f"{col} is required (YYYY-MM-DD).")
            return None
        parsed = parse_date_value(raw_val)
        if parsed is None:
            _err(row_num, col, raw_val, f"Invalid date '{raw_val}'. Use YYYY-MM-DD (e.g. 2025-12-31).")
            return None
        if parsed > today:
            _err(row_num, col, raw_val, f"Date '{parsed}' cannot be in the future (today is {today}).")
            return None
        return parsed

    def _require_money(
        row_num: int,
        col: str,
        raw_val: Any,
        *,
        required: bool = True,
        allow_zero: bool = False,
    ) -> Decimal | None:
        if _clean_str(raw_val) == "" and raw_val is None or _clean_str(raw_val) == "":
            if required and not allow_zero:
                _err(row_num, col, raw_val, f"{col} is required and must be a positive Decimal.")
                return None
            return ZERO if allow_zero else None
        dec = parse_decimal_value(raw_val)
        if dec is None:
            _err(row_num, col, raw_val, f"Invalid money amount '{raw_val}'. Enter a valid numeric Decimal.")
            return None
        if dec < ZERO:
            _err(row_num, col, raw_val, f"{col} cannot be negative ({dec}).")
            return None
        if not allow_zero and dec <= ZERO:
            _err(row_num, col, raw_val, f"{col} must be greater than 0.00.")
            return None
        return dec

    # Row-by-row validation per data type
    for row_num, row in raw_rows:
        err_before = len(result.errors)

        if data_type == MigrationDataType.MEMBERS:
            m_no = _clean_str(row.get("member_number")).upper()
            full_name = _clean_str(row.get("full_name"))
            id_no = _clean_str(row.get("id_number"))
            email = _clean_str(row.get("email")).lower()
            mtype = _clean_str(row.get("membership_type")).upper()
            status = _clean_str(row.get("status") or "ACTIVE").upper()
            joined = _require_date(row_num, "date_joined", row.get("date_joined"))
            phone, phone_err = normalize_kenyan_phone_strict(row.get("phone", ""))

            if not m_no:
                _err(row_num, "member_number", m_no, "member_number is required.")
            elif m_no in existing_members_by_no or m_no in seen_member_nos:
                _err(row_num, "member_number", m_no, f"Duplicate member_number '{m_no}'.")
            if not full_name:
                _err(row_num, "full_name", full_name, "full_name is required.")
            if not id_no or len(id_no) < 5:
                _err(row_num, "id_number", id_no, "Valid National ID / Passport number (min 5 chars) is required.")
            elif id_no in existing_id_numbers or id_no in seen_ids:
                _err(row_num, "id_number", id_no, f"Duplicate National ID number '{id_no}' (ID numbers must be unique).")
            if phone_err:
                _err(row_num, "phone", row.get("phone"), phone_err)
            elif phone in existing_phones or phone in seen_phones:
                _err(row_num, "phone", phone, f"Duplicate phone number '{phone}'.")
            if not email or "@" not in email:
                _err(row_num, "email", email, "Valid email address is required.")
            elif email in existing_emails or email in seen_emails:
                _err(row_num, "email", email, f"Duplicate email address '{email}'.")
            if mtype not in MembershipType.values:
                _err(row_num, "membership_type", mtype, f"Must be one of: {', '.join(MembershipType.values)}.")
            if status not in MemberStatus.values:
                _err(row_num, "status", status, f"Must be one of: {', '.join(MemberStatus.values)}.")

            if len(result.errors) == err_before:
                seen_member_nos.add(m_no)
                seen_ids.add(id_no)
                seen_emails.add(email)
                seen_phones.add(phone)
                result.cleaned_rows.append(
                    {
                        "row": row_num,
                        "member_number": m_no,
                        "full_name": full_name,
                        "id_number": id_no,
                        "phone": phone,
                        "email": email,
                        "membership_type": mtype,
                        "date_joined": joined,
                        "status": status,
                    }
                )

        elif data_type == MigrationDataType.NEXT_OF_KIN:
            member = _require_member(row_num, row.get("member_number"))
            full_name = _clean_str(row.get("full_name"))
            rel = _clean_str(row.get("relationship")).upper()
            phone, phone_err = normalize_kenyan_phone_strict(row.get("phone", ""))
            id_no = _clean_str(row.get("id_number"))
            alloc = parse_decimal_value(row.get("allocation_percentage"), default=Decimal("100.00"))
            is_primary = parse_bool_value(row.get("is_primary"), default=True)
            is_trustee = parse_bool_value(row.get("is_trustee"), default=False)
            email = _clean_str(row.get("email")).lower()
            address = _clean_str(row.get("address"))

            if not full_name:
                _err(row_num, "full_name", full_name, "Next of Kin full_name is required.")
            if rel not in RelationshipChoices.values:
                _err(row_num, "relationship", rel, f"Must be one of: {', '.join(RelationshipChoices.values)}.")
            if phone_err:
                _err(row_num, "phone", row.get("phone"), phone_err)
            if alloc is None or alloc <= ZERO or alloc > Decimal("100.00"):
                _err(row_num, "allocation_percentage", row.get("allocation_percentage"), "Must be between 0.01 and 100.00.")
            elif member is not None:
                if nok_alloc_totals[member.member_number] + alloc > Decimal("100.00"):
                    _err(row_num, "allocation_percentage", alloc, f"Cumulative Next of Kin allocation for {member.member_number} exceeds 100%.")

            if len(result.errors) == err_before and member is not None:
                nok_alloc_totals[member.member_number] += alloc
                result.cleaned_rows.append(
                    {
                        "row": row_num,
                        "member": member,
                        "full_name": full_name,
                        "relationship": rel,
                        "phone": phone,
                        "id_number": id_no,
                        "allocation_percentage": alloc,
                        "is_primary": is_primary,
                        "is_trustee": is_trustee,
                        "email": email,
                        "address": address,
                    }
                )

        elif data_type == MigrationDataType.ENTRY_SHARES:
            member = _require_member(row_num, row.get("member_number"))
            total_req = _require_money(row_num, "total_entry_share", row.get("total_entry_share"))
            amt_paid = _require_money(row_num, "amount_paid", row.get("amount_paid"))
            pay_date = _require_date(row_num, "payment_date", row.get("payment_date"))
            method = _clean_str(row.get("payment_method") or "BANK_DEPOSIT").upper()
            receipt_no = _clean_str(row.get("receipt_number")).upper()
            ref = _clean_str(row.get("reference"))
            notes = _clean_str(row.get("notes"))

            if method not in PaymentMethod.values:
                _err(row_num, "payment_method", method, f"Must be one of: {', '.join(PaymentMethod.values)}.")
            if total_req is not None and amt_paid is not None and amt_paid > total_req:
                _err(row_num, "amount_paid", amt_paid, f"amount_paid ({amt_paid}) exceeds total_entry_share ({total_req}).")
            if receipt_no and (receipt_no in existing_receipts or receipt_no in seen_receipts):
                _err(row_num, "receipt_number", receipt_no, f"Duplicate receipt_number '{receipt_no}'.")

            if len(result.errors) == err_before and member is not None:
                if receipt_no:
                    seen_receipts.add(receipt_no)
                result.cleaned_rows.append(
                    {
                        "row": row_num,
                        "member": member,
                        "total_entry_share": total_req,
                        "amount_paid": amt_paid,
                        "payment_date": pay_date,
                        "payment_method": method,
                        "receipt_number": receipt_no,
                        "reference": ref,
                        "notes": notes,
                    }
                )

        elif data_type == MigrationDataType.MONTHLY_CONTRIBUTIONS:
            member = _require_member(row_num, row.get("member_number"))
            month_raw = _clean_str(row.get("month"))
            p_year, p_month = None, None
            match = re.match(r"^(\d{4})[-/](\d{1,2})$", month_raw)
            if not match:
                _err(row_num, "month", month_raw, "month must be in YYYY-MM format (e.g. 2026-01).")
            else:
                p_year, p_month = int(match.group(1)), int(match.group(2))
                if p_year < 2019 or p_year > today.year or p_month < 1 or p_month > 12:
                    _err(row_num, "month", month_raw, f"Invalid contribution period '{month_raw}'.")
            share_paid = _require_money(row_num, "share_paid", row.get("share_paid"), required=False, allow_zero=True)
            welfare_paid = _require_money(row_num, "welfare_paid", row.get("welfare_paid"), required=False, allow_zero=True)
            pay_date = _require_date(row_num, "payment_date", row.get("payment_date"))
            method = _clean_str(row.get("payment_method") or "BANK_DEPOSIT").upper()
            receipt_no = _clean_str(row.get("receipt_number")).upper()
            ref = _clean_str(row.get("reference"))
            notes = _clean_str(row.get("notes"))

            if share_paid is not None and welfare_paid is not None and (share_paid + welfare_paid) <= ZERO:
                _err(row_num, "share_paid", share_paid, "At least one of share_paid or welfare_paid must be > 0.00.")
            if method not in PaymentMethod.values:
                _err(row_num, "payment_method", method, f"Must be one of: {', '.join(PaymentMethod.values)}.")
            if receipt_no and (receipt_no in existing_receipts or receipt_no in seen_receipts):
                _err(row_num, "receipt_number", receipt_no, f"Duplicate receipt_number '{receipt_no}'.")
            if member is not None and p_year and p_month and share_paid is not None and welfare_paid is not None:
                dup_key = (member.member_number, f"{p_year}-{p_month:02d}", share_paid, welfare_paid)
                if dup_key in seen_contrib_keys:
                    _err(row_num, "month", month_raw, f"Duplicate row in file: {member.member_number} for {p_year}-{p_month:02d} with same amount.")
                if share_paid > ZERO and (member.pk, p_year, p_month, share_paid, ZERO) in existing_monthly_dups:
                    _err(row_num, "month", month_raw, f"Duplicate payment already recorded in system for {member.member_number} ({p_year}-{p_month:02d}, Ksh {share_paid:,.2f}).")

            if len(result.errors) == err_before and member is not None:
                if receipt_no:
                    seen_receipts.add(receipt_no)
                seen_contrib_keys.add((member.member_number, f"{p_year}-{p_month:02d}", share_paid, welfare_paid))
                result.cleaned_rows.append(
                    {
                        "row": row_num,
                        "member": member,
                        "year": p_year,
                        "month": p_month,
                        "share_paid": share_paid,
                        "welfare_paid": welfare_paid,
                        "payment_date": pay_date,
                        "payment_method": method,
                        "receipt_number": receipt_no,
                        "reference": ref,
                        "notes": notes,
                    }
                )

        elif data_type == MigrationDataType.OPENING_BALANCES:
            member = _require_member(row_num, row.get("member_number"))
            as_of = _require_date(row_num, "as_of_date", row.get("as_of_date"))
            shares_bal = _require_money(row_num, "shares_balance", row.get("shares_balance"), required=False, allow_zero=True)
            welfare_bal = _require_money(row_num, "welfare_balance", row.get("welfare_balance"), required=False, allow_zero=True)
            fines_owed = _require_money(row_num, "fines_owed", row.get("fines_owed"), required=False, allow_zero=True)
            notes = _clean_str(row.get("notes"))

            if shares_bal is not None and welfare_bal is not None and fines_owed is not None:
                if (shares_bal + welfare_bal + fines_owed) <= ZERO:
                    _err(row_num, "shares_balance", shares_bal, "At least one opening balance (shares, welfare, or fines owed) must be > 0.")
            if member is not None and as_of is not None:
                key = (member.member_number, as_of)
                if key in seen_opening_keys:
                    _err(row_num, "member_number", member.member_number, f"Duplicate opening balance row for {member.member_number} on {as_of}.")

            if len(result.errors) == err_before and member is not None:
                seen_opening_keys.add((member.member_number, as_of))
                result.cleaned_rows.append(
                    {
                        "row": row_num,
                        "member": member,
                        "as_of_date": as_of,
                        "shares_balance": shares_bal,
                        "welfare_balance": welfare_bal,
                        "fines_owed": fines_owed,
                        "notes": notes,
                    }
                )

        elif data_type == MigrationDataType.LOANS:
            loan_no = _clean_str(row.get("loan_number")).upper()
            member = _require_member(row_num, row.get("member_number"))
            ltype = _clean_str(row.get("loan_type")).upper()
            amount = _require_money(row_num, "amount", row.get("amount"))
            rate_pct = _require_money(row_num, "rate_pct", row.get("rate_pct"), required=True, allow_zero=True)
            term_raw = _clean_str(row.get("term_months"))
            term_months = int(term_raw) if term_raw.isdigit() and int(term_raw) >= 1 else None
            start_date = _require_date(row_num, "start_date", row.get("start_date"))
            proc_fee = _require_money(row_num, "processing_fee", row.get("processing_fee"), required=False, allow_zero=True)
            status = _clean_str(row.get("status") or "ACTIVE").upper()
            collateral_note = _clean_str(row.get("collateral_note"))
            method = _clean_str(row.get("interest_method")).upper()
            legacy_terms = parse_bool_value(row.get("legacy_terms"), default=True)
            legacy_inst_amt = parse_decimal_value(row.get("legacy_installment_amount"), default=None)
            opening_only = parse_bool_value(row.get("opening_balance_only"), default=False)
            open_prin = _require_money(row_num, "opening_principal", row.get("opening_principal"), required=opening_only, allow_zero=not opening_only)
            open_int = _require_money(row_num, "opening_interest", row.get("opening_interest"), required=False, allow_zero=True)
            open_pen = _require_money(row_num, "opening_penalty", row.get("opening_penalty"), required=False, allow_zero=True)
            next_due = parse_date_value(row.get("next_due_date")) if opening_only else None
            rem_inst_raw = _clean_str(row.get("remaining_installments"))
            rem_inst = int(rem_inst_raw) if rem_inst_raw.isdigit() and int(rem_inst_raw) >= 1 else None

            if not loan_no:
                _err(row_num, "loan_number", loan_no, "loan_number is required.")
            elif loan_no in existing_loans or loan_no in seen_loan_nos:
                _err(row_num, "loan_number", loan_no, f"Duplicate loan_number '{loan_no}'.")
            if ltype not in LoanType.values:
                _err(row_num, "loan_type", ltype, f"Must be one of: {', '.join(LoanType.values)}.")
            if term_months is None:
                _err(row_num, "term_months", term_raw, "term_months must be a positive whole number.")
            if status not in {LoanStatus.ACTIVE, LoanStatus.CLEARED, LoanStatus.DEFAULTED}:
                _err(row_num, "status", status, "status must be ACTIVE, CLEARED, or DEFAULTED.")
            if not method:
                method = (
                    InterestMethod.REDUCING_BALANCE_EQUAL_PRINCIPAL
                    if ltype in {LoanType.LONG_TERM_UNSECURED, LoanType.LONG_TERM_SECURED}
                    else InterestMethod.FLAT
                )
            elif method not in InterestMethod.values:
                _err(row_num, "interest_method", method, f"Must be one of: {', '.join(InterestMethod.values)}.")
            if legacy_inst_amt is not None and legacy_inst_amt <= ZERO:
                _err(row_num, "legacy_installment_amount", row.get("legacy_installment_amount"), "Must be > 0 if supplied.")
            if opening_only:
                if next_due is None:
                    _err(row_num, "next_due_date", row.get("next_due_date"), "next_due_date is required when opening_balance_only=YES.")
                if rem_inst is None:
                    _err(row_num, "remaining_installments", rem_inst_raw, "remaining_installments (>= 1) is required when opening_balance_only=YES.")

            if len(result.errors) == err_before and member is not None:
                seen_loan_nos.add(loan_no)
                result.cleaned_rows.append(
                    {
                        "row": row_num,
                        "loan_number": loan_no,
                        "member": member,
                        "loan_type": ltype,
                        "amount": amount,
                        "rate_pct": rate_pct,
                        "term_months": term_months,
                        "start_date": start_date,
                        "processing_fee": proc_fee,
                        "status": status,
                        "collateral_note": collateral_note,
                        "interest_method": method,
                        "legacy_terms": legacy_terms,
                        "legacy_installment_amount": legacy_inst_amt,
                        "opening_balance_only": opening_only,
                        "opening_principal": open_prin or ZERO,
                        "opening_interest": open_int or ZERO,
                        "opening_penalty": open_pen or ZERO,
                        "next_due_date": next_due,
                        "remaining_installments": rem_inst or term_months,
                    }
                )

        elif data_type == MigrationDataType.LOAN_REPAYMENTS:
            loan_no = _clean_str(row.get("loan_number")).upper()
            loan_obj = existing_loans.get(loan_no)
            pay_date = _require_date(row_num, "payment_date", row.get("payment_date"))
            amount = _require_money(row_num, "amount", row.get("amount"))
            pen = _require_money(row_num, "penalty", row.get("penalty"), required=False, allow_zero=True)
            intr = _require_money(row_num, "interest", row.get("interest"), required=False, allow_zero=True)
            prin = _require_money(row_num, "principal", row.get("principal"), required=False, allow_zero=True)
            method = _clean_str(row.get("payment_method") or "BANK_DEPOSIT").upper()
            receipt_no = _clean_str(row.get("receipt_number")).upper()
            ref = _clean_str(row.get("reference"))
            notes = _clean_str(row.get("notes"))

            if not loan_no or loan_obj is None:
                _err(row_num, "loan_number", loan_no, f"Loan '{loan_no}' not found. Import Template 6a (Loans) first.")
            if method not in PaymentMethod.values:
                _err(row_num, "payment_method", method, f"Must be one of: {', '.join(PaymentMethod.values)}.")
            if receipt_no and (receipt_no in existing_loan_repay_receipts or receipt_no in seen_receipts):
                _err(row_num, "receipt_number", receipt_no, f"Duplicate repayment receipt_number '{receipt_no}'.")
            if amount is not None and pen is not None and intr is not None and prin is not None:
                split_sum = _q(pen + intr + prin)
                if split_sum > ZERO and split_sum != amount:
                    _err(
                        row_num,
                        "amount",
                        amount,
                        f"Repayment split mismatch: penalty ({pen}) + interest ({intr}) + principal ({prin}) = {split_sum}, expected {amount}.",
                    )
                if loan_obj is not None:
                    # Check cumulative repayments against loan's total outstanding balance (including any entered penalties)
                    new_total = _q(loan_repay_totals[loan_no] + amount)
                    max_allowed = _q(loan_obj.total_outstanding + pen)
                    if new_total > max_allowed:
                        _err(
                            row_num,
                            "amount",
                            amount,
                            f"Cumulative repayments ({new_total:,.2f}) exceed loan {loan_no} outstanding balance ({max_allowed:,.2f}).",
                        )

            if len(result.errors) == err_before and loan_obj is not None:
                if receipt_no:
                    seen_receipts.add(receipt_no)
                loan_repay_totals[loan_no] = _q(loan_repay_totals[loan_no] + amount)
                result.cleaned_rows.append(
                    {
                        "row": row_num,
                        "loan": loan_obj,
                        "payment_date": pay_date,
                        "amount": amount,
                        "penalty": pen or ZERO,
                        "interest": intr or ZERO,
                        "principal": prin or ZERO,
                        "payment_method": method,
                        "receipt_number": receipt_no,
                        "reference": ref,
                        "notes": notes,
                    }
                )

        elif data_type == MigrationDataType.FINES:
            member = _require_member(row_num, row.get("member_number"))
            ftype = _clean_str(row.get("fine_type")).upper()
            amount = _require_money(row_num, "amount", row.get("amount"))
            inc_date = _require_date(row_num, "incident_date", row.get("incident_date"))
            status = _clean_str(row.get("status") or "UNPAID").upper()
            paid_date = _require_date(row_num, "paid_date", row.get("paid_date"), required=(status == "PAID"))
            method = _clean_str(row.get("payment_method") or "CASH").upper()
            receipt_no = _clean_str(row.get("receipt_number")).upper()
            meeting_ref = _clean_str(row.get("meeting_reference"))
            desc = _clean_str(row.get("description"))

            if ftype not in FineType.values:
                _err(row_num, "fine_type", ftype, f"Must be one of: {', '.join(FineType.values)}.")
            if status not in {"PAID", "UNPAID"}:
                _err(row_num, "status", status, "status must be PAID or UNPAID.")
            if method not in PaymentMethod.values:
                _err(row_num, "payment_method", method, f"Must be one of: {', '.join(PaymentMethod.values)}.")
            if receipt_no and (receipt_no in existing_fine_receipts or receipt_no in seen_receipts):
                _err(row_num, "receipt_number", receipt_no, f"Duplicate fine receipt_number '{receipt_no}'.")

            if len(result.errors) == err_before and member is not None:
                if receipt_no:
                    seen_receipts.add(receipt_no)
                result.cleaned_rows.append(
                    {
                        "row": row_num,
                        "member": member,
                        "fine_type": ftype,
                        "amount": amount,
                        "incident_date": inc_date,
                        "status": status,
                        "paid_date": paid_date,
                        "payment_method": method,
                        "receipt_number": receipt_no,
                        "meeting_reference": meeting_ref,
                        "description": desc,
                    }
                )

        elif data_type == MigrationDataType.WELFARE:
            claim_no = _clean_str(row.get("claim_number")).upper()
            member = _require_member(row_num, row.get("member_number"))
            ev_type = _clean_str(row.get("event_type")).upper()
            beneficiary = _clean_str(row.get("beneficiary_name"))
            ev_date = _require_date(row_num, "event_date", row.get("event_date"))
            entitled = _require_money(row_num, "entitled_amount", row.get("entitled_amount"))
            disb_date = _require_date(row_num, "disbursed_date", row.get("disbursed_date"), required=False) or ev_date
            refund_amt = _require_money(row_num, "refund_amount", row.get("refund_amount"), required=False, allow_zero=True)
            refund_date = _require_date(row_num, "refund_date", row.get("refund_date"), required=bool(refund_amt and refund_amt > ZERO))
            method = _clean_str(row.get("payment_method") or "BANK_DEPOSIT").upper()
            ref = _clean_str(row.get("reference"))
            desc = _clean_str(row.get("description") or f"Imported historical welfare claim {claim_no}")

            if not claim_no:
                _err(row_num, "claim_number", claim_no, "claim_number is required.")
            elif claim_no in existing_claims or claim_no in seen_receipts:
                _err(row_num, "claim_number", claim_no, f"Duplicate claim_number '{claim_no}'.")
            if ev_type not in WelfareEventType.values:
                _err(row_num, "event_type", ev_type, f"Must be one of: {', '.join(WelfareEventType.values)}.")
            if not beneficiary:
                _err(row_num, "beneficiary_name", beneficiary, "beneficiary_name is required.")
            if entitled is not None and refund_amt is not None and refund_amt > entitled:
                _err(row_num, "refund_amount", refund_amt, f"refund_amount ({refund_amt}) cannot exceed entitled_amount ({entitled}).")
            if method not in PaymentMethod.values:
                _err(row_num, "payment_method", method, f"Must be one of: {', '.join(PaymentMethod.values)}.")

            if len(result.errors) == err_before and member is not None:
                seen_receipts.add(claim_no)
                result.cleaned_rows.append(
                    {
                        "row": row_num,
                        "claim_number": claim_no,
                        "member": member,
                        "event_type": ev_type,
                        "beneficiary_name": beneficiary,
                        "event_date": ev_date,
                        "entitled_amount": entitled,
                        "disbursed_date": disb_date,
                        "refund_amount": refund_amt or ZERO,
                        "refund_date": refund_date,
                        "payment_method": method,
                        "reference": ref,
                        "description": desc,
                    }
                )

        elif data_type == MigrationDataType.INVESTMENTS:
            p_code = _clean_str(row.get("project_code")).upper()
            p_name = _clean_str(row.get("project_name"))
            cat = _clean_str(row.get("category") or "REAL_ESTATE").upper()
            loc = _clean_str(row.get("location") or "Kitale")
            target_cap = _require_money(row_num, "target_capital", row.get("target_capital"))
            p_status = _clean_str(row.get("project_status") or "COMMENCED").upper()
            member = _require_member(row_num, row.get("member_number"))
            contrib_amt = _require_money(row_num, "contribution_amount", row.get("contribution_amount"))
            contrib_date = _require_date(row_num, "contribution_date", row.get("contribution_date"))
            method = _clean_str(row.get("payment_method") or "BANK_DEPOSIT").upper()
            ref = _clean_str(row.get("reference"))
            notes = _clean_str(row.get("notes"))

            if not p_code:
                _err(row_num, "project_code", p_code, "project_code is required.")
            if not p_name:
                _err(row_num, "project_name", p_name, "project_name is required.")
            if cat not in InvestmentCategory.values:
                _err(row_num, "category", cat, f"Must be one of: {', '.join(InvestmentCategory.values)}.")
            if p_status not in InvestmentProjectStatus.values:
                _err(row_num, "project_status", p_status, f"Must be one of: {', '.join(InvestmentProjectStatus.values)}.")
            if method not in PaymentMethod.values:
                _err(row_num, "payment_method", method, f"Must be one of: {', '.join(PaymentMethod.values)}.")

            if len(result.errors) == err_before and member is not None:
                result.cleaned_rows.append(
                    {
                        "row": row_num,
                        "project_code": p_code,
                        "project_name": p_name,
                        "category": cat,
                        "location": loc,
                        "target_capital": target_cap,
                        "project_status": p_status,
                        "member": member,
                        "contribution_amount": contrib_amt,
                        "contribution_date": contrib_date,
                        "payment_method": method,
                        "reference": ref,
                        "notes": notes,
                    }
                )

        elif data_type == MigrationDataType.MEETINGS:
            m_date = _require_date(row_num, "meeting_date", row.get("meeting_date"))
            m_type = _clean_str(row.get("meeting_type") or "REGULAR").upper()
            title = _clean_str(row.get("title"))
            venue = _clean_str(row.get("venue") or "Kitale")
            minutes = _clean_str(row.get("minutes_summary"))
            member = _require_member(row_num, row.get("member_number"))
            att_status = _clean_str(row.get("attendance_status") or "PRESENT_ON_TIME").upper()
            apology = _clean_str(row.get("apology_reason"))

            if m_type not in MeetingType.values:
                _err(row_num, "meeting_type", m_type, f"Must be one of: {', '.join(MeetingType.values)}.")
            if not title:
                _err(row_num, "title", title, "Meeting title is required.")
            if att_status not in MeetingAttendanceStatus.values:
                _err(row_num, "attendance_status", att_status, f"Must be one of: {', '.join(MeetingAttendanceStatus.values)}.")
            if member is not None and m_date is not None:
                mkey = (m_date, m_type, member.member_number)
                if mkey in seen_meeting_att_keys:
                    _err(row_num, "member_number", member.member_number, f"Duplicate attendance entry for {member.member_number} on {m_date}.")

            if len(result.errors) == err_before and member is not None:
                seen_meeting_att_keys.add((m_date, m_type, member.member_number))
                result.cleaned_rows.append(
                    {
                        "row": row_num,
                        "meeting_date": m_date,
                        "meeting_type": m_type,
                        "title": title,
                        "venue": venue,
                        "minutes_summary": minutes,
                        "member": member,
                        "attendance_status": att_status,
                        "apology_reason": apology,
                    }
                )

        elif data_type == MigrationDataType.OFFICE_BEARERS:
            office = _clean_str(row.get("office")).upper()
            member = _require_member(row_num, row.get("member_number"))
            start_d = _require_date(row_num, "start_date", row.get("start_date"))
            end_d = parse_date_value(row.get("end_date"))
            t_status = _clean_str(row.get("term_status") or "COMPLETED").upper()
            notes = _clean_str(row.get("notes"))

            if office not in OfficeTitle.values:
                _err(row_num, "office", office, f"Must be one of: {', '.join(OfficeTitle.values)}.")
            if end_d is None:
                _err(row_num, "end_date", row.get("end_date"), "Valid end_date (YYYY-MM-DD) is required.")
            elif start_d is not None and end_d < start_d:
                _err(row_num, "end_date", end_d, "end_date cannot be earlier than start_date.")
            if t_status not in TermStatus.values:
                _err(row_num, "term_status", t_status, f"Must be one of: {', '.join(TermStatus.values)}.")

            if len(result.errors) == err_before and member is not None:
                result.cleaned_rows.append(
                    {
                        "row": row_num,
                        "office": office,
                        "member": member,
                        "start_date": start_d,
                        "end_date": end_d,
                        "term_status": t_status,
                        "notes": notes,
                    }
                )

        elif data_type == MigrationDataType.DIVIDENDS:
            fy_raw = _clean_str(row.get("financial_year"))
            fy = int(fy_raw) if fy_raw.isdigit() and 2019 <= int(fy_raw) <= today.year else None
            member = _require_member(row_num, row.get("member_number"))
            amt = _require_money(row_num, "amount", row.get("amount"))
            paid_date = _require_date(row_num, "paid_date", row.get("paid_date"))
            method = _clean_str(row.get("payment_method") or "EFT").upper()
            receipt_no = _clean_str(row.get("receipt_number")).upper()
            notes = _clean_str(row.get("notes"))

            if fy is None:
                _err(row_num, "financial_year", fy_raw, f"financial_year must be between 2019 and {today.year}.")
            if method not in PaymentMethod.values:
                _err(row_num, "payment_method", method, f"Must be one of: {', '.join(PaymentMethod.values)}.")
            if member is not None and fy is not None:
                dkey = (fy, member.member_number)
                if dkey in seen_dividend_keys:
                    _err(row_num, "member_number", member.member_number, f"Duplicate dividend row for {member.member_number} in FY {fy}.")

            if len(result.errors) == err_before and member is not None:
                seen_dividend_keys.add((fy, member.member_number))
                result.cleaned_rows.append(
                    {
                        "row": row_num,
                        "financial_year": fy,
                        "member": member,
                        "amount": amt,
                        "paid_date": paid_date,
                        "payment_method": method,
                        "receipt_number": receipt_no,
                        "notes": notes,
                    }
                )

        elif data_type == MigrationDataType.ACCOUNT_OPENING_BALANCES:
            acct_type = _clean_str(row.get("account_type")).upper()
            as_of = _require_date(row_num, "as_of_date", row.get("as_of_date"))
            bal = _require_money(row_num, "balance", row.get("balance"))
            ref = _clean_str(row.get("reference"))
            notes = _clean_str(row.get("notes"))

            allowed_accts = {"MAIN_BANK", "PROJECT_BANK", "MPESA_CLEARING", "PETTY_CASH"}
            if acct_type not in allowed_accts:
                _err(row_num, "account_type", acct_type, f"Must be one of: {', '.join(sorted(allowed_accts))}.")
            if as_of is not None and (acct_type, as_of) in seen_acct_open_keys:
                _err(row_num, "account_type", acct_type, f"Duplicate opening balance for {acct_type} on {as_of}.")

            if len(result.errors) == err_before:
                seen_acct_open_keys.add((acct_type, as_of))
                result.cleaned_rows.append(
                    {
                        "row": row_num,
                        "account_type": acct_type,
                        "as_of_date": as_of,
                        "balance": bal,
                        "reference": ref,
                        "notes": notes,
                    }
                )

    # Build Dry-Run Preview Summary
    total_monetary = ZERO
    for item in result.cleaned_rows:
        for k in (
            "amount_paid",
            "share_paid",
            "welfare_paid",
            "shares_balance",
            "welfare_balance",
            "fines_owed",
            "amount",
            "entitled_amount",
            "contribution_amount",
            "balance",
        ):
            if isinstance(item.get(k), Decimal):
                total_monetary = _q(total_monetary + item[k])

    sample_preview = []
    for item in result.cleaned_rows[:10]:
        clean_sample = {}
        for k, v in item.items():
            if k == "member":
                clean_sample["member"] = f"{v.member_number} — {v.full_name}"
            elif k == "loan":
                clean_sample["loan"] = v.loan_number
            elif isinstance(v, (date, Decimal)):
                clean_sample[k] = str(v)
            else:
                clean_sample[k] = v
        sample_preview.append(clean_sample)

    result.preview_summary = {
        "data_type": data_type,
        "total_rows": result.total_rows,
        "valid_rows": result.rows_valid,
        "rejected_rows": result.rows_rejected,
        "error_count": len(result.errors),
        "total_monetary": str(total_monetary),
        "sample_rows": sample_preview,
    }
    return result

