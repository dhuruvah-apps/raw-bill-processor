"""Typed records for a bill, its amounts and line items, and a bill held back for review.

The processed bills and held bills live in CSV files (every cell is text), and intake builds them with
pandas. These classes are the typed view the review, edit and exception code works with: ``Bill.from_row``
reads a CSV row (or a pandas row) and ``Bill.to_row`` writes it back, so the files and the intake stay as
they are. Records are immutable; a correction makes a new record with ``dataclasses.replace``.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path

NAN_LIKE = {"nan", "nat", "none", "null", "<na>"}


def as_text(value: object) -> str:
    """A cell as clean text: missing values (None, NaN, NaT, "nan") become empty."""
    if value is None or (isinstance(value, float) and value != value):
        return ""
    text = str(value).strip()
    return "" if text.lower() in NAN_LIKE else text


def as_number(value: object) -> float:
    """A cell as a number: blank, missing or unreadable values are zero."""
    try:
        number = float(as_text(value).replace(",", "") or 0)
    except ValueError:
        return 0.0
    return 0.0 if number != number else number


def _money(value: float) -> str:
    return f"{value:.2f}"


@dataclass(frozen=True, slots=True)
class LineItem:
    """One line of a bill. The field names are the keys stored in the bill's ``items_json``."""

    item_description: str
    hsn_sac: str = ""
    quantity: float = 0.0
    unit: str = ""
    rate: float = 0.0
    taxable_value: float = 0.0
    tax_rate: float = 0.0
    cgst: float = 0.0
    sgst: float = 0.0
    igst: float = 0.0
    cess: float = 0.0

    @classmethod
    def from_dict(cls, raw: Mapping[str, object]) -> LineItem:
        """Read a stored item. Missing or unreadable values become empty or zero."""
        return cls(
            item_description=as_text(raw.get("item_description")),
            hsn_sac=as_text(raw.get("hsn_sac")),
            quantity=as_number(raw.get("quantity")),
            unit=as_text(raw.get("unit")),
            rate=as_number(raw.get("rate")),
            taxable_value=as_number(raw.get("taxable_value")),
            tax_rate=as_number(raw.get("tax_rate")),
            cgst=as_number(raw.get("cgst")),
            sgst=as_number(raw.get("sgst")),
            igst=as_number(raw.get("igst")),
            cess=as_number(raw.get("cess")),
        )

    def to_dict(self) -> dict[str, str | float]:
        return {
            "item_description": self.item_description, "hsn_sac": self.hsn_sac, "quantity": self.quantity,
            "unit": self.unit, "rate": self.rate, "taxable_value": self.taxable_value,
            "tax_rate": self.tax_rate, "cgst": self.cgst, "sgst": self.sgst, "igst": self.igst,
            "cess": self.cess,
        }


def parse_items(value: object) -> tuple[LineItem, ...]:
    """The line items in an ``items_json`` cell; empty when it is blank or not a list of items."""
    try:
        data = cast("object", json.loads(as_text(value) or "[]"))
    except json.JSONDecodeError:
        return ()
    if not isinstance(data, list):
        return ()
    entries = cast("list[object]", data)
    return tuple(LineItem.from_dict(cast("dict[str, object]", entry)) for entry in entries if isinstance(entry, dict))


@dataclass(frozen=True, slots=True)
class Amounts:
    """The money on a bill: taxable value, taxes and the total printed on it."""

    taxable_value: float = 0.0
    cgst: float = 0.0
    sgst: float = 0.0
    igst: float = 0.0
    cess: float = 0.0
    grand_total: float = 0.0


@dataclass(frozen=True, slots=True)
class Bill:
    """A bill as stored in ``canonical_ready.csv``, plus the parties printed on it (kept with held bills)."""

    record_hash: str = ""
    client_gstin: str = ""
    return_period: str = ""
    supply_direction: str = ""
    voucher_type: str = "INV"
    invoice_no: str = ""
    invoice_date: str = ""
    counterparty_gstin: str = ""
    counterparty_name: str = ""
    pos_state_code: str = ""
    hsn_sac: str = ""
    amounts: Amounts = field(default_factory=Amounts)
    items: tuple[LineItem, ...] = ()
    source_file: str = ""
    review_notes: str = ""
    seller_gstin: str = ""
    buyer_gstin: str = ""
    seller_name: str = ""
    buyer_name: str = ""
    discount: float = 0.0  # printed discount; only known while a bill is being read, never stored
    original_invoice_no: str = ""  # a credit or debit note: the invoice it corrects, as printed on the note
    original_invoice_date: str = ""
    against_b2cl: str = ""  # a note to an unregistered buyer: "Y" when the original was a B2CL invoice, "N" when not, "" unknown
    guessed_items: str = ""  # items whose GST rate or HSN/SAC was taken from their name; only known while a bill is read

    @classmethod
    def from_row(cls, row: Mapping[str, object]) -> Bill:
        """Read a CSV or pandas row. Columns that are not there are left empty."""
        def text(name: str) -> str:
            return as_text(row.get(name))

        return cls(
            record_hash=text("record_hash"), client_gstin=text("client_gstin"), return_period=text("return_period"),
            supply_direction=text("supply_direction"), voucher_type=text("voucher_type") or "INV",
            invoice_no=text("invoice_no"), invoice_date=text("invoice_date"),
            counterparty_gstin=text("counterparty_gstin"), counterparty_name=text("counterparty_name"),
            pos_state_code=text("pos_state_code"), hsn_sac=text("hsn_sac"),
            amounts=Amounts(
                taxable_value=as_number(row.get("taxable_value")), cgst=as_number(row.get("cgst")),
                sgst=as_number(row.get("sgst")), igst=as_number(row.get("igst")),
                cess=as_number(row.get("cess")), grand_total=as_number(row.get("grand_total")),
            ),
            items=parse_items(row.get("items_json")), source_file=text("source_file"),
            review_notes=text("review_notes"), seller_gstin=text("seller_gstin"),
            buyer_gstin=text("buyer_gstin"), seller_name=text("seller_name"), buyer_name=text("buyer_name"),
            discount=as_number(row.get("discount")), original_invoice_no=text("original_invoice_no"),
            original_invoice_date=text("original_invoice_date"), against_b2cl=text("against_b2cl").upper(),
            guessed_items=text("guessed_items"),
        )

    def to_row(self, columns: Iterable[str] | None = None) -> dict[str, str]:
        """The bill as CSV cells: every column, or just `columns` (unknown names come out empty)."""
        a = self.amounts
        row = {
            "record_hash": self.record_hash, "client_gstin": self.client_gstin,
            "return_period": self.return_period, "supply_direction": self.supply_direction,
            "voucher_type": self.voucher_type, "invoice_no": self.invoice_no, "invoice_date": self.invoice_date,
            "counterparty_gstin": self.counterparty_gstin, "counterparty_name": self.counterparty_name,
            "pos_state_code": self.pos_state_code, "hsn_sac": self.hsn_sac,
            "taxable_value": _money(a.taxable_value), "cgst": _money(a.cgst), "sgst": _money(a.sgst),
            "igst": _money(a.igst), "cess": _money(a.cess), "grand_total": _money(a.grand_total),
            "items_json": json.dumps([item.to_dict() for item in self.items], ensure_ascii=False),
            "source_file": self.source_file, "review_notes": self.review_notes,
            "seller_gstin": self.seller_gstin, "buyer_gstin": self.buyer_gstin,
            "seller_name": self.seller_name, "buyer_name": self.buyer_name,
            "original_invoice_no": self.original_invoice_no, "original_invoice_date": self.original_invoice_date,
            "against_b2cl": self.against_b2cl,
        }
        return row if columns is None else {column: row.get(column, "") for column in columns}


@dataclass(frozen=True, slots=True)
class HeldBill:
    """A bill held back in a client's ``03_Exceptions`` folder, with where it is and why it was held."""

    bill: Bill
    exception_reason: str  # the ``; ``-separated reason codes recorded at intake
    reason_text: str  # the same in plain language
    client_code: str
    period_dir: Path

    @property
    def record_hash(self) -> str:
        return self.bill.record_hash


@dataclass(frozen=True, slots=True)
class TaxSplit:
    cgst: float = 0.0
    sgst: float = 0.0
    igst: float = 0.0


@dataclass(frozen=True, slots=True)
class PreparedEdit:
    """A validated correction, ready to be written."""

    updated: Bill  # the whole bill after the change, with its new record_hash
    cleaned: dict[str, str]  # only the fields that changed, in their stored form
    items: tuple[LineItem, ...] | None  # the new line items, or None when they are unchanged
    money_changed: bool  # amounts, place of supply or items changed, so the consistency rules were applied
    new_hash: str


@dataclass(frozen=True, slots=True)
class MoveResult:
    record_hash: str
    target_code: str
    released: bool  # True: in the target client's review queue. False: held there for another reason
    reasons: list[str] = field(default_factory=list[str])
