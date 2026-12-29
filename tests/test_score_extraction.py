"""Tests for the extraction scoring tool (no network: the extraction is replaced by a fake)."""
from __future__ import annotations

import csv
from typing import TYPE_CHECKING

import pandas as pd
import pytest

from gst_auto.devtools import score_extraction as scoring

if TYPE_CHECKING:
    from pathlib import Path

    from gst_auto.models import ScoreReport

Row = dict[str, str | float]
SELLER = "27AAPFU0939F1ZV"
BUYER = "33AABCT1234D1Z1"


def read_bill(**overrides: str | float) -> Row:
    bill: Row = {
        "invoice_no": "INV-1", "invoice_date": "2026-11-07", "seller_gstin": SELLER, "buyer_gstin": BUYER,
        "taxable_value": 1000.0, "cgst": 0.0, "sgst": 0.0, "igst": 180.0, "grand_total": 1180.0,
    }
    bill.update(overrides)
    return bill


def answer_sheet(folder: Path, *rows: dict[str, str]) -> Path:
    path = folder / scoring.ANSWERS_NAME
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list[str](scoring.ANSWER_COLUMNS))
        writer.writeheader()
        writer.writerows(rows)
    return path


def answer(file: str = "a.pdf", **values: str) -> dict[str, str]:
    full = {
        "invoice_no": "INV-1", "invoice_date": "2026-11-07", "seller_gstin": SELLER, "buyer_gstin": BUYER,
        "taxable_value": "1000", "cgst": "0", "sgst": "0", "igst": "180", "grand_total": "1180",
    }
    full.update(values)
    return {"file": file, **full}


class FakeExtraction:
    """Stands in for the Gemini extraction: a frame (or an error) per file name."""

    def __init__(self, folder: Path, **per_file: list[Row] | Exception) -> None:
        self.per_file = per_file
        for name in per_file:
            (folder / name).write_bytes(b"x")

    def __call__(self, path: Path) -> pd.DataFrame:
        result = self.per_file[path.name]
        if isinstance(result, Exception):
            raise result
        return pd.DataFrame(result)


def score(folder: Path, sheet: Path, extraction: FakeExtraction) -> ScoreReport:
    return scoring.score_folder(folder, scoring.load_expected(sheet), extraction)


def test_a_bill_read_exactly_needs_no_correction(tmp_path: Path) -> None:
    sheet = answer_sheet(tmp_path, answer())

    report = score(tmp_path, sheet, FakeExtraction(tmp_path, **{"a.pdf": [read_bill()]}))

    assert [bill.all_correct for bill in report.bills] == [True]
    assert "Bills with no correction:   1/1  (100.0%)" in scoring.format_summary(report)


def test_wrong_fields_are_named_with_what_was_expected_and_read(tmp_path: Path) -> None:
    sheet = answer_sheet(tmp_path, answer(invoice_date="07-11-2026"))  # dates may be typed either way round
    extraction = FakeExtraction(tmp_path, **{"a.pdf": [read_bill(igst=0.0, cgst=90.0, grand_total=1180.4, buyer_gstin=BUYER.lower())]})

    report = score(tmp_path, sheet, extraction)

    wrong = {result.name: (result.expected, result.got) for result in report.bills[0].fields if not result.correct}
    assert wrong == {"cgst": ("0", "90.00"), "igst": ("180", "0.00")}  # 0.40 off on the total and a lower-case GSTIN are fine
    assert not report.bills[0].all_correct


def test_amounts_more_than_a_rupee_half_out_are_wrong(tmp_path: Path) -> None:
    sheet = answer_sheet(tmp_path, answer())

    report = score(tmp_path, sheet, FakeExtraction(tmp_path, **{"a.pdf": [read_bill(grand_total=1180.6)]}))

    assert [result.name for result in report.bills[0].fields if not result.correct] == ["grand_total"]


def test_a_misread_invoice_number_is_a_wrong_field_not_a_missing_bill(tmp_path: Path) -> None:
    sheet = answer_sheet(tmp_path, answer())

    report = score(tmp_path, sheet, FakeExtraction(tmp_path, **{"a.pdf": [read_bill(invoice_no="INV-7")]}))

    assert report.bills[0].found
    assert [(r.name, r.got) for r in report.bills[0].fields if not r.correct] == [("invoice_no", "INV-7")]
    assert report.unexpected == []


def test_bills_in_one_file_are_paired_by_invoice_number_whatever_their_order(tmp_path: Path) -> None:
    sheet = answer_sheet(tmp_path, answer(invoice_no="A-1", grand_total="100", taxable_value="100", igst="0"),
                         answer(invoice_no="B-2", grand_total="200", taxable_value="200", igst="0"))
    read = [
        read_bill(invoice_no="b 2", taxable_value=200.0, igst=0.0, grand_total=200.0),
        read_bill(invoice_no="A-1", taxable_value=100.0, igst=0.0, grand_total=100.0),
    ]

    report = score(tmp_path, sheet, FakeExtraction(tmp_path, **{"a.pdf": read}))

    assert [bill.all_correct for bill in report.bills] == [True, True]


def test_unreadable_files_missing_bills_and_extra_bills_are_reported(tmp_path: Path) -> None:
    sheet = answer_sheet(
        tmp_path, answer("broken.pdf"), answer("one.pdf"), answer("two.pdf", invoice_no="X-1"),
    )
    files: dict[str, list[Row] | Exception] = {
        "broken.pdf": RuntimeError("quota exceeded"),
        "one.pdf": [],
        "two.pdf": [read_bill(invoice_no="X-1"), read_bill(invoice_no="X-2")],
    }
    extraction = FakeExtraction(tmp_path, **files)

    report = score(tmp_path, sheet, extraction)

    assert [(bill.file, bill.found, bill.error) for bill in report.bills] == [
        ("broken.pdf", False, "quota exceeded"), ("one.pdf", False, ""), ("two.pdf", True, "")]
    assert report.unexpected == [("two.pdf", "X-2")]
    summary = scoring.format_summary(report)
    assert "Bills found:                1/3" in summary
    assert "broken.pdf #INV-1  quota exceeded" in summary
    assert "Read but not in the answers (1)" in summary


def test_blank_answers_are_not_scored(tmp_path: Path) -> None:
    sheet = answer_sheet(tmp_path, {"file": "a.pdf", "invoice_no": "INV-1", "grand_total": "1180"})

    report = score(tmp_path, sheet, FakeExtraction(tmp_path, **{"a.pdf": [read_bill(buyer_gstin="WRONG")]}))

    assert [result.name for result in report.bills[0].fields] == ["invoice_no", "grand_total"]
    assert report.bills[0].all_correct


def test_the_report_file_lists_every_problem(tmp_path: Path) -> None:
    sheet = answer_sheet(tmp_path, answer(), answer("gone.pdf"))
    extraction = FakeExtraction(tmp_path, **{"a.pdf": [read_bill(igst=90.0)], "gone.pdf": []})
    report = score(tmp_path, sheet, extraction)

    target = tmp_path / "report.csv"
    scoring.write_report(report, target)

    rows = list(csv.reader(target.open(encoding="utf-8")))
    assert rows[0] == ["file", "invoice_no", "field", "expected", "read", "problem"]
    assert rows[1:] == [["a.pdf", "INV-1", "igst", "180", "90.00", "wrong"], ["gone.pdf", "INV-1", "", "", "", "not found"]]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"igst": "about 180"}, "row 2: igst 'about 180' is not a number"),
        ({"invoice_date": "someday"}, "row 2: invoice_date is not a date"),
    ],
)
def test_an_answer_that_cannot_be_scored_names_its_row(tmp_path: Path, change: dict[str, str], message: str) -> None:
    sheet = answer_sheet(tmp_path, answer(**change))

    with pytest.raises(ValueError, match=message):
        scoring.load_expected(sheet)


def test_unknown_columns_and_files_that_are_not_there_are_refused(tmp_path: Path) -> None:
    sheet = tmp_path / "expected.csv"
    sheet.write_text("file,colour\na.pdf,red\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unknown: colour"):
        scoring.load_expected(sheet)

    answer_sheet(tmp_path, answer("nowhere.pdf"))
    with pytest.raises(ValueError, match=r"nowhere\.pdf"):
        scoring.score_folder(tmp_path, scoring.load_expected(tmp_path / "expected.csv"), lambda _p: pd.DataFrame())


def test_an_answer_file_saved_by_excel_in_cp1252_is_read(tmp_path: Path) -> None:
    sheet = tmp_path / "expected.csv"
    sheet.write_bytes("file,invoice_no\nbill.pdf,Caf\xe9-1\n".encode("cp1252"))

    assert [bill.invoice_no for bill in scoring.load_expected(sheet)] == ["Café-1"]


def test_the_template_lists_the_bills_and_never_overwrites(tmp_path: Path) -> None:
    (tmp_path / "b.PDF").write_bytes(b"x")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "a.jpg").write_bytes(b"x")
    (tmp_path / "notes.txt").write_text("not a bill", encoding="utf-8")
    template = tmp_path / scoring.ANSWERS_NAME

    assert scoring.write_template(tmp_path, template) == 2

    rows = list(csv.DictReader(template.open(encoding="utf-8-sig")))
    assert [row["file"] for row in rows] == ["b.PDF", "sub/a.jpg"]
    assert set(rows[0]) == set(scoring.ANSWER_COLUMNS)
    with pytest.raises(ValueError, match="already exists"):
        scoring.write_template(tmp_path, template)


def test_the_command_explains_what_is_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(scoring.API_KEY, raising=False)
    monkeypatch.setattr(scoring, "load_secrets_if_available", list)  # never read a real .env or call the API

    assert scoring.main([str(tmp_path)]) == 2
    assert "Run with --template" in capsys.readouterr().err

    (tmp_path / "a.pdf").write_bytes(b"x")
    assert scoring.main([str(tmp_path), "--template"]) == 0
    assert scoring.main([str(tmp_path)]) == 2
    assert f"{scoring.API_KEY} is not set" in capsys.readouterr().err
