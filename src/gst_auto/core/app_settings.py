"""Values an operator can change in Settings, kept in ``data/app_settings.json``.

Secrets, the language and the theme stay in ``.env``. Everything here has a default that equals what the program
did before the setting existed, and only values that differ from the default are written to the file, so a reset
is just removing them. The statutory values (GST rates, late-fee amounts, due days and so on) are in the list too:
they change only when the law does, and the Settings screen says so.

Read a value where it is used (``app_settings.number("bill_total_tolerance")``), not into a module constant, so a
change in Settings applies at once.
"""
from __future__ import annotations

import json
import logging
import os
import re
from datetime import date
from typing import TYPE_CHECKING, Any, cast

from gst_auto.core import data_paths
from gst_auto.models import Setting

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

SETTINGS_FILE = data_paths.data_file("app_settings.json")
_audit = logging.getLogger("gst_auto.audit")
GROUPS = ("reading", "checks", "timing", "statutory", "hints")
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")

DEFAULT_HINTS = [
    ["cake", "1905", 5.0], ["candle", "3406", 18.0], ["balloon", "9505", 18.0], ["ballons", "9505", 18.0],
    ["chocolate", "1806", 18.0], ["pepsi", "2202", 28.0], ["sprite", "2202", 28.0], ["mask", "9505", 18.0],
    ["samosa", "1905", 5.0], ["snack", "1905", 5.0], ["delivery", "9967", 18.0], ["consulting", "9983", 18.0],
    ["software", "9983", 18.0], ["service", "9983", 18.0],
]

SETTINGS = (
    # reading and sending
    Setting("ai_model", "reading", "text", "gemini-3.5-flash-lite"),
    Setting("ai_delay_seconds", "reading", "float", 6.0, 0, 300),
    Setting("email_delay_seconds", "reading", "float", 2.0, 0, 60),
    # checks
    Setting("bill_total_tolerance", "checks", "float", 1.5, 0, 100),
    Setting("bill_split_tolerance", "checks", "float", 0.5, 0, 100),
    Setting("item_total_tolerance", "checks", "float", 2.0, 0, 1000),
    Setting("item_total_tolerance_pct", "checks", "float", 0.5, 0, 10),
    Setting("hygiene_rate_tolerance", "checks", "float", 0.5, 0, 5),
    Setting("gstr1_money_tolerance", "checks", "float", 1.0, 0, 100),
    Setting("gstr1_split_tolerance", "checks", "float", 0.02, 0, 10),
    Setting("gstr1_rate_tolerance", "checks", "float", 0.10, 0, 5),
    Setting("gstr1_rate_check_from", "checks", "float", 500.0, 0, 10_000_000),
    Setting("quantity_check_from", "checks", "float", 50000.0, 0, 1_000_000_000),
    Setting("recon_exact_tolerance", "checks", "float", 1.0, 0, 1000),
    Setting("recon_fuzzy_tolerance", "checks", "float", 5.0, 0, 1000),
    # timing and defaults
    Setting("notice_urgent_days", "timing", "int", 7, 1, 60),
    Setting("notice_critical_days", "timing", "int", 2, 0, 30),
    Setting("notice_sla_days", "timing", "pairs", {
        "ASMT-10": 30, "DRC-01": 30, "DRC-01A": 15, "REG-17": 7, "RFD-08": 15, "SUMMONS": 7,
    }, 1, 365),
    Setting("notice_sla_other_days", "timing", "int", 30, 1, 365),
    Setting("log_retention_days", "timing", "int", 30, 1, 3650),
    Setting("log_level", "timing", "text", "INFO"),
    Setting("default_period", "timing", "text", ""),
    # statutory
    Setting("gst_rates", "statutory", "numbers", [0.0, 0.1, 0.25, 1.0, 1.5, 3.0, 5.0, 6.0, 7.5, 12.0, 18.0, 28.0, 40.0], 0, 100),
    Setting("b2cl_threshold", "statutory", "float", 100000.0, 0, 1_000_000_000),
    Setting("late_fee_daily", "statutory", "float", 50.0, 0, 10000),
    Setting("late_fee_daily_nil", "statutory", "float", 20.0, 0, 10000),
    Setting("late_fee_cap_nil", "statutory", "float", 500.0, 0, 1_000_000),
    Setting("late_fee_cap_up_to_1_5", "statutory", "float", 2000.0, 0, 1_000_000),
    Setting("late_fee_cap_1_5_to_5", "statutory", "float", 5000.0, 0, 1_000_000),
    Setting("late_fee_cap_above_5", "statutory", "float", 10000.0, 0, 1_000_000),
    Setting("late_fee_cap_unset", "statutory", "float", 5000.0, 0, 1_000_000),
    Setting("interest_rate_percent", "statutory", "float", 18.0, 0, 100),
    Setting("due_day_gstr1", "statutory", "int", 11, 1, 28),
    Setting("due_day_gstr1_quarterly", "statutory", "int", 13, 1, 28),
    Setting("due_day_iff", "statutory", "int", 13, 1, 28),
    Setting("due_day_gstr3b", "statutory", "int", 20, 1, 28),
    Setting("due_day_gstr3b_quarterly_first", "statutory", "int", 22, 1, 28),
    Setting("due_day_gstr3b_quarterly_second", "statutory", "int", 24, 1, 28),
    Setting("due_day_pmt06", "statutory", "int", 25, 1, 28),
    Setting("qrmp_first_group_states", "statutory", "codes", [
        "33", "32", "29", "36", "37", "34", "35", "31", "27", "24", "22", "23", "30", "26",
    ]),
    Setting("hsn_digits_up_to_5cr", "statutory", "int", 4, 4, 8),
    Setting("hsn_digits_above_5cr", "statutory", "int", 6, 4, 8),
    # item names
    Setting("item_gst_hints", "hints", "hints", DEFAULT_HINTS),
)
BY_KEY = {setting.key: setting for setting in SETTINGS}
_cache: dict[str, Any] = {"key": None, "values": {}}


class SettingError(ValueError):
    """A value that cannot be saved for a setting. `key` is the setting and `reason` says what is wrong."""

    def __init__(self, key: str, reason: str) -> None:
        super().__init__(f"{key}: {reason}")
        self.key = key
        self.reason = reason


def definition(key: str) -> Setting:
    """The setting with this key. Raises KeyError for a key that is not a setting."""
    return BY_KEY[key]


def in_group(group: str) -> list[Setting]:
    return [setting for setting in SETTINGS if setting.group == group]


# ---------- checking what was typed ----------
def _number(setting: Setting, raw: object) -> float:
    try:
        value = float(str(raw).replace(",", "").strip())
    except ValueError as exc:
        raise SettingError(setting.key, "must be a number") from exc
    low, high = setting.minimum, setting.maximum
    if (low is not None and value < low) or (high is not None and value > high):
        raise SettingError(setting.key, f"must be between {low:g} and {high:g}")
    return value


def _as_sequence(raw: object) -> Sequence[object] | None:
    return cast("Sequence[object]", raw) if isinstance(raw, list | tuple) else None


def _as_mapping(raw: object) -> Mapping[object, object] | None:
    return cast("Mapping[object, object]", raw) if isinstance(raw, dict) else None


def _items(raw: object) -> list[str]:
    if isinstance(raw, str):
        return [part.strip() for part in re.split(r"[,\n;]", raw) if part.strip()]
    sequence = _as_sequence(raw)
    if sequence is not None:
        return [str(part).strip() for part in sequence if str(part).strip()]
    raise ValueError("must be a list")


def _pairs(setting: Setting, raw: object) -> dict[str, int]:
    mapping = _as_mapping(raw)
    entries: list[tuple[str, object]] = []
    if mapping is not None:
        entries = [(str(name), value) for name, value in mapping.items()]
    else:
        for line in _items(raw):
            name, sep, value = line.partition("=")
            if not sep:
                raise SettingError(setting.key, f"'{line}' must be written as NAME=days")
            entries.append((name, value))
    cleaned: dict[str, int] = {}
    for name, days_raw in entries:
        label = name.strip().upper()
        if not label:
            raise SettingError(setting.key, "a name is missing")
        days = _number(Setting(setting.key, setting.group, "int", 0, setting.minimum, setting.maximum), days_raw)
        cleaned[label] = int(days)
    if not cleaned:
        raise SettingError(setting.key, "needs at least one entry")
    return cleaned


def _hints(setting: Setting, raw: object) -> list[list[Any]]:
    entries = _as_sequence(raw)
    if entries is None:
        raise SettingError(setting.key, "must be a list of rows")
    rows: list[list[Any]] = []
    for entry in entries:
        row = _as_sequence(entry)
        if row is None or len(row) != 3:
            raise SettingError(setting.key, "each row needs a name, an HSN/SAC code and a GST rate")
        word, code, rate = (str(part).strip() for part in row)
        if not word and not code and not rate:
            continue  # an empty row is left out
        digits = re.sub(r"\D", "", code)
        if not word or len(digits) not in {4, 6, 8}:
            raise SettingError(setting.key, f"'{word or code}' needs a word and an HSN/SAC code of 4, 6 or 8 digits")
        rows.append([word.lower(), digits, _number(Setting(setting.key, "hints", "float", 0, 0, 100), rate)])
    return rows


def clean(setting: Setting, raw: object) -> object:
    """The value to store for what was typed or imported. Raises SettingError when it is not acceptable."""
    kind = setting.kind
    if kind == "int":
        value = _number(setting, raw)
        if value != int(value):
            raise SettingError(setting.key, "must be a whole number")
        return int(value)
    if kind == "float":
        return _number(setting, raw)
    if kind == "text":
        text = str(raw).strip()
        if setting.key == "ai_model" and not text:
            raise SettingError(setting.key, "cannot be empty")
        if setting.key == "default_period" and text and not re.fullmatch(r"(0[1-9]|1[0-2])-20\d{2}", text):
            raise SettingError(setting.key, "must be MM-YYYY, for example 11-2026, or blank")
        if setting.key == "log_level":
            text = text.upper()
            if text not in LOG_LEVELS:
                raise SettingError(setting.key, f"must be one of {', '.join(LOG_LEVELS)}")
        return text
    if kind == "numbers":
        try:
            numbers = sorted({_number(setting, item) for item in _items(raw)})
        except ValueError as exc:
            if isinstance(exc, SettingError):
                raise
            raise SettingError(setting.key, str(exc)) from exc
        if not numbers:
            raise SettingError(setting.key, "needs at least one number")
        return numbers
    if kind == "codes":
        try:
            codes = list(dict.fromkeys(_items(raw)))
        except ValueError as exc:
            raise SettingError(setting.key, str(exc)) from exc
        bad = [code for code in codes if not re.fullmatch(r"\d{2}", code)]
        if bad:
            raise SettingError(setting.key, f"state codes are two digits: {', '.join(bad)}")
        return codes
    if kind == "pairs":
        return _pairs(setting, raw)
    if kind == "hints":
        return _hints(setting, raw)
    raise SettingError(setting.key, f"unknown kind {kind}")


# ---------- the file ----------
def _stored() -> dict[str, Any]:
    """The values saved in the file, cleaned; a value that is no longer acceptable is ignored (the default applies)."""
    path = SETTINGS_FILE
    try:
        stat = path.stat()
    except OSError:
        return {}
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    if _cache["key"] != key:
        try:
            data: object = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            data = {}
        values: dict[str, Any] = {}
        for name, raw in (_as_mapping(data) or {}).items():
            if isinstance(name, str) and name in BY_KEY:
                try:
                    values[name] = clean(BY_KEY[name], raw)
                except SettingError:
                    continue
        _cache["key"], _cache["values"] = key, values
    stored: dict[str, Any] = _cache["values"]
    return stored


def current(key: str) -> object:
    """The value of a setting now: what is saved, or the default."""
    stored = _stored()
    return stored[key] if key in stored else BY_KEY[key].default


def integer(key: str) -> int:
    return int(cast("int", current(key)))


def number(key: str) -> float:
    return float(cast("float", current(key)))


def text(key: str) -> str:
    return str(current(key))


def numbers(key: str) -> list[float]:
    return [float(value) for value in cast("list[float]", current(key))]


def codes(key: str) -> frozenset[str]:
    return frozenset(str(value) for value in cast("list[str]", current(key)))


def pairs(key: str) -> dict[str, int]:
    return {str(name): int(days) for name, days in cast("dict[str, int]", current(key)).items()}


def hints(key: str) -> list[tuple[str, str, float]]:
    return [(str(word), str(code), float(rate)) for word, code, rate in cast("list[list[str | float]]", current(key))]


def is_default(key: str) -> bool:
    return key not in _stored()


def save(values: Mapping[str, object]) -> None:
    """Save the values (by key). Everything is checked first: nothing is written if any is not acceptable. A value
    equal to its default is not stored. Raises SettingError naming the first setting that is wrong."""
    cleaned = {key: clean(BY_KEY[key], raw) for key, raw in values.items()}
    kept = dict(_stored())
    for key, value in cleaned.items():
        before = current(key)
        if value == BY_KEY[key].default:
            kept.pop(key, None)
        else:
            kept[key] = value
        if value != before:
            _audit.info("setting changed | %s=%s (was %s)", key, _brief(value), _brief(before))
    _write(kept)


def reset(keys: Iterable[str]) -> None:
    """Put the settings back to their defaults."""
    dropped = set(keys)
    for key in sorted(dropped & set(_stored())):
        _audit.info("setting reset | %s (was %s)", key, _brief(current(key)))
    _write({key: value for key, value in _stored().items() if key not in dropped})


def _brief(value: object) -> str:
    shown = str(value)
    return shown if len(shown) <= 80 else shown[:77] + "..."


def _write(values: dict[str, object]) -> None:
    path = SETTINGS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    if not values:
        path.unlink(missing_ok=True)
        return
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(values, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, path)


# ---------- the period the screens start with ----------
def default_period(today: date | None = None) -> str:
    """The period (MM-YYYY) the screens start with: the one set in Settings, or last month, which is the one a practice
    is normally working on."""
    chosen = text("default_period")
    if chosen:
        return chosen
    now = today or date.today()
    month, year = (12, now.year - 1) if now.month == 1 else (now.month - 1, now.year)
    return f"{month:02d}-{year}"
