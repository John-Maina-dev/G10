"""
Management command: `python manage.py import_g10_members <path_to_csv_or_xlsx>`

Imports G-10 Self Help Group's 10 constitutional members (CSV or Excel `.xlsx`),
creating or updating:
  1. `accounts.User` login accounts (email + Kenyan phone auth) with RBAC roles
  2. `members.Member` profiles (enforcing `MAX_MEMBER_LIMIT` = 10 active members)
  3. Confidential `members.NextOfKin` nominations (Fernet-encrypted at rest)
  4. `contributions.EntryShareAccount` schedules and optional opening balance receipts
     posted cleanly through the Treasurer (`record_contribution_payment` + GL journal)
  5. Optional 4 I&M Bank Kitale `MainBankSignatory` mandates
  6. Optional 2-year `OfficeBearerTerm` records

All rows are validated atomically (all-or-nothing). Use `--dry-run` first to verify
a spreadsheet before writing to the live database.

Examples:
    python manage.py import_g10_members data/g10_members_template.csv --dry-run
    python manage.py import_g10_members data/g10_members_template.csv --credentials-out data/onboarding_credentials.csv
    python manage.py import_g10_members data/g10_members.xlsx --update-existing
    python manage.py import_g10_members --generate-template data/my_10_members.csv
"""

from datetime import date
from decimal import Decimal, InvalidOperation
import csv
from pathlib import Path
import secrets

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from accounts.models import AccountStatus, User, UserRole
from accounts.validators import normalize_phone_number
from contributions.models import ContributionReceipt, PaymentMethod
from contributions.services import ensure_entry_share_schedule, record_contribution_payment
from core.audit import record_audit_event
from core.constants import ConstitutionKey
from core.models import AuditCategory
from core.services import get_int_setting
from finance.accounting import appoint_main_bank_signatory, seed_chart_of_accounts
from finance.accounting_models import MainBankSignatory, SignatorySeat
from governance.leadership_models import OfficeBearerTerm, OfficeTitle, TermStatus
from governance.leadership_services import create_office_bearer_term
from members.models import Member, MembershipType, MemberStatus, NextOfKin, RelationshipChoices

ZERO = Decimal("0.00")

TEMPLATE_HEADERS = [
    "member_number",
    "full_name",
    "id_number",
    "phone",
    "email",
    "date_joined",
    "membership_type",
    "status",
    "role",
    "office_bearer_title",
    "office_term_start_date",
    "bank_signatory_seat",
    "bank_mandate_ref",
    "nok_full_name",
    "nok_relationship",
    "nok_id_number",
    "nok_phone",
    "nok_email",
    "nok_allocation_pct",
    "nok_is_trustee",
    "opening_entry_share_paid",
    "opening_monthly_shares_paid",
    "opening_welfare_paid",
    "opening_balance_date",
    "initial_password",
]


def _parse_bool(raw: str | None, default: bool = False) -> bool:
    if raw is None or str(raw).strip() == "":
        return default
    return str(raw).strip().lower() in {"1", "true", "yes", "y", "on"}


def _parse_date(raw: str | None, default: date) -> date:
    text = (str(raw or "")).strip()
    if not text:
        return default
    if isinstance(raw, date):
        return raw
    try:
        return date.fromisoformat(text[:10])
    except ValueError as exc:
        raise CommandError(f"Invalid date '{text}'. Use YYYY-MM-DD format.") from exc


def _parse_decimal(raw: str | None, field_name: str, default: Decimal = ZERO) -> Decimal:
    text = (str(raw or "")).strip().replace(",", "")
    if not text:
        return default
    try:
        val = Decimal(text).quantize(Decimal("0.01"))
    except InvalidOperation as exc:
        raise CommandError(f"Invalid numeric amount '{raw}' in column '{field_name}'.") from exc
    if val < ZERO:
        raise CommandError(f"Negative amount '{raw}' is not permitted in column '{field_name}'.")
    return val


def _split_full_name(full_name: str) -> tuple[str, str]:
    parts = [p for p in (full_name or "").strip().split() if p]
    if not parts:
        return ("", "")
    if len(parts) == 1:
        return (parts[0], "")
    return (parts[0], " ".join(parts[1:]))


def _read_rows(file_path: Path) -> list[dict[str, str]]:
    if not file_path.exists():
        raise CommandError(f"Import file not found: {file_path}")

    suffix = file_path.suffix.lower()
    if suffix == ".csv":
        with file_path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            if not reader.fieldnames:
                raise CommandError("CSV file is empty or missing header row.")
            return [
                {
                    (k or "").strip().lower(): (v or "").strip()
                    for k, v in row.items()
                    if k is not None
                }
                for row in reader
                if any((v or "").strip() for v in row.values())
            ]

    if suffix in {".xlsx", ".xlsm"}:
        try:
            import openpyxl
        except ImportError as exc:
            raise CommandError("openpyxl is required to import .xlsx files.") from exc

        wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
        try:
            ws = wb.active
            raw_rows = list(ws.iter_rows(values_only=True))
        finally:
            wb.close()
        if not raw_rows:
            raise CommandError("Excel worksheet is empty.")
        headers = [str(h or "").strip().lower() for h in raw_rows[0]]
        result: list[dict[str, str]] = []
        for values in raw_rows[1:]:
            if not any(v is not None and str(v).strip() != "" for v in values):
                continue
            row_dict = {}
            for idx, key in enumerate(headers):
                if not key:
                    continue
                val = values[idx] if idx < len(values) else ""
                if isinstance(val, date):
                    row_dict[key] = val.isoformat()[:10]
                else:
                    row_dict[key] = "" if val is None else str(val).strip()
            result.append(row_dict)
        return result

    raise CommandError(f"Unsupported file format '{suffix}'. Provide a .csv or .xlsx file.")


class Command(BaseCommand):
    help = (
        "Import G-10's 10 members from CSV or Excel (.xlsx), including login accounts, roles, "
        "encrypted Next of Kin, optional opening balances, bank signatories, and officer terms."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "file_path",
            nargs="?",
            type=str,
            help="Path to the member import .csv or .xlsx file.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            default=False,
            help="Validate all rows inside a rolled-back transaction without saving any changes.",
        )
        parser.add_argument(
            "--update-existing",
            action="store_true",
            default=False,
            help="Update existing matching members/users instead of failing on duplicates.",
        )
        parser.add_argument(
            "--default-password",
            type=str,
            default="",
            help="Optional fallback initial password for new accounts (otherwise random strong passwords are generated).",
        )
        parser.add_argument(
            "--credentials-out",
            type=str,
            default="",
            help="Optional CSV path to write newly created accounts' temporary credentials (excluded from git).",
        )
        parser.add_argument(
            "--generate-template",
            type=str,
            default="",
            help="Write a blank CSV template with all supported columns to the given path and exit.",
        )

    def handle(self, *args, **options):
        template_out = (options.get("generate_template") or "").strip()
        if template_out:
            out_path = Path(template_out).expanduser().resolve()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            with out_path.open("w", encoding="utf-8", newline="") as fh:
                writer = csv.writer(fh)
                writer.writerow(TEMPLATE_HEADERS)
            self.stdout.write(self.style.SUCCESS(f"Generated G-10 member import template: {out_path}"))
            return

        raw_path = (options.get("file_path") or "").strip()
        if not raw_path:
            raise CommandError(
                "Provide a CSV/XLSX file path, or pass --generate-template <path> to create one."
            )

        file_path = Path(raw_path).expanduser().resolve()
        rows = _read_rows(file_path)
        if not rows:
            raise CommandError("No member rows found in import file.")

        dry_run: bool = bool(options["dry_run"])
        update_existing: bool = bool(options["update_existing"])
        default_password: str = options.get("default_password") or ""
        credentials_out: str = (options.get("credentials_out") or "").strip()

        required_cols = {"full_name", "id_number", "phone", "email"}
        missing_cols = required_cols - set(rows[0].keys())
        if missing_cols:
            raise CommandError(
                f"Import file is missing required column(s): {', '.join(sorted(missing_cols))}."
            )

        # Ensure constitutional roles & Chart of Accounts exist before importing
        call_command("setup_roles", verbosity=0)
        seed_chart_of_accounts()

        max_active = get_int_setting(ConstitutionKey.MAX_MEMBER_LIMIT)

        created_users = 0
        updated_users = 0
        created_members = 0
        updated_members = 0
        nok_saved = 0
        opening_receipts = 0
        signatories_appointed = 0
        terms_recorded = 0
        generated_credentials: list[dict[str, str]] = []

        # Deferred post-member actions (need Treasurer & Secretary/Chair users created first)
        deferred_balances: list[tuple[Member, Decimal, Decimal, Decimal, date]] = []
        deferred_signatories: list[tuple[str, User, Member, str, date]] = []
        deferred_terms: list[tuple[str, Member, date]] = []

        try:
            with transaction.atomic():
                # Pass 1: Create / update Users, Members & confidential Next of Kin
                for idx, row in enumerate(rows, start=2):
                    full_name = row.get("full_name", "").strip()
                    id_number = row.get("id_number", "").strip().upper()
                    raw_phone = row.get("phone", "").strip()
                    email = row.get("email", "").strip().lower()
                    member_number = row.get("member_number", "").strip().upper()

                    if not (full_name and id_number and raw_phone and email):
                        raise CommandError(
                            f"Row {idx}: full_name, id_number, phone, and email are all required."
                        )

                    phone = normalize_phone_number(raw_phone)
                    date_joined = _parse_date(row.get("date_joined"), default=date(2019, 4, 28))

                    membership_type = (row.get("membership_type") or MembershipType.FOUNDING).strip().upper()
                    if membership_type not in MembershipType.values:
                        raise CommandError(
                            f"Row {idx}: invalid membership_type '{membership_type}'. "
                            f"Allowed: {', '.join(MembershipType.values)}."
                        )

                    status = (row.get("status") or MemberStatus.ACTIVE).strip().upper()
                    if status not in MemberStatus.values:
                        raise CommandError(
                            f"Row {idx}: invalid status '{status}'. Allowed: {', '.join(MemberStatus.values)}."
                        )

                    role = (row.get("role") or UserRole.MEMBER).strip().upper()
                    if role not in UserRole.values:
                        raise CommandError(
                            f"Row {idx}: invalid role '{role}'. Allowed: {', '.join(UserRole.values)}."
                        )

                    # Locate existing User
                    user = User.objects.filter(email=email).first() or User.objects.filter(phone_number=phone).first()
                    first_name, last_name = _split_full_name(full_name)

                    if user is None:
                        raw_pwd = row.get("initial_password") or default_password or f"G10-{secrets.token_urlsafe(9)}"
                        user = User.objects.create_user(
                            email=email,
                            password=raw_pwd,
                            first_name=first_name,
                            last_name=last_name,
                            phone_number=phone,
                            id_number=id_number,
                            role=role,
                            account_status=AccountStatus.ACTIVE,
                            is_staff=(role == UserRole.SYSTEM_ADMIN),
                            is_superuser=(role == UserRole.SYSTEM_ADMIN),
                        )
                        created_users += 1
                        generated_credentials.append(
                            {
                                "member_number": member_number or "(auto)",
                                "full_name": full_name,
                                "email": email,
                                "phone": phone,
                                "role": role,
                                "temporary_password": raw_pwd,
                            }
                        )
                    else:
                        if not update_existing:
                            raise CommandError(
                                f"Row {idx}: User '{email}' / '{phone}' already exists. "
                                f"Pass --update-existing to update existing records."
                            )
                        user.first_name = first_name
                        user.last_name = last_name
                        user.phone_number = phone
                        user.role = role
                        user.full_clean()
                        user.save()
                        updated_users += 1

                    # Locate existing Member
                    member = None
                    if member_number:
                        member = Member.objects.filter(member_number=member_number).first()
                    if member is None:
                        member = (
                            Member.objects.filter(id_number=id_number).first()
                            or Member.objects.filter(email=email).first()
                        )

                    if member is None:
                        member = Member(
                            user=user,
                            member_number=member_number,
                            full_name=full_name,
                            id_number=id_number,
                            phone=phone,
                            email=email,
                            date_joined=date_joined,
                            membership_type=membership_type,
                            status=status,
                        )
                        try:
                            member.full_clean()
                        except ValidationError as exc:
                            raise CommandError(f"Row {idx} ({full_name}): {exc.message_dict or exc.messages}") from exc
                        member.save()
                        created_members += 1
                    else:
                        if not update_existing:
                            raise CommandError(
                                f"Row {idx}: Member '{member.member_number}' already exists. "
                                f"Pass --update-existing to update existing records."
                            )
                        member.user = user
                        member.full_name = full_name
                        member.id_number = id_number
                        member.phone = phone
                        member.email = email
                        member.date_joined = date_joined
                        member.membership_type = membership_type
                        member.status = status
                        try:
                            member.full_clean()
                        except ValidationError as exc:
                            raise CommandError(f"Row {idx} ({full_name}): {exc.message_dict or exc.messages}") from exc
                        member.save()
                        updated_members += 1

                    # Ensure constitutional Entry Share schedule exists
                    ensure_entry_share_schedule(member, as_of_date=date_joined)

                    # Confidential Next of Kin (encrypted at rest via EncryptedTextField)
                    nok_name = row.get("nok_full_name", "").strip()
                    if nok_name:
                        nok_rel = (row.get("nok_relationship") or RelationshipChoices.SPOUSE).strip().upper()
                        if nok_rel not in RelationshipChoices.values:
                            raise CommandError(
                                f"Row {idx}: invalid nok_relationship '{nok_rel}'. "
                                f"Allowed: {', '.join(RelationshipChoices.values)}."
                            )
                        nok_phone_raw = row.get("nok_phone", "").strip()
                        if not nok_phone_raw:
                            raise CommandError(f"Row {idx}: nok_phone is required when nok_full_name is provided.")
                        nok_phone = normalize_phone_number(nok_phone_raw)
                        nok_id = row.get("nok_id_number", "").strip().upper()
                        nok_email = row.get("nok_email", "").strip().lower()
                        nok_alloc = _parse_decimal(
                            row.get("nok_allocation_pct"), "nok_allocation_pct", default=Decimal("100.00")
                        )
                        nok_trustee = _parse_bool(row.get("nok_is_trustee"), default=False)

                        nok = NextOfKin.objects.filter(member=member, is_primary=True).first()
                        if nok is None:
                            nok = NextOfKin(
                                member=member,
                                full_name=nok_name,
                                relationship=nok_rel,
                                id_number=nok_id,
                                phone=nok_phone,
                                email=nok_email,
                                allocation_percentage=nok_alloc,
                                is_primary=True,
                                is_trustee=nok_trustee,
                            )
                        else:
                            nok.full_name = nok_name
                            nok.relationship = nok_rel
                            nok.id_number = nok_id
                            nok.phone = nok_phone
                            nok.email = nok_email
                            nok.allocation_percentage = nok_alloc
                            nok.is_trustee = nok_trustee
                        try:
                            nok.full_clean()
                        except ValidationError as exc:
                            raise CommandError(f"Row {idx} Next of Kin ({nok_name}): {exc.message_dict or exc.messages}") from exc
                        nok.save()
                        nok_saved += 1

                    # Queue opening balances (recorded by Treasurer in Pass 2)
                    entry_paid = _parse_decimal(row.get("opening_entry_share_paid"), "opening_entry_share_paid")
                    monthly_paid = _parse_decimal(row.get("opening_monthly_shares_paid"), "opening_monthly_shares_paid")
                    welfare_paid = _parse_decimal(row.get("opening_welfare_paid"), "opening_welfare_paid")
                    if entry_paid > ZERO or monthly_paid > ZERO or welfare_paid > ZERO:
                        bal_date = _parse_date(row.get("opening_balance_date"), default=timezone.localdate())
                        deferred_balances.append((member, entry_paid, monthly_paid, welfare_paid, bal_date))

                    # Queue I&M Bank signatory appointment
                    sig_seat = row.get("bank_signatory_seat", "").strip().upper()
                    if sig_seat:
                        if sig_seat not in SignatorySeat.values:
                            raise CommandError(
                                f"Row {idx}: invalid bank_signatory_seat '{sig_seat}'. "
                                f"Allowed: {', '.join(SignatorySeat.values)}."
                            )
                        deferred_signatories.append(
                            (sig_seat, user, member, row.get("bank_mandate_ref", "").strip(), date_joined)
                        )

                    # Queue Office Bearer 2-year tenure record
                    office_title = row.get("office_bearer_title", "").strip().upper()
                    if office_title:
                        if office_title not in OfficeTitle.values:
                            raise CommandError(
                                f"Row {idx}: invalid office_bearer_title '{office_title}'. "
                                f"Allowed: {', '.join(OfficeTitle.values)}."
                            )
                        term_start = _parse_date(row.get("office_term_start_date"), default=date_joined)
                        deferred_terms.append((office_title, member, term_start))

                # Constitutional sanity check: active member cap (MAX_MEMBER_LIMIT = 10)
                active_total = Member.objects.filter(status=MemberStatus.ACTIVE).count()
                if active_total > max_active:
                    raise CommandError(
                        f"Constitutional limit exceeded: import results in {active_total} active members, "
                        f"but MAX_MEMBER_LIMIT is {max_active}."
                    )

                # Resolve authoritative officers for Pass 2 (strictly enforcing constitutional RBAC!)
                treasurer_user = User.objects.filter(role=UserRole.TREASURER, is_active=True).first()
                governance_officer = (
                    User.objects.filter(role=UserRole.SECRETARY, is_active=True).first()
                    or User.objects.filter(role=UserRole.CHAIRPERSON, is_active=True).first()
                )

                # Attach Secretary attribution to imported Next of Kin records
                if governance_officer and getattr(governance_officer, "role", None) == UserRole.SECRETARY:
                    NextOfKin.objects.filter(recorded_by__isnull=True).update(recorded_by=governance_officer)

                # Pass 2a: Record opening contribution balances strictly via Treasurer
                if deferred_balances:
                    if treasurer_user is None:
                        raise CommandError(
                            "Opening balances were provided, but no active TREASURER account exists "
                            "in the import file or database to record money constitutionally."
                        )
                    for member, entry_amt, monthly_amt, welfare_amt, bal_date in deferred_balances:
                        ref_code = f"OPENING-IMPORT-{member.member_number}"
                        if ContributionReceipt.objects.filter(
                            member=member, payment_reference=ref_code
                        ).exists():
                            continue
                        record_contribution_payment(
                            member=member,
                            recorded_by=treasurer_user,
                            payment_date=bal_date,
                            payment_method=PaymentMethod.BANK_DEPOSIT,
                            payment_reference=ref_code,
                            entry_share_amount=entry_amt,
                            monthly_share_amount=monthly_amt,
                            welfare_amount=welfare_amt,
                            notes="Opening member balance imported during G-10 system onboarding.",
                        )
                        opening_receipts += 1

                # Pass 2b: Appoint I&M Bank Kitale signatories via Chairperson/Secretary
                if deferred_signatories:
                    if governance_officer is None:
                        raise CommandError(
                            "bank_signatory_seat values were provided, but no active CHAIRPERSON or "
                            "SECRETARY exists in the import file or database."
                        )
                    for seat, usr, mbr, mandate_ref, app_date in deferred_signatories:
                        already = MainBankSignatory.objects.filter(
                            seat=seat, user=usr, is_active=True
                        ).exists()
                        if already:
                            continue
                        appoint_main_bank_signatory(
                            seat=seat,
                            user=usr,
                            member=mbr,
                            bank_mandate_reference=mandate_ref or f"IM-KITALE-{seat}",
                            appointed_date=app_date,
                            appointed_by=governance_officer,
                        )
                        signatories_appointed += 1

                # Pass 2c: Record 2-year Office Bearer tenure terms via Chairperson/Secretary
                if deferred_terms:
                    if governance_officer is None:
                        raise CommandError(
                            "office_bearer_title values were provided, but no active CHAIRPERSON or "
                            "SECRETARY exists in the import file or database."
                        )
                    for office, mbr, term_start in deferred_terms:
                        already_term = OfficeBearerTerm.objects.filter(
                            office=office, member=mbr, status=TermStatus.ACTIVE
                        ).exists()
                        if already_term:
                            continue
                        create_office_bearer_term(
                            office=office,
                            member=mbr,
                            start_date=term_start,
                            recorded_by=governance_officer,
                            notes="Imported during G-10 initial onboarding.",
                        )
                        terms_recorded += 1

                if dry_run:
                    transaction.set_rollback(True)
                else:
                    record_audit_event(
                        category=AuditCategory.GOVERNANCE,
                        action="MEMBERS_BULK_IMPORTED",
                        actor=governance_officer or treasurer_user,
                        target_model="members.member",
                        target_pk=file_path.name,
                        target_repr=file_path.name,
                        summary=(
                            f"Imported {len(rows)} row(s) from {file_path.name}: "
                            f"{created_members} new / {updated_members} updated member(s), "
                            f"{nok_saved} Next of Kin, {opening_receipts} opening receipt(s), "
                            f"{signatories_appointed} bank signatory seat(s), {terms_recorded} office term(s)."
                        ),
                        metadata={
                            "rows": len(rows),
                            "created_members": created_members,
                            "updated_members": updated_members,
                            "created_users": created_users,
                            "nok_saved": nok_saved,
                            "opening_receipts": opening_receipts,
                            "signatories_appointed": signatories_appointed,
                            "terms_recorded": terms_recorded,
                        },
                    )
        except ValidationError as exc:
            raise CommandError(f"Validation failed during import: {exc}") from exc

        # Export onboarding credentials CSV if requested (only on real non-dry-run imports)
        if not dry_run and credentials_out and generated_credentials:
            cred_path = Path(credentials_out).expanduser().resolve()
            cred_path.parent.mkdir(parents=True, exist_ok=True)
            with cred_path.open("w", encoding="utf-8", newline="") as fh:
                writer = csv.DictWriter(
                    fh,
                    fieldnames=[
                        "member_number",
                        "full_name",
                        "email",
                        "phone",
                        "role",
                        "temporary_password",
                    ],
                )
                writer.writeheader()
                writer.writerows(generated_credentials)
            self.stdout.write(
                self.style.WARNING(
                    f"Wrote {len(generated_credentials)} temporary onboarding credential(s) to {cred_path}. "
                    f"Distribute securely and delete this file after members change their passwords."
                )
            )

        mode_tag = "[DRY-RUN — NO CHANGES SAVED]" if dry_run else "[COMMITTED]"
        self.stdout.write(
            self.style.SUCCESS(
                f"{mode_tag} G-10 member import complete ({len(rows)} row(s)): "
                f"Users +{created_users}/~{updated_users} | "
                f"Members +{created_members}/~{updated_members} | "
                f"Next of Kin: {nok_saved} | "
                f"Opening Receipts: {opening_receipts} | "
                f"Bank Signatories: {signatories_appointed} | "
                f"Officer Terms: {terms_recorded}"
            )
        )

