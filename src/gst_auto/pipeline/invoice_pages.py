"""Turn what the model returns for each page into one record per invoice.

A scanned PDF or TIFF is read page by page, but invoices do not respect page boundaries: one invoice can
run over several pages, and one page can hold several bills. The model reports every invoice it sees on a
page; this module then joins the pages of a split invoice back into a single record.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from collections.abc import Iterable

# Figures that appear at the end of an invoice, so the last page that shows them wins.
TOTAL_FIELDS = ("taxable_value", "discount", "cgst", "sgst", "igst", "cess", "grand_total")
# Page flags that are bookkeeping for merging, not invoice data.
PAGE_FLAGS = ("is_continuation",)


def is_blank(value: object) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    return isinstance(value, float) and value != value  # NaN


def _text(value: object) -> str:
    return "" if is_blank(value) else str(value).strip().upper()


def _is_true(value: object) -> bool:
    return value is True or str(value).strip().lower() in {"true", "1", "yes"}


def as_invoice_list(data: object) -> list[dict[str, Any]]:
    """Normalise a model response to a list of invoice dicts.

    Accepts the current shape (``{"invoices": [...]}``), a bare list, and the older single-invoice dict.
    """
    if isinstance(data, list):
        items = cast("list[object]", data)
    elif isinstance(data, dict):
        record = cast("dict[str, object]", data)
        listed = record.get("invoices")
        if isinstance(listed, list):
            items = cast("list[object]", listed)
        else:
            items = [record] if record else []
    else:
        items = []
    return [dict(cast("dict[str, Any]", item)) for item in items if isinstance(item, dict)]


def _continues_previous(invoice: dict[str, Any], previous: dict[str, Any]) -> bool:
    """True when `invoice` (first on its page) is the next page of the `previous` invoice."""
    if _is_true(invoice.get("is_continuation")):
        return True

    # Pages that repeat the letterhead and invoice number are not always flagged by the model. Join them
    # only when nothing contradicts it, because unrelated bills can both be numbered "1".
    number = _text(invoice.get("invoice_no"))
    if not number or number != _text(previous.get("invoice_no")):
        return False
    for key in ("invoice_date", "seller_gstin", "buyer_gstin"):
        now, before = _text(invoice.get(key)), _text(previous.get(key))
        if now and before and now != before:
            return False
    return True


def merge_invoices(first: dict[str, Any], later: dict[str, Any]) -> dict[str, Any]:
    """Combine two pages of one invoice: items are joined, headers come from the first page that has them,
    and totals come from the last page that shows them."""
    merged = dict(first)
    merged["items"] = [*(first.get("items") or []), *(later.get("items") or [])]
    for key, value in later.items():
        if key == "items" or key in PAGE_FLAGS:
            continue
        if key == "place_of_supply_printed":
            merged[key] = _is_true(merged.get(key)) or _is_true(value)
        elif key in TOTAL_FIELDS:
            if not is_blank(value):
                merged[key] = value
        elif is_blank(merged.get(key)) and not is_blank(value):
            merged[key] = value
    return merged


def merge_pages(pages: Iterable[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """One record per invoice, in document order, from the invoices found on each page."""
    merged: list[dict[str, Any]] = []
    for page in pages:
        for index, invoice in enumerate(page):
            # Only the first invoice on a page can be the tail of the invoice before it.
            if index == 0 and merged and _continues_previous(invoice, merged[-1]):
                merged[-1] = merge_invoices(merged[-1], invoice)
            else:
                merged.append(dict(invoice))
    for invoice in merged:
        for flag in PAGE_FLAGS:
            invoice.pop(flag, None)
    return merged
