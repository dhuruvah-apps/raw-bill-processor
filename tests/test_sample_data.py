import csv
import json
from collections.abc import Mapping, Sequence
from pathlib import Path

import pandas as pd
import pytest

from gst_auto.devtools import generate_sample_test as sample
from tests.sample_clients import Workspace

PERIOD = "11-2026"
FY = sample.FINANCIAL_YEAR
DUMMY = sample.DUMMY_CLIENT
OTHER: dict[str, str] = {
    "client_code": "C001", "legal_name": "Real Client", "gstin": "29AABCB2222B1Z2",
    "filing_frequency": "Monthly", "client_email": "real@example.com", "client_whatsapp": "",
}


@pytest.fixture
def sample_ws(workspace: Workspace) -> Workspace:
    workspace.bind(sample)
    return workspace


@pytest.fixture
def dummy_dir(sample_ws: Workspace) -> Path:
    return sample_ws.clients / f"{DUMMY['client_code']}_{DUMMY['gstin']}" / FY / PERIOD


def read_rows(path: Path) -> list[dict[str, str]]:
    with open(path, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def write_csv(path: Path, rows: Sequence[Mapping[str, str]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    return path


def gstin_checksum_ok(gstin: str) -> bool:
    return len(gstin) == 15 and sample.make_valid_gstin(gstin[:14]) == gstin


# ---------- helpers ----------

def test_make_valid_gstin_appends_mod36_check_character() -> None:
    assert gstin_checksum_ok(sample.DUMMY_CLIENT["gstin"])
    assert sample.DUMMY_CLIENT["gstin"].startswith("33AABCT1234D1Z")
    assert sample.make_valid_gstin("33aabct1234d1zXYZ") == sample.make_valid_gstin("33AABCT1234D1Z")
    for gstin in (sample.TN_BUYER_GSTIN, sample.KA_BUYER_GSTIN, *sample.DUMMY_VENDORS):
        assert gstin_checksum_ok(gstin)


# ---------- build_sample_files ----------

def test_build_sample_files_creates_folders_and_uploads(
    sample_ws: Workspace, dummy_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sample.build_sample_files(PERIOD)

    for sub in ["01_Raw_Uploads", "02_Processed", "03_Exceptions", "04_GSTR1_Snapshot", "05_GSTR2B_Input",
                "06_2B_Reconciliation", "07_GSTR3B_Draft", "08_Filed_Acknowledgments"]:
        assert (dummy_dir / sub).is_dir()

    sales = read_rows(dummy_dir / "01_Raw_Uploads" / f"sales_register_{PERIOD}.csv")
    purchases = read_rows(dummy_dir / "01_Raw_Uploads" / f"purchase_register_{PERIOD}.csv")
    assert [r["voucher_type"] for r in sales] == ["INV", "INV", "INV", "CRN"]
    assert {r["supply_direction"] for r in sales} == {"SALES"}
    assert sales[0]["invoice_date"] == "2026-11-05"
    assert len(purchases) == 3
    assert {r["supply_direction"] for r in purchases} == {"PURCHASE"}
    assert "TEST DATA READY" in capsys.readouterr().out


def test_build_sample_files_net_tax_matches_documented_totals(sample_ws: Workspace, dummy_dir: Path) -> None:
    sample.build_sample_files(PERIOD)

    sales = pd.read_csv(dummy_dir / "01_Raw_Uploads" / f"sales_register_{PERIOD}.csv")
    purchases = pd.read_csv(dummy_dir / "01_Raw_Uploads" / f"purchase_register_{PERIOD}.csv")
    tax = sales[["cgst", "sgst", "igst", "cess"]].sum(axis=1)
    sign = sales["voucher_type"].map({"INV": 1, "CRN": -1})
    assert (tax * sign).sum() == 28800.0
    assert purchases[["cgst", "sgst", "igst", "cess"]].to_numpy().sum() == 15300.0


def test_build_sample_files_gstr2b_json_omits_missing_vendor(sample_ws: Workspace, dummy_dir: Path) -> None:
    sample.build_sample_files(PERIOD)

    g2b = json.loads((dummy_dir / "05_GSTR2B_Input" / f"GSTR2B_{DUMMY['gstin']}_112026.json").read_text("utf-8"))
    suppliers = {entry["ctin"] for entry in g2b["data"]["docdata"]["b2b"]}
    assert g2b["data"]["rtnprd"] == "112026"
    assert suppliers == {sample.TN_VENDOR_1, sample.MH_VENDOR_2}
    purchases = read_rows(dummy_dir / "01_Raw_Uploads" / f"purchase_register_{PERIOD}.csv")
    assert sample.TN_VENDOR_MISSING in {r["counterparty_gstin"] for r in purchases}


def test_build_sample_files_registers_dummy_client_once(
    sample_ws: Workspace, capsys: pytest.CaptureFixture[str]
) -> None:
    sample_ws.write_master(OTHER)

    sample.build_sample_files(PERIOD)
    sample.build_sample_files(PERIOD)

    rows = read_rows(sample_ws.data / "client_master.csv")
    assert [r["client_code"] for r in rows] == ["C001", "C999"]
    out = capsys.readouterr().out
    assert out.count("Added C999") == 1
    assert "C999 already present in client_master.csv" in out


def test_build_sample_files_creates_master_when_absent(sample_ws: Workspace) -> None:
    assert not (sample_ws.data / "client_master.csv").exists()

    sample.build_sample_files(PERIOD)

    (row,) = read_rows(sample_ws.data / "client_master.csv")
    assert row["client_code"] == "C999" and row["gstin"] == DUMMY["gstin"]


# ---------- scrub / cleanup ----------

def test_scrub_csv_removes_only_dummy_rows(sample_ws: Workspace) -> None:
    path = write_csv(sample_ws.reports / "r.csv", [
        {"client_code": "C999", "gstin": DUMMY["gstin"].lower()},
        {"client_code": "C001", "gstin": OTHER["gstin"]},
    ])

    assert sample.scrub_csv_for_dummy(path) is True
    assert [r["client_code"] for r in read_rows(path)] == ["C001"]
    assert sample.scrub_csv_for_dummy(path) is False  # nothing left to remove


def test_scrub_csv_handles_client_gstin_and_vendor_master_columns(sample_ws: Workspace) -> None:
    followup = write_csv(sample_ws.reports / "f.csv", [
        {"client_gstin": DUMMY["gstin"], "supplier_gstin": "S1"},
        {"client_gstin": OTHER["gstin"], "supplier_gstin": "S2"},
    ])
    vendor_master = write_csv(sample_ws.data / "vendor_master.csv", [
        {"supplier_gstin": sample.TN_VENDOR_1, "supplier_name": "Dummy", "supplier_email": ""},
        {"supplier_gstin": "27AABCX9999Z1Z1", "supplier_name": "Real", "supplier_email": "r@example.com"},
    ])

    assert sample.scrub_csv_for_dummy(followup)
    assert sample.scrub_csv_for_dummy(vendor_master)

    assert [r["supplier_gstin"] for r in read_rows(followup)] == ["S2"]
    assert [r["supplier_name"] for r in read_rows(vendor_master)] == ["Real"]
    assert sample.scrub_csv_for_dummy(sample_ws.data / "missing.csv") is False


def test_cleanup_removes_dummy_folders_and_scrubs_csvs(
    sample_ws: Workspace, capsys: pytest.CaptureFixture[str]
) -> None:
    sample_ws.write_master(OTHER)
    sample.build_sample_files(PERIOD)
    real_dir = sample_ws.period_dir(OTHER, PERIOD)
    (sample_ws.clients / "C999_STALE_SUFFIX").mkdir()
    write_csv(sample_ws.data / "vendor_master.csv", [
        {"supplier_gstin": sample.TN_VENDOR_1, "supplier_name": "Dummy", "supplier_email": ""},
        {"supplier_gstin": "27AABCX9999Z1Z1", "supplier_name": "Real", "supplier_email": ""},
    ])
    summary = write_csv(sample_ws.reports / PERIOD / "04_GSTR1" / f"gstr1_consolidated_summary_{PERIOD}.csv", [
        {"client_code": "C999", "gstin": DUMMY["gstin"], "status": "FROZEN"},
        {"client_code": "C001", "gstin": OTHER["gstin"], "status": "FROZEN"},
    ])
    untouched = write_csv(sample_ws.reports / "annual" / FY / "other.csv", [{"x": "1"}])
    capsys.readouterr()

    sample.cleanup_test_artifacts()

    assert not list(sample_ws.clients.glob("C999_*"))
    assert real_dir.is_dir()
    assert [r["client_code"] for r in read_rows(sample_ws.data / "client_master.csv")] == ["C001"]
    assert [r["supplier_name"] for r in read_rows(sample_ws.data / "vendor_master.csv")] == ["Real"]
    assert [r["client_code"] for r in read_rows(summary)] == ["C001"]
    assert read_rows(untouched) == [{"x": "1"}]
    out = capsys.readouterr().out
    assert "Removed 2 folder(s) and scrubbed 3 CSV file(s)" in out


def test_cleanup_without_artifacts_is_a_noop(sample_ws: Workspace, capsys: pytest.CaptureFixture[str]) -> None:
    sample_ws.write_master(OTHER)

    sample.cleanup_test_artifacts()

    out = capsys.readouterr().out
    assert "[SKIP] No C999_* folders found" in out
    assert "Removed 0 folder(s) and scrubbed 0 CSV file(s)" in out
    assert [r["client_code"] for r in read_rows(sample_ws.data / "client_master.csv")] == ["C001"]
