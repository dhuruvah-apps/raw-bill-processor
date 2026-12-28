"""Tests for the typed bill records and how they read and write CSV rows."""
from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from gst_auto import models
from gst_auto.models import Amounts, Bill, LineItem, as_number, as_text, parse_items
from gst_auto.pipeline import intake
from tests.sample_clients import held_row


def test_a_bill_survives_a_trip_through_a_csv_row() -> None:
    row = held_row("INV-9", items_json=json.dumps([{"item_description": "Widget", "taxable_value": 1000, "igst": 180}]))

    bill = Bill.from_row(row)

    assert bill.amounts == Amounts(taxable_value=1000.0, igst=180.0, grand_total=1180.0)
    assert bill.items == (LineItem("Widget", taxable_value=1000.0, igst=180.0),)
    written = bill.to_row()
    assert Bill.from_row(written) == bill
    assert written["grand_total"] == "1180.00"
    assert list(bill.to_row(intake.CANONICAL_COLUMNS)) == intake.CANONICAL_COLUMNS


def test_missing_and_unreadable_cells_become_empty_or_zero() -> None:
    bill = Bill.from_row({
        "invoice_date": "NaT", "counterparty_name": float("nan"), "invoice_no": None, "taxable_value": "1,234.50",
        "cgst": "n/a", "grand_total": float("nan"),
    })

    assert (bill.invoice_date, bill.counterparty_name, bill.invoice_no) == ("", "", "")
    assert (bill.amounts.taxable_value, bill.amounts.cgst, bill.amounts.grand_total) == (1234.5, 0.0, 0.0)
    assert bill.voucher_type == "INV"
    assert as_text("  nan ") == ""
    assert as_number("") == 0.0


@pytest.mark.parametrize("cell", ["", "{not json", '"text"', "{}", "[1, 2]", None])
def test_items_that_are_not_a_list_of_objects_are_ignored(cell: object) -> None:
    assert parse_items(cell) == ()


def test_the_bill_to_row_leaves_out_what_is_never_stored() -> None:
    bill = Bill.from_row({"discount": "100", "seller_gstin": "27AAPFU0939F1ZV"})

    assert bill.discount == 100.0
    assert "discount" not in bill.to_row()
    assert bill.to_row(["seller_gstin", "no_such_column"]) == {"seller_gstin": "27AAPFU0939F1ZV", "no_such_column": ""}


PACKAGE = Path(models.__file__).parent.parent


def _python_files(folder: Path) -> list[Path]:
    return sorted(path for path in folder.rglob("*.py") if "__pycache__" not in path.parts)


def _is_dataclass(node: ast.ClassDef) -> bool:
    for decorator in node.decorator_list:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        if (isinstance(target, ast.Name) and target.id == "dataclass") or (
            isinstance(target, ast.Attribute) and target.attr == "dataclass"
        ):
            return True
    return False


def test_dataclasses_are_defined_only_in_the_models_package() -> None:
    models_folder = Path(models.__file__).parent
    misplaced = [
        f"{path.relative_to(PACKAGE)}: {node.name}"
        for path in _python_files(PACKAGE)
        if models_folder not in path.parents
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.ClassDef) and _is_dataclass(node)
    ]

    assert misplaced == [], "move these dataclasses into gst_auto/models/"


def test_models_do_not_depend_on_the_code_that_uses_them() -> None:
    forbidden = ("gst_auto.pipeline", "gst_auto.ui", "gst_auto.notify")
    imported: list[str] = []
    for path in _python_files(Path(models.__file__).parent):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module:
                imported.append(node.module)
            elif isinstance(node, ast.Import):
                imported.extend(alias.name for alias in node.names)

    assert [name for name in imported if name.startswith(forbidden)] == []
