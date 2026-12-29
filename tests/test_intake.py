"""Tests for gst_auto.pipeline.intake: pure helpers and process_single_file on a temp workspace."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

import numpy as np
import pandas as pd
import pymupdf
import pytest
from PIL import Image

from gst_auto.pipeline import intake

if TYPE_CHECKING:
    from tests.sample_clients import Workspace

CLIENT_GSTIN = "33AABCT1234D1Z1"
VENDOR_GSTIN = "27AAPFU0939F1ZV"
OTHER_VENDOR_GSTIN = "29AAACB1234C1Z5"


@pytest.fixture(autouse=True)
def no_gemini(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: object, **kwargs: object) -> NoReturn:
        raise AssertionError("Gemini must not be called in these tests")

    monkeypatch.setattr(intake, "call_gemini_with_retry", forbidden)


def make_row(**overrides: str | float) -> pd.Series[Any]:
    row = {
        "supply_direction": "SALES", "invoice_no": "INV-1", "invoice_date": "2026-11-05",
        "counterparty_gstin": VENDOR_GSTIN, "taxable_value": 1000.0, "cgst": 90.0, "sgst": 90.0,
        "igst": 0.0, "cess": 0.0, "grand_total": 1180.0,
    }
    row.update(overrides)
    return pd.Series(row)


# ---------- make_hash ----------
def test_make_hash_is_deterministic_16_hex() -> None:
    h1 = intake.make_hash(CLIENT_GSTIN, "SALES", VENDOR_GSTIN, "INV-1", "11-2026")
    h2 = intake.make_hash(CLIENT_GSTIN, "SALES", VENDOR_GSTIN, "INV-1", "11-2026")
    assert h1 == h2
    assert re.fullmatch(r"[0-9a-f]{16}", h1)


def test_make_hash_normalises_invoice_number() -> None:
    base = intake.make_hash(CLIENT_GSTIN, "SALES", VENDOR_GSTIN, "INV-001", "11-2026")
    assert intake.make_hash(CLIENT_GSTIN, "SALES", VENDOR_GSTIN, "inv/001", "11-2026") == base
    assert intake.make_hash(CLIENT_GSTIN, "SALES", VENDOR_GSTIN, " INV 001 ", "11-2026") == base


@pytest.mark.parametrize("args", [
    (CLIENT_GSTIN, "PURCHASE", VENDOR_GSTIN, "INV-1", "11-2026"),
    (CLIENT_GSTIN, "SALES", OTHER_VENDOR_GSTIN, "INV-1", "11-2026"),
    (CLIENT_GSTIN, "SALES", VENDOR_GSTIN, "INV-2", "11-2026"),
    (CLIENT_GSTIN, "SALES", VENDOR_GSTIN, "INV-1", "12-2026"),
    (OTHER_VENDOR_GSTIN, "SALES", VENDOR_GSTIN, "INV-1", "11-2026"),
])
def test_make_hash_changes_with_any_key_part(args: tuple[str, str, str, str, str]) -> None:
    base = intake.make_hash(CLIENT_GSTIN, "SALES", VENDOR_GSTIN, "INV-1", "11-2026")
    assert intake.make_hash(*args) != base


# ---------- validate_row ----------
def test_validate_row_accepts_clean_row() -> None:
    assert intake.validate_row(make_row()) == ""


@pytest.mark.parametrize("overrides, expected", [
    ({"supply_direction": "UNKNOWN"}, "AMBIGUOUS_SUPPLY_DIRECTION"),
    ({"invoice_no": "  "}, "MISSING_INVOICE_NO"),
    ({"invoice_no": "nan"}, "MISSING_INVOICE_NO"),
    ({"invoice_date": np.nan}, "INVALID_DATE"),
    ({"invoice_date": "NaT"}, "INVALID_DATE"),
    ({"taxable_value": 0.0, "grand_total": 180.0}, "ZERO_OR_NEGATIVE_TAXABLE"),
    ({"counterparty_gstin": "BADGSTIN"}, "INVALID_GSTIN_FORMAT"),
    ({"grand_total": 2000.0}, "MATH_MISMATCH(calc=1180.00,doc=2000.00)"),
])
def test_validate_row_reasons(overrides: dict[str, Any], expected: str) -> None:
    assert expected in intake.validate_row(make_row(**overrides)).split("; ")


def test_validate_row_allows_blank_counterparty_and_small_rounding() -> None:
    row = make_row(counterparty_gstin="", grand_total=1181.0)
    assert intake.validate_row(row) == ""
    assert intake.validate_row(make_row(counterparty_gstin=np.nan)) == ""
    assert intake.validate_row(make_row(counterparty_gstin="nan")) == ""


def test_validate_row_skips_math_check_when_total_missing() -> None:
    assert intake.validate_row(make_row(grand_total=0.0)) == ""


def test_validate_row_joins_multiple_reasons() -> None:
    reasons = intake.validate_row(make_row(supply_direction="UNKNOWN", invoice_no="")).split("; ")
    assert reasons == ["AMBIGUOUS_SUPPLY_DIRECTION", "MISSING_INVOICE_NO"]


# ---------- classify_direction_and_counterparty ----------
def classify(hint: str = "", **fields: object) -> tuple[str, str]:
    return intake.classify_direction_and_counterparty(pd.Series({"client_gstin": CLIENT_GSTIN, **fields}), hint)


@pytest.mark.parametrize("word", ["sale", "SALES", "Outward"])
def test_classify_explicit_sales_direction(word: str) -> None:
    assert classify(supply_direction=word, counterparty_gstin=VENDOR_GSTIN) == ("SALES", VENDOR_GSTIN)


@pytest.mark.parametrize("word", ["purchase", "Purchases", "INWARD"])
def test_classify_explicit_purchase_direction_falls_back_to_seller(word: str) -> None:
    assert classify(supply_direction=word, seller_gstin=VENDOR_GSTIN) == ("PURCHASE", VENDOR_GSTIN)


def test_classify_from_seller_and_buyer_gstins() -> None:
    assert classify(seller_gstin=CLIENT_GSTIN, buyer_gstin=VENDOR_GSTIN) == ("SALES", VENDOR_GSTIN)
    assert classify(seller_gstin=VENDOR_GSTIN, buyer_gstin=CLIENT_GSTIN) == ("PURCHASE", VENDOR_GSTIN)


def test_classify_uses_file_hint_then_unknown() -> None:
    assert classify("SALES", counterparty_gstin=VENDOR_GSTIN) == ("SALES", VENDOR_GSTIN)
    assert classify("PURCHASE", counterparty_gstin=VENDOR_GSTIN) == ("PURCHASE", VENDOR_GSTIN)
    assert classify("", counterparty_gstin=VENDOR_GSTIN) == ("UNKNOWN", VENDOR_GSTIN)


def test_classify_treats_nan_gstins_as_blank() -> None:
    row = {"counterparty_gstin": np.nan, "seller_gstin": "nan", "buyer_gstin": None, "supply_direction": np.nan}
    assert classify("SALES", **row) == ("SALES", "")


# ---------- parse_mixed_dates ----------
def test_parse_mixed_dates_iso_and_day_first() -> None:
    s = pd.Series(["2026-03-04", "04-03-2026", "15-11-2026", " 2026-11-05 "])
    assert intake.parse_mixed_dates(s).tolist() == ["2026-03-04", "2026-03-04", "2026-11-15", "2026-11-05"]


def test_parse_mixed_dates_mixed_separators_in_one_column() -> None:
    s = pd.Series(["04-03-2026", "15/11/2026"])
    assert intake.parse_mixed_dates(s).tolist() == ["2026-03-04", "2026-11-15"]


def test_parse_mixed_dates_invalid_and_blank_become_missing() -> None:
    s = pd.Series(["", "garbage", "2026-13-45", None])
    assert intake.parse_mixed_dates(s).isna().all()


def test_infer_hsn_sac_for_common_bill_items() -> None:
    assert intake.infer_hsn_sac("Choco Almond Cake") == "1905"
    assert intake.infer_hsn_sac("Birthday Candle") == "3406"
    assert intake.infer_hsn_sac("Pepsi / Sprite") == "2202"
    assert intake.infer_hsn_sac("Unknown item") == ""


def test_infer_tax_rate_for_common_bill_items() -> None:
    assert intake.infer_tax_rate("Choco Almond Cake") == 5.0
    assert intake.infer_tax_rate("Birthday Candle") == 18.0
    assert intake.infer_tax_rate("Pepsi / Sprite") == 28.0
    assert intake.infer_tax_rate("Unknown item") == 0.0


# ---------- parse_context_from_path ----------
def test_parse_context_from_raw_uploads_path(tmp_path: Path) -> None:
    period_dir = tmp_path / "C001_33aabct1234d1z1" / "2026-27" / "11-2026"
    ctx = intake.parse_context_from_path(period_dir / "01_Raw_Uploads" / "sales.csv")
    assert ctx == (CLIENT_GSTIN, "11-2026", period_dir)


def test_parse_context_rejects_files_outside_raw_uploads(tmp_path: Path) -> None:
    assert intake.parse_context_from_path(tmp_path / "C001_X" / "2026-27" / "11-2026" / "02_Processed" / "a.csv") is None


def test_parse_context_without_underscore_in_client_folder(tmp_path: Path) -> None:
    ctx = intake.parse_context_from_path(tmp_path / "NOGSTIN" / "2026-27" / "11-2026" / "01_Raw_Uploads" / "a.csv")
    assert ctx is not None
    assert ctx[0] == "UNKNOWN_GSTIN"


# ---------- append_deduplicated_csv ----------
def test_append_deduplicated_csv_creates_then_keeps_latest(tmp_path: Path) -> None:
    path = tmp_path / "out.csv"
    intake.append_deduplicated_csv(path, pd.DataFrame({"record_hash": ["a", "b"], "v": [1, 2]}))
    intake.append_deduplicated_csv(path, pd.DataFrame({"record_hash": ["b", "c"], "v": [20, 30]}))

    result = pd.read_csv(path, dtype=str)
    assert result["record_hash"].tolist() == ["a", "b", "c"]
    assert result["v"].tolist() == ["1", "20", "30"]


def test_append_deduplicated_csv_custom_subset_column(tmp_path: Path) -> None:
    path = tmp_path / "out.csv"
    intake.append_deduplicated_csv(path, pd.DataFrame({"k": ["x"], "v": [1]}), subset_col="k")
    intake.append_deduplicated_csv(path, pd.DataFrame({"k": ["x"], "v": [2]}), subset_col="k")
    assert pd.read_csv(path)["v"].tolist() == [2]


def test_append_deduplicated_csv_reorders_existing_columns(tmp_path: Path) -> None:
    path = tmp_path / "out.csv"
    pd.DataFrame({"record_hash": ["old"], "source_file": ["old.csv"], "value": [1]}).to_csv(path, index=False)

    intake.append_deduplicated_csv(
        path,
        pd.DataFrame({
            "record_hash": ["new"],
            "counterparty_name": ["Buyer"],
            "source_file": ["new.csv"],
            "value": [2],
        }),
    )

    assert pd.read_csv(path).columns.tolist() == ["record_hash", "counterparty_name", "source_file", "value"]


# ---------- get_ai_client ----------
def test_get_ai_client_requires_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(intake, "_ai_client", None)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        intake.get_ai_client()


# ---------- process_single_file ----------
INVOICE_COLUMNS = ["invoice_no", "invoice_date", "counterparty_gstin",
                   "taxable_value", "cgst", "sgst", "igst", "cess", "grand_total"]


def invoice(no: str = "INV-1", **overrides: str | float) -> dict[str, Any]:
    row: dict[str, Any] = {"invoice_no": no, "invoice_date": "2026-11-05", "counterparty_gstin": VENDOR_GSTIN,
                           "taxable_value": 1000, "cgst": 90, "sgst": 90, "igst": 0, "cess": 0, "grand_total": 1180}
    row.update(overrides)
    return row


class Period:
    """Handy view over one client-period folder of the temp workspace."""

    def __init__(self, workspace: Workspace) -> None:
        self.dir = workspace.period_dir()
        self.raw = self.dir / "01_Raw_Uploads"
        self.raw.mkdir()
        self.processed = self.dir / "02_Processed"
        self.exceptions = self.dir / "03_Exceptions"
        self.archive = self.processed / "raw_archive"

    def upload_csv(self, name: str, rows: list[dict[str, Any]], columns: list[str] | None = None) -> Path:
        path = self.raw / name
        pd.DataFrame(rows, columns=columns).to_csv(path, index=False)
        return path

    def canonical(self) -> pd.DataFrame:
        return pd.read_csv(self.processed / "canonical_ready.csv", dtype=str, keep_default_na=False)

    def exception_rows(self) -> pd.DataFrame:
        return pd.read_csv(self.exceptions / "intake_exceptions.csv", dtype=str, keep_default_na=False)


@pytest.fixture
def period(workspace: Workspace) -> Period:
    return Period(workspace)


def test_valid_csv_is_archived_and_rows_become_canonical(period: Period, caplog: pytest.LogCaptureFixture) -> None:
    path = period.upload_csv("sales_nov.csv", [invoice("INV-1"), invoice("INV-2", taxable_value=2000, cgst=0,
                                                                         sgst=0, igst=360, grand_total=2360)])

    intake.process_single_file(path)

    assert not path.exists()
    assert (period.archive / "sales_nov.csv").exists()
    canon = period.canonical()
    assert list(canon.columns) == intake.CANONICAL_COLUMNS
    assert canon["invoice_no"].tolist() == ["INV-1", "INV-2"]
    assert set(canon["supply_direction"]) == {"SALES"}
    assert set(canon["client_gstin"]) == {CLIENT_GSTIN}
    assert set(canon["return_period"]) == {"11-2026"}
    assert set(canon["source_file"]) == {"sales_nov.csv"}
    assert not (period.exceptions / "intake_exceptions.csv").exists()
    out = caplog.text
    assert f"[Processing] {CLIENT_GSTIN} | 11-2026 | sales_nov.csv" in out
    assert "-> Done: 2 clean, 0 exceptions" in out


def test_purchase_hint_from_filename(period: Period) -> None:
    intake.process_single_file(period.upload_csv("purchase_nov.csv", [invoice()]))
    assert period.canonical()["supply_direction"].tolist() == ["PURCHASE"]


def test_missing_optional_columns_use_defaults(period: Period) -> None:
    path = period.upload_csv("sales_min.csv", [invoice()], columns=INVOICE_COLUMNS)

    intake.process_single_file(path)

    row = period.canonical().iloc[0]
    assert row["voucher_type"] == "INV"
    assert row["pos_state_code"] == "27"  # the registered buyer's state, since none is printed
    assert row["hsn_sac"] == ""
    assert (period.archive / "sales_min.csv").exists()


def test_optional_columns_are_normalised_when_present(period: Period) -> None:
    rows = [invoice(voucher_type=" crn ", pos_state_code=7, hsn_sac="8471")]

    intake.process_single_file(period.upload_csv("sales_full.csv", rows))

    row = period.canonical().iloc[0]
    assert (row["voucher_type"], row["pos_state_code"], row["hsn_sac"]) == ("CRN", "07", "8471")


def test_header_aliases_and_day_first_dates(period: Period) -> None:
    path = period.raw / "sales_tally.csv"
    pd.DataFrame([{
        "Voucher No": "V-9", "Date": "05-11-2026", "GSTIN/UIN": VENDOR_GSTIN, "Taxable Amount": 500,
        "cgst": 45, "sgst": 45, "igst": 0, "cess": 0, "Total": 590,
    }]).to_csv(path, index=False)

    intake.process_single_file(path)

    row = period.canonical().iloc[0]
    assert row["invoice_no"] == "V-9"
    assert row["invoice_date"] == "2026-11-05"
    assert row["counterparty_gstin"] == VENDOR_GSTIN
    assert float(row["taxable_value"]) == 500.0
    assert float(row["grand_total"]) == 590.0


def test_explicit_direction_column_beats_filename_hint(period: Period) -> None:
    intake.process_single_file(period.upload_csv("sales_mixed.csv", [invoice("P-1", direction="purchase")]))
    assert period.canonical()["supply_direction"].tolist() == ["PURCHASE"]


def test_bad_rows_go_to_intake_exceptions_while_good_rows_pass(period: Period, caplog: pytest.LogCaptureFixture) -> None:
    path = period.upload_csv("sales_nov.csv", [invoice("GOOD"), invoice("BAD", taxable_value=0, grand_total=180)])

    intake.process_single_file(path)

    assert period.canonical()["invoice_no"].tolist() == ["GOOD"]
    exc = period.exception_rows()
    assert exc["invoice_no"].tolist() == ["BAD"]
    assert exc["exception_reason"].tolist() == ["ZERO_OR_NEGATIVE_TAXABLE"]
    assert exc["source_file"].tolist() == ["sales_nov.csv"]
    assert "-> Done: 1 clean, 1 exceptions" in caplog.text
    assert (period.archive / "sales_nov.csv").exists()


def test_unclassifiable_file_without_hint_is_all_exceptions(period: Period) -> None:
    intake.process_single_file(period.upload_csv("november.csv", [invoice()]))

    assert not (period.processed / "canonical_ready.csv").exists()
    assert "AMBIGUOUS_SUPPLY_DIRECTION" in period.exception_rows()["exception_reason"].iloc[0]


def test_reuploading_corrected_file_clears_its_exceptions_and_deletes_empty_file(period: Period) -> None:
    intake.process_single_file(period.upload_csv("sales_nov.csv", [invoice("INV-1", taxable_value=0, grand_total=180)]))
    assert (period.exceptions / "intake_exceptions.csv").exists()

    intake.process_single_file(period.upload_csv("sales_nov.csv", [invoice("INV-1")]))

    assert not (period.exceptions / "intake_exceptions.csv").exists()
    assert period.canonical()["invoice_no"].tolist() == ["INV-1"]


def test_reupload_keeps_exceptions_that_belong_to_other_files(period: Period) -> None:
    intake.process_single_file(period.upload_csv("sales_a.csv", [invoice("A-1", taxable_value=0, grand_total=180)]))
    intake.process_single_file(period.upload_csv("sales_b.csv", [invoice("B-1", taxable_value=0, grand_total=180)]))

    intake.process_single_file(period.upload_csv("sales_a.csv", [invoice("A-1")]))

    assert period.exception_rows()["invoice_no"].tolist() == ["B-1"]


def test_clean_record_in_new_file_clears_stale_exception_with_same_hash(period: Period) -> None:
    intake.process_single_file(period.upload_csv("sales_a.csv", [invoice("INV-1", taxable_value=0, grand_total=180)]))

    intake.process_single_file(period.upload_csv("sales_b.csv", [invoice("INV-1")]))

    assert not (period.exceptions / "intake_exceptions.csv").exists()


def test_same_invoice_in_second_file_is_deduplicated(period: Period) -> None:
    intake.process_single_file(period.upload_csv("sales_a.csv", [invoice("INV-1")]))
    intake.process_single_file(period.upload_csv("sales_b.csv", [invoice("inv/1")]))

    canon = period.canonical()
    assert len(canon) == 1
    assert canon["source_file"].tolist() == ["sales_b.csv"]


def test_corrupt_xlsx_is_recorded_as_failure(period: Period, caplog: pytest.LogCaptureFixture) -> None:
    path = period.raw / "sales_corrupt.xlsx"
    path.write_bytes(b"this is not an excel workbook")

    intake.process_single_file(path)

    assert not path.exists()
    assert (period.exceptions / "FAILED_sales_corrupt.xlsx").read_bytes() == b"this is not an excel workbook"
    failures = pd.read_csv(period.exceptions / "intake_failures.csv", dtype=str)
    assert failures["source_file"].tolist() == ["sales_corrupt.xlsx"]
    assert failures["error"].notna().all()
    assert not (period.processed / "canonical_ready.csv").exists()
    failure = next(record for record in caplog.records if "Failed on sales_corrupt.xlsx" in record.getMessage())
    assert failure.levelname == "ERROR" and failure.exc_info  # the log keeps the traceback


def test_failing_again_does_not_duplicate_failure_row(period: Period) -> None:
    for _ in range(2):
        (period.raw / "sales_corrupt.xlsx").write_bytes(b"junk")
        intake.process_single_file(period.raw / "sales_corrupt.xlsx")

    failures = pd.read_csv(period.exceptions / "intake_failures.csv", dtype=str)
    assert len(failures) == 1


def test_successful_rerun_removes_failure_row_and_failed_copy(period: Period) -> None:
    (period.raw / "sales_nov.xlsx").write_bytes(b"junk")
    intake.process_single_file(period.raw / "sales_nov.xlsx")
    assert (period.exceptions / "FAILED_sales_nov.xlsx").exists()

    pd.DataFrame([invoice()]).to_excel(period.raw / "sales_nov.xlsx", index=False)
    intake.process_single_file(period.raw / "sales_nov.xlsx")

    assert not (period.exceptions / "FAILED_sales_nov.xlsx").exists()
    assert not (period.exceptions / "intake_failures.csv").exists()
    assert (period.archive / "sales_nov.xlsx").exists()
    assert period.canonical()["invoice_no"].tolist() == ["INV-1"]


def test_successful_rerun_keeps_other_files_failures(period: Period) -> None:
    for name in ("sales_a.xlsx", "sales_b.xlsx"):
        (period.raw / name).write_bytes(b"junk")
        intake.process_single_file(period.raw / name)

    pd.DataFrame([invoice()]).to_excel(period.raw / "sales_a.xlsx", index=False)
    intake.process_single_file(period.raw / "sales_a.xlsx")

    failures = pd.read_csv(period.exceptions / "intake_failures.csv", dtype=str)
    assert failures["source_file"].tolist() == ["sales_b.xlsx"]
    assert (period.exceptions / "FAILED_sales_b.xlsx").exists()


def test_retry_failed_files_restores_and_reprocesses_failed_copy(
    workspace: Workspace,
    period: Period,
) -> None:
    workspace.bind(intake)
    failed_path = period.raw / "sales_retry.xlsx"
    failed_path.write_bytes(b"junk")
    intake.process_single_file(failed_path)
    failed_copy = period.exceptions / "FAILED_sales_retry.xlsx"
    assert failed_copy.exists()

    pd.DataFrame([invoice()]).to_excel(failed_copy, index=False)

    assert intake.retry_failed_files() == 0
    assert not failed_copy.exists()
    assert not failed_path.exists()
    assert (period.archive / "sales_retry.xlsx").exists()
    assert period.canonical()["invoice_no"].tolist() == ["INV-1"]


def test_retry_failed_option_returns_success_without_starting_watcher(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[bool] = []
    def fake_retry() -> int:
        calls.append(True)
        return 0

    monkeypatch.setattr(intake, "setup_logging", lambda: None)
    monkeypatch.setattr(intake, "retry_failed_files", fake_retry)

    assert intake.main(["--retry-failed"]) == 0
    assert calls == [True]


def test_image_upload_uses_extraction_result(period: Period, monkeypatch: pytest.MonkeyPatch) -> None:
    extracted = {
        "voucher_type": "INV", "seller_gstin": CLIENT_GSTIN, "buyer_gstin": VENDOR_GSTIN,
        "invoice_no": "IMG-1", "invoice_date": "2026-11-07", "pos_state_code": "27", "hsn_sac": "9983",
        "taxable_value": 1000, "cgst": 0, "sgst": 0, "igst": 180, "cess": 0, "grand_total": 1180,
    }
    calls: list[dict[str, Any]] = []
    def fake_gemini(**kw: object) -> dict[str, Any]:
        calls.append(kw)
        return extracted

    monkeypatch.setattr(intake, "call_gemini_with_retry", fake_gemini)
    path = period.raw / "bill_scan.png"
    path.write_bytes(b"fake image")

    intake.process_single_file(path)

    assert calls == [{"image_path": path}]
    row = period.canonical().iloc[0]
    assert (row["supply_direction"], row["counterparty_gstin"], row["invoice_no"]) == ("SALES", VENDOR_GSTIN, "IMG-1")


def test_multipage_tiff_uses_each_frame(period: Period, monkeypatch: pytest.MonkeyPatch) -> None:
    extracted = {
        "voucher_type": "INV", "seller_gstin": CLIENT_GSTIN, "buyer_gstin": VENDOR_GSTIN,
        "invoice_no": "TIFF-1", "invoice_date": "2026-11-07", "taxable_value": 1000,
        "grand_total": 1180,
    }
    calls: list[Path] = []
    def fake_gemini(**kw: object) -> dict[str, Any]:
        image_path = kw["image_path"]
        assert isinstance(image_path, Path)
        calls.append(image_path)
        return extracted

    monkeypatch.setattr(intake, "call_gemini_with_retry", fake_gemini)
    path = period.raw / "sales_scan.tiff"
    first = Image.new("RGB", (10, 10), "white")
    second = Image.new("RGB", (10, 10), "black")
    first.save(path, format="TIFF", save_all=True, append_images=[second])

    intake.process_single_file(path)

    assert len(calls) == 2
    assert not any(call.exists() for call in calls)
    assert period.canonical()["invoice_no"].tolist() == ["TIFF-1"]


def test_handwritten_image_fills_missing_state_hsn_and_taxes(
    period: Period,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extracted = {
        "voucher_type": "INV",
        "seller_gstin": VENDOR_GSTIN,
        "buyer_gstin": CLIENT_GSTIN,
        "counterparty_name": "Vendor Pvt Ltd",
        "buyer_name": "Vendor Pvt Ltd",
        "supply_direction": "PURCHASE",
        "invoice_no": "HAND-1",
        "invoice_date": "2026-11-07",
        "taxable_value": 1000,
        "grand_total": 1180,
        "place_of_supply_printed": False,
        "items": [{
            "item_description": "Technical consulting",
            "hsn_sac": "9983",
            "taxable_value": 1000,
            "tax_rate": 18,
        }],
    }
    monkeypatch.setattr(intake, "call_gemini_with_retry", lambda **_: extracted)
    path = period.raw / "purchase_handwritten.png"
    path.write_bytes(b"fake image")

    intake.process_single_file(path)

    row = period.canonical().iloc[0]
    assert row["supply_direction"] == "PURCHASE"
    assert row["pos_state_code"] == "33"
    assert row["hsn_sac"] == "9983"
    assert float(row["cgst"]) == 90.0
    assert float(row["sgst"]) == 90.0
    assert float(row["grand_total"]) == 1180.0
    assert "Technical consulting" in row["items_json"]


def test_a_sale_to_a_registered_buyer_without_a_printed_place_of_supply_uses_the_buyers_state(
    period: Period,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extracted = {
        "voucher_type": "INV",
        "seller_gstin": CLIENT_GSTIN,
        "buyer_gstin": VENDOR_GSTIN,  # a buyer in Maharashtra
        "counterparty_name": "Buyer Ltd",
        "buyer_name": "Buyer Ltd",
        "supply_direction": "SALES",
        "invoice_no": "S-77",
        "invoice_date": "2026-11-07",
        "taxable_value": 1000,
        "grand_total": 1180,
        "place_of_supply_printed": False,
        "items": [{"item_description": "Technical consulting", "hsn_sac": "9983", "taxable_value": 1000, "tax_rate": 18}],
    }
    monkeypatch.setattr(intake, "call_gemini_with_retry", lambda **_: extracted)
    path = period.raw / "sales_buyer.png"
    path.write_bytes(b"fake image")

    intake.process_single_file(path)

    row = period.canonical().iloc[0]
    assert (row["supply_direction"], row["pos_state_code"]) == ("SALES", "27")
    assert (float(row["igst"]), float(row["cgst"]), float(row["sgst"])) == (180.0, 0.0, 0.0)  # inter-state: IGST


def test_a_credit_note_keeps_the_invoice_it_names(period: Period, monkeypatch: pytest.MonkeyPatch) -> None:
    extracted = {
        "voucher_type": "CRN",
        "seller_gstin": CLIENT_GSTIN,
        "counterparty_name": "Walk-in",
        "buyer_name": "Walk-in",
        "supply_direction": "SALES",
        "invoice_no": "CN-5",
        "invoice_date": "2026-11-07",
        "original_invoice_no": " INV-77 ",
        "original_invoice_date": "05-10-2026",
        "taxable_value": 1000,
        "grand_total": 1180,
        "items": [{"item_description": "Technical consulting", "hsn_sac": "9983", "taxable_value": 1000, "tax_rate": 18}],
    }
    monkeypatch.setattr(intake, "call_gemini_with_retry", lambda **_: extracted)
    path = period.raw / "sales_note.png"
    path.write_bytes(b"fake image")

    intake.process_single_file(path)

    row = period.canonical().iloc[0]
    assert (row["voucher_type"], row["original_invoice_no"], row["original_invoice_date"]) == ("CRN", "INV-77", "2026-10-05")
    assert row["against_b2cl"] == ""  # not known yet: the operator or the lookup decides


def test_rates_and_codes_guessed_from_item_names_are_flagged_until_the_operator_checks(
    period: Period, monkeypatch: pytest.MonkeyPatch
) -> None:
    def read(name: str, items: list[dict[str, object]]) -> pd.Series[Any]:
        extracted = {
            "voucher_type": "INV", "seller_name": "SHOP", "buyer_name": "Rohit", "supply_direction": "SALES",
            "invoice_no": name, "invoice_date": "2026-11-22", "place_of_supply_printed": False, "grand_total": 1000,
            "items": items,
        }
        monkeypatch.setattr(intake, "call_gemini_with_retry", lambda **_: extracted)
        path = period.raw / f"{name}.png"
        path.write_bytes(b"fake image")
        intake.process_single_file(path)
        frame = period.canonical()
        return frame[frame["invoice_no"] == name].iloc[0]

    guessed = read("G-1", [
        {"item_description": "Choco Almond Cake", "quantity": 2, "rate": 450},
        {"item_description": "Plain notebook", "quantity": 1, "rate": 100, "hsn_sac": "4820", "tax_rate": 12},
    ])
    printed = read("G-2", [{"item_description": "Choco Almond Cake", "quantity": 1, "rate": 900, "hsn_sac": "1905", "tax_rate": 5}])

    assert "[INFERRED]" in guessed["review_notes"] and "Choco Almond Cake" in guessed["review_notes"]
    assert "Plain notebook" not in guessed["review_notes"]  # its rate and code are on the bill
    assert "[INFERRED]" not in printed["review_notes"]


def test_sales_order_uses_buyer_name_and_enriches_each_item(
    period: Period,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extracted = {
        "voucher_type": "INV",
        "seller_name": "RIDDHI SIDDHI ENTERPRISES",
        "buyer_name": "Rohit Pathak",
        "counterparty_name": "RIDDHI SIDDHI ENTERPRISES",
        "supply_direction": "SALES",
        "invoice_no": "6730",
        "invoice_date": "2016-11-22",
        "place_of_supply_printed": False,
        "discount": 0,
        "grand_total": 1000,
        "items": [
            {"item_description": "Choco Almond Cake", "quantity": 2, "rate": 850},
            {"item_description": "Birthday Candle", "quantity": 1, "rate": 50},
        ],
    }
    monkeypatch.setattr(intake, "call_gemini_with_retry", lambda **_: extracted)
    path = period.raw / "bill1.png"
    path.write_bytes(b"fake image")

    intake.process_single_file(path)

    row = period.canonical().iloc[0]
    assert row["supply_direction"] == "SALES"
    assert row["counterparty_name"] == "Rohit Pathak"
    assert row["pos_state_code"] == "33"
    assert float(row["taxable_value"]) == 1750.0
    assert float(row["grand_total"]) == 1844.0
    assert float(row["cgst"]) == 47.0
    assert float(row["sgst"]) == 47.0
    assert '"hsn_sac": "1905"' in row["items_json"]
    assert '"hsn_sac": "3406"' in row["items_json"]
    assert '"tax_rate": 5.0' in row["items_json"]
    assert '"tax_rate": 18.0' in row["items_json"]


@pytest.mark.parametrize("name", [".hidden.csv", "notes.txt"])
def test_ignored_files_are_left_untouched(period: Period, name: str) -> None:
    path = period.raw / name
    path.write_text("a,b\n1,2\n", encoding="utf-8")

    intake.process_single_file(path)

    assert path.exists()
    assert not period.archive.exists()


def test_files_outside_raw_uploads_and_missing_files_are_ignored(period: Period, tmp_path: Path) -> None:
    stray = period.dir / "stray_sales.csv"
    pd.DataFrame([invoice()]).to_csv(stray, index=False)

    intake.process_single_file(stray)
    intake.process_single_file(period.raw / "does_not_exist.csv")

    assert stray.exists()
    assert not (period.processed / "canonical_ready.csv").exists()


def test_sweep_existing_backlog_processes_all_clients(workspace: Workspace, period: Period) -> None:
    workspace.bind(intake)
    period.upload_csv("sales_nov.csv", [invoice()])

    intake.sweep_existing_backlog()

    assert (period.archive / "sales_nov.csv").exists()
    assert period.canonical()["invoice_no"].tolist() == ["INV-1"]


# ---------- multi-page and multi-bill documents ----------
def gemini_bill(number: str, **overrides: object) -> dict[str, Any]:
    bill: dict[str, Any] = {
        "voucher_type": "INV", "seller_gstin": VENDOR_GSTIN, "buyer_gstin": CLIENT_GSTIN,
        "supply_direction": "PURCHASE", "invoice_no": number, "invoice_date": "2026-11-07",
        "pos_state_code": "33", "place_of_supply_printed": True, "is_continuation": False,
        "items": [{"item_description": "Widget", "taxable_value": 1000, "tax_rate": 18}],
        "taxable_value": 1000, "cgst": 90, "sgst": 90, "igst": 0, "cess": 0, "grand_total": 1180,
    }
    bill.update(overrides)
    return bill


def make_pdf(path: Path, *page_texts: str) -> Path:
    with pymupdf.open() as document:
        for page_text in page_texts:
            document.new_page().insert_text((72, 72), f"{page_text} " + "filler text " * 12)
        document.save(str(path))
    return path


def answer_by_page(monkeypatch: pytest.MonkeyPatch, answers: dict[str, list[dict[str, Any]]]) -> list[str]:
    """Fake Gemini: replies with the invoices registered for the page marker found in the page text."""
    labels: list[str] = []

    def fake_gemini(**kw: object) -> dict[str, Any]:
        text = str(kw["text_payload"])
        labels.append(str(kw.get("page_label", "")))
        marker = next(name for name in answers if name in text)
        return {"invoices": answers[marker]}

    monkeypatch.setattr(intake, "call_gemini_with_retry", fake_gemini)
    return labels


def test_invoice_running_over_pdf_pages_becomes_one_row(period: Period, monkeypatch: pytest.MonkeyPatch) -> None:
    labels = answer_by_page(monkeypatch, {
        "PAGE-ONE": [gemini_bill("A-1", items=[{"item_description": "Widget", "taxable_value": 600, "tax_rate": 18}],
                                 taxable_value=None, cgst=None, sgst=None, grand_total=None)],
        "PAGE-TWO": [gemini_bill("", is_continuation=True, invoice_date="", seller_gstin="", buyer_gstin="",
                                 items=[{"item_description": "Gadget", "taxable_value": 400, "tax_rate": 18}])],
        "PAGE-TERMS": [],
    })
    path = make_pdf(period.raw / "purchase_a1.pdf", "PAGE-ONE", "PAGE-TWO", "PAGE-TERMS")

    intake.process_single_file(path)

    assert labels == ["page 1 of 3", "page 2 of 3", "page 3 of 3"]
    canon = period.canonical()
    assert canon["invoice_no"].tolist() == ["A-1"]
    assert (canon.iloc[0]["taxable_value"], canon.iloc[0]["grand_total"]) == ("1000.0", "1180.0")
    items = json.loads(canon.iloc[0]["items_json"])
    assert [item["item_description"] for item in items] == ["Widget", "Gadget"]
    assert (period.archive / "purchase_a1.pdf").exists()


def test_pdf_pages_with_different_bills_give_one_row_each(period: Period, monkeypatch: pytest.MonkeyPatch) -> None:
    answer_by_page(monkeypatch, {
        "PAGE-ONE": [gemini_bill("A-1")],
        "PAGE-TWO": [gemini_bill("B-7"), gemini_bill("B-8")],
    })
    path = make_pdf(period.raw / "purchase_batch.pdf", "PAGE-ONE", "PAGE-TWO")

    intake.process_single_file(path)

    assert period.canonical()["invoice_no"].tolist() == ["A-1", "B-7", "B-8"]


def test_single_image_holding_two_bills_gives_two_rows(period: Period, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    def fake_gemini(**kw: object) -> dict[str, Any]:
        calls.append(dict(kw))
        return {"invoices": [gemini_bill("R-1"), gemini_bill("R-2")]}

    monkeypatch.setattr(intake, "call_gemini_with_retry", fake_gemini)
    path = period.raw / "purchase_receipts.png"
    path.write_bytes(b"fake image")

    intake.process_single_file(path)

    assert calls == [{"image_path": path}]  # a lone image gets no page hint
    assert period.canonical()["invoice_no"].tolist() == ["R-1", "R-2"]


def test_file_without_any_bill_is_quarantined_not_silently_archived(
    period: Period, monkeypatch: pytest.MonkeyPatch
) -> None:
    answer_by_page(monkeypatch, {"PAGE-TERMS": []})
    path = make_pdf(period.raw / "purchase_terms.pdf", "PAGE-TERMS")

    intake.process_single_file(path)

    assert (period.exceptions / "FAILED_purchase_terms.pdf").exists()
    assert not (period.processed / "canonical_ready.csv").exists()


# ---------- bill checks: GSTIN auto-fix, wrong client, review notes ----------
def process_image_bill(period: Period, monkeypatch: pytest.MonkeyPatch, **overrides: object) -> None:
    monkeypatch.setattr(
        intake, "call_gemini_with_retry", lambda **_: {"invoices": [gemini_bill("C-1", **overrides)]}
    )
    path = period.raw / "purchase_scan.png"
    path.write_bytes(b"fake image")
    intake.process_single_file(path)


def test_clean_bill_has_no_review_notes(period: Period, monkeypatch: pytest.MonkeyPatch) -> None:
    process_image_bill(period, monkeypatch)

    assert period.canonical()["review_notes"].tolist() == [""]


def test_misread_supplier_gstin_is_fixed_before_hashing_and_flagged(
    period: Period, monkeypatch: pytest.MonkeyPatch
) -> None:
    process_image_bill(period, monkeypatch, seller_gstin="27AAPFUO939F1ZV")  # letter O for zero

    row = period.canonical().iloc[0]
    assert row["counterparty_gstin"] == VENDOR_GSTIN
    assert row["record_hash"] == intake.make_hash(CLIENT_GSTIN, "PURCHASE", VENDOR_GSTIN, "C-1", "11-2026")
    assert row["review_notes"].startswith("[FIXED]")
    assert "27AAPFUO939F1ZV" in row["review_notes"]


def test_bad_check_character_and_late_date_reach_review_with_notes(
    period: Period, monkeypatch: pytest.MonkeyPatch
) -> None:
    process_image_bill(period, monkeypatch, seller_gstin="27AAPFU0939F1ZX", invoice_date="2026-10-30")

    row = period.canonical().iloc[0]  # queued for review, not hidden in exceptions
    tags = [note.split("]")[0] for note in row["review_notes"].split(" | ")]
    assert tags == ["[GSTIN", "[DATE"]
    assert not (period.exceptions / "intake_exceptions.csv").exists()


def test_bill_for_another_business_is_an_exception_not_a_review_item(
    period: Period, monkeypatch: pytest.MonkeyPatch
) -> None:
    process_image_bill(period, monkeypatch, seller_gstin=VENDOR_GSTIN, buyer_gstin=OTHER_VENDOR_GSTIN)

    assert not (period.processed / "canonical_ready.csv").exists()
    assert "WRONG_CLIENT" in period.exception_rows()["exception_reason"].iloc[0]