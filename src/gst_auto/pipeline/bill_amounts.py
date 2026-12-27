"""Arithmetic and consistency rules for a bill's amounts, shared by the edit dialog and the save logic.

The rules mirror what the review and Tally export rely on: the bill total equals the taxable value plus
the taxes, and the tax is CGST + SGST within the supplier's state or IGST across states.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

from gst_auto.core.gstin import VALID_STATE_CODES
from gst_auto.models import Amounts, LineItem

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

TAX_FIELDS = ("cgst", "sgst", "igst", "cess")
AMOUNT_FIELDS = ("taxable_value", *TAX_FIELDS, "grand_total")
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


@dataclass(frozen=True, slots=True)
class TaxSplit:
    cgst: float = 0.0
    sgst: float = 0.0
    igst: float = 0.0


def amounts_from_text(values: Mapping[str, object]) -> Amounts:
    """The amounts typed into a form. Raises ValueError for text that is not a non-negative number."""
    return Amounts(**{field: parse_amount(values.get(field), field) for field in AMOUNT_FIELDS})


def parts_total(amounts: Amounts) -> float:
    """Taxable value plus all taxes: what the bill total should equal."""
    return round(amounts.taxable_value + amounts.cgst + amounts.sgst + amounts.igst + amounts.cess, 2)


def total_gap(amounts: Amounts) -> float:
    """How far the stated total is from taxable value + taxes (positive when the total is too high)."""
    return round(amounts.grand_total - parts_total(amounts), 2)


def total_matches(amounts: Amounts) -> bool:
    return abs(total_gap(amounts)) <= TOTAL_TOLERANCE


def origin_state(direction: str, client_gstin: str, counterparty_gstin: str) -> str:
    """State the supply comes from: the client's for sales, the supplier's for purchases."""
    client_state = client_gstin.strip()[:2]
    supplier_state = counterparty_gstin.strip()[:2]
    return client_state if direction == "SALES" else (supplier_state or client_state)


def is_inter_state(place_of_supply: str, origin: str) -> bool:
    return place_of_supply.strip().zfill(2) != origin


def tax_split_errors(amounts: Amounts, place_of_supply: str, origin: str) -> list[str]:
    """Problems with the CGST/SGST/IGST split for the place of supply. Empty when there is no tax."""
    place = place_of_supply.strip().zfill(2)
    cgst, sgst, igst = amounts.cgst, amounts.sgst, amounts.igst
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


def item_tax(taxable: float, rate: float, *, inter_state: bool) -> TaxSplit:
    """The GST on one line item, split for the kind of supply."""
    tax = taxable * rate / 100
    if inter_state:
        return TaxSplit(igst=round(tax, 2))
    half = round(tax / 2, 2)
    return TaxSplit(cgst=half, sgst=half)


def amounts_from_items(items: Iterable[LineItem], *, inter_state: bool, cess: float = 0.0) -> Amounts:
    """Taxable value, taxes and total worked out from line items and their GST rates."""
    taxable = cgst = sgst = igst = 0.0
    for item in items:
        taxable += item.taxable_value
        split = item_tax(item.taxable_value, item.tax_rate, inter_state=inter_state)
        cgst, sgst, igst = cgst + split.cgst, sgst + split.sgst, igst + split.igst
    taxable, cgst, sgst, igst = (round(value, 2) for value in (taxable, cgst, sgst, igst))
    return Amounts(
        taxable_value=taxable, cgst=cgst, sgst=sgst, igst=igst, cess=cess,
        grand_total=round(taxable + cgst + sgst + igst + cess, 2),
    )


def clean_hsn(value: object, label: str = "HSN/SAC") -> str:
    digits = "".join(ch for ch in str(value or "") if ch.isalnum()).strip()
    if digits and (not digits.isdigit() or len(digits) not in HSN_LENGTHS):
        raise ValueError(f"{label} must be 4, 6 or 8 digits.")
    return digits


def parse_item(raw: Mapping[str, object]) -> LineItem:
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
    return LineItem(
        item_description=description,
        hsn_sac=clean_hsn(raw.get("hsn_sac"), f"HSN/SAC of '{description}'"),
        quantity=quantity,
        unit=str(raw.get("unit") or "").strip(),
        rate=rate,
        taxable_value=taxable,
        tax_rate=tax_rate,
    )
