"""
Cached service layer for reading and seeding `ConstitutionSetting` values.

All domain apps read constitutional rules through these helpers so zero
monetary amounts, rates, limits, or deadlines are ever hard-coded.
"""

from decimal import Decimal
from typing import Any

from django.core.cache import cache
from django.db import OperationalError, ProgrammingError, transaction

from core.constants import (
    CONSTITUTION_DEFAULTS,
    CONSTITUTION_DEFAULTS_BY_KEY,
    GROUP_FORMATION_DATE,
)
from core.models import (
    ChangeType,
    ConstitutionSetting,
    ConstitutionSettingHistory,
    SettingValueType,
)

_CACHE_KEY_ALL = "g10:constitution:all_settings_v1"
_CACHE_TIMEOUT_SECONDS = 300


def invalidate_constitution_cache() -> None:
    """Clear cached constitutional values immediately after any save or amendment."""
    cache.delete(_CACHE_KEY_ALL)


def seed_constitution_settings(created_by=None) -> tuple[int, int]:
    """
    Idempotently seed all default G-10 constitutional rules into the database.

    Existing settings (including amended values) are never overwritten.
    Returns `(created_count, total_count)`.
    """
    created_count = 0
    with transaction.atomic():
        for default in CONSTITUTION_DEFAULTS:
            setting, created = ConstitutionSetting.objects.get_or_create(
                key=default.key,
                defaults={
                    "label": default.label,
                    "category": default.category,
                    "value_type": default.value_type,
                    "raw_value": default.raw_value,
                    "unit": default.unit,
                    "clause_reference": default.clause_reference,
                    "description": default.description,
                    "version": 1,
                    "effective_date": GROUP_FORMATION_DATE,
                    "last_amended_by": created_by,
                },
            )
            if created:
                created_count += 1
                ConstitutionSettingHistory.objects.create(
                    setting=setting,
                    version=1,
                    change_type=ChangeType.INITIAL_ADOPTION,
                    previous_value="",
                    new_value=setting.raw_value,
                    meeting_reference="G-10 Formation Meeting (Kitale, Kenya)",
                    amendment_date=GROUP_FORMATION_DATE,
                    approved_by=created_by,
                    approver_names="Founding Members (10/10)",
                    total_eligible_members=10,
                    votes_in_favor=10,
                    votes_against=0,
                    votes_abstained=0,
                    registrar_approved=True,
                    reason="Initial adoption of the G-10 Self Help Group Constitution.",
                )

    invalidate_constitution_cache()
    return created_count, len(CONSTITUTION_DEFAULTS)


def _load_settings_snapshot() -> dict[str, dict[str, Any]]:
    """
    Load all `ConstitutionSetting` rows in a single query and cache them.

    Falls back to seed blueprints only if called before initial DB migrations exist.
    """
    cached = cache.get(_CACHE_KEY_ALL)
    if cached is not None:
        return cached

    try:
        rows = list(ConstitutionSetting.objects.all())
    except (OperationalError, ProgrammingError):
        # Database table does not exist yet (e.g. during initial migrations).
        rows = []

    if not rows:
        # Auto-seed cleanly if the table exists and is empty; otherwise fallback.
        try:
            seed_constitution_settings()
            rows = list(ConstitutionSetting.objects.all())
        except (OperationalError, ProgrammingError):
            return {
                item.key: {
                    "value_type": item.value_type,
                    "raw_value": item.raw_value,
                    "unit": item.unit,
                    "version": 1,
                }
                for item in CONSTITUTION_DEFAULTS
            }

    snapshot = {
        row.key: {
            "value_type": row.value_type,
            "raw_value": row.raw_value,
            "unit": row.unit,
            "version": row.version,
        }
        for row in rows
    }
    cache.set(_CACHE_KEY_ALL, snapshot, timeout=_CACHE_TIMEOUT_SECONDS)
    return snapshot


def _get_entry(key: str) -> dict[str, Any]:
    normalized_key = key.strip().upper()
    snapshot = _load_settings_snapshot()
    if normalized_key in snapshot:
        return snapshot[normalized_key]

    # If a newly introduced default key hasn't been seeded yet, seed and retry once.
    if normalized_key in CONSTITUTION_DEFAULTS_BY_KEY:
        try:
            seed_constitution_settings()
            snapshot = _load_settings_snapshot()
            if normalized_key in snapshot:
                return snapshot[normalized_key]
        except (OperationalError, ProgrammingError):
            default = CONSTITUTION_DEFAULTS_BY_KEY[normalized_key]
            return {
                "value_type": default.value_type,
                "raw_value": default.raw_value,
                "unit": default.unit,
                "version": 1,
            }

    raise KeyError(f"Unknown ConstitutionSetting key: '{normalized_key}'")


def get_setting_value(key: str) -> Decimal | int | str:
    """Return the typed active value (`Decimal`, `int`, or `str`) for `key`."""
    entry = _get_entry(key)
    vtype = entry["value_type"]
    raw = entry["raw_value"]
    if vtype in {SettingValueType.DECIMAL_AMOUNT, SettingValueType.DECIMAL_RATE}:
        return Decimal(raw)
    if vtype == SettingValueType.INTEGER:
        return int(raw)
    return raw


def get_decimal_setting(key: str) -> Decimal:
    """Return a monetary amount or percentage rate as a `Decimal`."""
    val = get_setting_value(key)
    if not isinstance(val, Decimal):
        raise TypeError(f"ConstitutionSetting '{key}' is not a Decimal value.")
    return val


def get_rate_fraction(key: str) -> Decimal:
    """Return a `DECIMAL_RATE` setting divided by 100 (e.g. 5.00 -> Decimal('0.05'))."""
    entry = _get_entry(key)
    if entry["value_type"] != SettingValueType.DECIMAL_RATE:
        raise TypeError(f"ConstitutionSetting '{key}' is not a DECIMAL_RATE setting.")
    return Decimal(entry["raw_value"]) / Decimal("100")


def get_int_setting(key: str) -> int:
    """Return an integer rule (e.g. member limit, months, days) as `int`."""
    val = get_setting_value(key)
    if not isinstance(val, int) or isinstance(val, bool):
        raise TypeError(f"ConstitutionSetting '{key}' is not an INTEGER value.")
    return val


def get_text_setting(key: str) -> str:
    """Return a text rule (e.g. meeting day, AGM deadline, bank name) as `str`."""
    val = get_setting_value(key)
    if not isinstance(val, str):
        raise TypeError(f"ConstitutionSetting '{key}' is not a TEXT value.")
    return val


def get_all_typed_settings() -> dict[str, Decimal | int | str]:
    """Return a dict mapping every constitutional key to its live typed value."""
    snapshot = _load_settings_snapshot()
    result: dict[str, Decimal | int | str] = {}
    for key, entry in snapshot.items():
        vtype = entry["value_type"]
        raw = entry["raw_value"]
        if vtype in {SettingValueType.DECIMAL_AMOUNT, SettingValueType.DECIMAL_RATE}:
            result[key] = Decimal(raw)
        elif vtype == SettingValueType.INTEGER:
            result[key] = int(raw)
        else:
            result[key] = raw
    return result


def get_setting_value_as_of(key: str, as_of_date) -> Decimal | int | str:
    """
    Resolve the constitutional setting value in force on `as_of_date` using
    `ConstitutionSetting.effective_date` (`effective_from`) and `ConstitutionSettingHistory`.

    Ensures historic imported months and backdated entries use the exact rate that applied
    on that date rather than retroactively applying newer 2/3 amendments.
    """
    if as_of_date is None:
        return get_setting_value(key)

    normalized_key = key.strip().upper()
    setting = ConstitutionSetting.objects.filter(key=normalized_key).first()
    if setting is None:
        return get_setting_value(normalized_key)

    vtype = setting.value_type
    hist = (
        ConstitutionSettingHistory.objects.filter(
            setting=setting,
            amendment_date__lte=as_of_date,
        )
        .order_by("-amendment_date", "-version")
        .first()
    )
    if hist is not None:
        raw = hist.new_value
    else:
        earliest = (
            ConstitutionSettingHistory.objects.filter(setting=setting)
            .order_by("amendment_date", "version")
            .first()
        )
        if earliest is not None and earliest.previous_value:
            raw = earliest.previous_value
        elif earliest is not None:
            raw = earliest.new_value
        else:
            raw = setting.raw_value

    if vtype in {SettingValueType.DECIMAL_AMOUNT, SettingValueType.DECIMAL_RATE}:
        return Decimal(raw)
    if vtype == SettingValueType.INTEGER:
        return int(raw)
    return raw


def get_decimal_setting_as_of(key: str, as_of_date) -> Decimal:
    """Return a historical monetary amount or percentage rate in force on `as_of_date`."""
    val = get_setting_value_as_of(key, as_of_date)
    if not isinstance(val, Decimal):
        raise TypeError(f"ConstitutionSetting '{key}' is not a Decimal value.")
    return val


def get_int_setting_as_of(key: str, as_of_date) -> int:
    """Return a historical integer constitutional rule in force on `as_of_date`."""
    val = get_setting_value_as_of(key, as_of_date)
    if not isinstance(val, int) or isinstance(val, bool):
        raise TypeError(f"ConstitutionSetting '{key}' is not an INTEGER value.")
    return val

