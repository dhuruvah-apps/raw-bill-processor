"""Arithmetic and consistency rules for a bill's amounts, shared by the edit dialog and the save logic.

The rules mirror what the review and Tally export rely on: the bill total equals the taxable value plus
the taxes, and the tax is CGST + SGST within the supplier's state or IGST across states.
"""
from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from gst_auto.core.gstin import VALID_STATE_CODES

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

TAX_FIELDS = ("cgst", "sgst", "igst", "cess")
AMOUNT_FIELDS = ("taxable_value", *TAX_FIELDS, "grand_total")
ITEM_TEXT_FIELDS = ("item_description", "hsn_sac", "unit")
ITEM_NUMBER_FIELDS = ("quantity", "rate", "taxable_value", "tax_rate")
HSN_LENGTHS = {4, 6, 8}
TOTAL_TOLERANCE = 1.5  # rounding allowance between the total and its parts (same as intake)
SPLIT_TOLERANCE = 0.5  # CGST and SGST must be equal to within this
TAX_EPSILON = 0.01


def parse_amount(value: object, label: str) -> float:
    """A non-negative number from user input; blank means zero."""
    text = str(value if value is not None else "").replace(",", "").strip()
    if not text:
        return 0.0
    try:
        number = float(text)
    except ValueError:
        raise ValueError(f"{label} must be a number.") from None
    if not math.isfinite(number):
        raise ValueError(f"{label} must be a number.")
    if number < 0:
        raise ValueError(f"{label} cannot be negative.")
    return round(number, 2)


def money(value: float) -> str:
    return f"{value:.2f}"


def parts_total(record: Mapping[str, object]) -> float:
    """Taxable value plus all taxes: what the bill total should equal."""
    return round(
        sum(parse_amount(record.get(field), field) for field in ("taxable_value", *TAX_FIELDS)), 2
    )


def total_gap(record: Mapping[str, object]) -> float:
    """How far the stated total is from taxable value + taxes (positive when the total is too high)."""
    return round(parse_amount(record.get("grand_total"), "grand_total") - parts_total(record), 2)


def total_matches(record: Mapping[str, object]) -> bool:
    return abs(total_gap(record)) <= TOTAL_TOLERANCE


def origin_state(direction: str, client_gstin: str, counterparty_gstin: str) -> str:
    """State the supply comes from: the client's for sales, the supplier's for purchases."""
    client_state = client_gstin.strip()[:2]
    supplier_state = counterparty_gstin.strip()[:2]
    return client_state if direction == "SALES" else (supplier_state or client_state)


def is_inter_state(place_of_supply: str, origin: str) -> bool:
    return place_of_supply.strip().zfill(2) != origin


def tax_split_errors(record: Mapping[str, object], origin: str) -> list[str]:
    """Problems with the CGST/SGST/IGST split for the place of supply. Empty when there is no tax."""
    place = str(record.get("pos_state_code") or "").strip().zfill(2)
    cgst, sgst, igst = (parse_amount(record.get(field), field) for field in ("cgst", "sgst", "igst"))
    if cgst + sgst + igst <= TAX_EPSILON:
        return []
    if place not in VALID_STATE_CODES:
        return [f"The place of supply '{place}' is not a valid state code."]

    errors: list[str] = []
    if origin == place:
        where = f"within state {place}"
        if igst > TAX_EPSILON:
            errors.append(f"The supply is {where}, so the tax must be CGST + SGST, not IGST.")
        if cgst <= 0 or sgst <= 0:
            errors.append(f"The supply is {where}, so both CGST and SGST are needed.")
        elif abs(cgst - sgst) > SPLIT_TOLERANCE:
            errors.append(f"CGST ({cgst:.2f}) and SGST ({sgst:.2f}) must be equal.")
    else:
        where = f"from state {origin} to state {place}"
        if cgst > TAX_EPSILON or sgst > TAX_EPSILON:
            errors.append(f"The supply is {where}, so the tax must be IGST, not CGST/SGST.")
        if igst <= 0:
            errors.append(f"The supply is {where}, so IGST is needed.")
    return errors


def item_tax(taxable: float, rate: float, *, inter_state: bool) -> dict[str, float]:
    """The GST on one line item, split for the kind of supply."""
    tax = taxable * rate / 100
    if inter_state:
        return {"cgst": 0.0, "sgst": 0.0, "igst": round(tax, 2)}
    half = round(tax / 2, 2)
    return {"cgst": half, "sgst": half, "igst": 0.0}


def amounts_from_items(items: Iterable[Mapping[str, Any]], *, inter_state: bool, cess: float = 0.0) -> dict[str, str]:
    """Taxable value, taxes and total worked out from line items and their GST rates."""
    taxable = 0.0
    taxes = {"cgst": 0.0, "sgst": 0.0, "igst": 0.0}
    for item in items:
        line_taxable = parse_amount(item.get("taxable_value"), "Taxable value")
        taxable += line_taxable
        for name, value in item_tax(line_taxable, parse_amount(item.get("tax_rate"), "GST rate"), inter_state=inter_state).items():
            taxes[name] += value
    taxable = round(taxable, 2)
    taxes = {name: round(value, 2) for name, value in taxes.items()}
    return {
        "taxable_value": money(taxable),
        **{name: money(value) for name, value in taxes.items()},
        "cess": money(cess),
        "grand_total": money(round(taxable + sum(taxes.values()) + cess, 2)),
    }


def clean_hsn(value: object, label: str = "HSN/SAC") -> str:
    digits = "".join(ch for ch in str(value or "") if ch.isalnum()).strip()
    if digits and (not digits.isdigit() or len(digits) not in HSN_LENGTHS):
        raise ValueError(f"{label} must be 4, 6 or 8 digits.")
    return digits


def clean_item(raw: Mapping[str, object]) -> dict[str, Any]:
    """Validate one line item from the edit form. The taxable value defaults to quantity x rate."""
    description = str(raw.get("item_description") or "").strip()
    if not description:
        raise ValueError("Every line item needs a description.")

    quantity = parse_amount(raw.get("quantity"), f"Quantity of '{description}'")
    rate = parse_amount(raw.get("rate"), f"Rate of '{description}'")
    taxable = parse_amount(raw.get("taxable_value"), f"Taxable value of '{description}'")
    tax_rate = parse_amount(raw.get("tax_rate"), f"GST rate of '{description}'")
    if taxable <= 0 and quantity * rate > 0:
        taxable = round(quantity * rate, 2)
    if taxable <= 0:
        raise ValueError(f"The line item '{description}' needs a taxable value (or a quantity and a rate).")
    if tax_rate > 100:
        raise ValueError(f"GST rate of '{description}' cannot be more than 100%.")
    return {
        "item_description": description,
        "hsn_sac": clean_hsn(raw.get("hsn_sac"), f"HSN/SAC of '{description}'"),
        "quantity": quantity,
        "unit": str(raw.get("unit") or "").strip(),
        "rate": rate,
        "taxable_value": taxable,
        "tax_rate": tax_rate,
    }
