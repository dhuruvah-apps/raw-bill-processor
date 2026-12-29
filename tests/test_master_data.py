"""Tests for importing master data and generating templates."""
from __future__ import annotations

import csv
from typing import TYPE_CHECKING

import pytest
from openpyxl import Workbook, load_workbook

from gst_auto.pipeline import master_data
from tests.sample_clients import DEMO_CLIENT

if TYPE_CHECKING:
    from pathlib import Path

    from tests.sample_clients import Workspace

GSTIN_A = "33AABCT1234D1Z1"
GSTIN_B = "27AAPFU0939F1ZV"
GSTIN_C = "29ABCDE1234F1Z5"


def _read(path: Path) -> list[dict[str, str]]:
    with open(path, newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def test_import_csv_maps_headers_and_skips_bad_rows(workspace: Workspace, tmp_path: Path) -> None:
    source = tmp_path / "clients.csv"
    source.write_text(
        "Client Code,Client Name,GST No,Frequency,Email,Mobile\n"
        f"c001, Kovai Engineering ,{GSTIN_A.lower()},quarterly,a@example.com,+91 98400-99999\n"
        "C002,No Gstin Ltd,NOTAGSTIN,Monthly,,\n"
        f"C003,Duplicate Ltd,{GSTIN_A},Monthly,,\n"
        f"C004,Other Ltd,{GSTIN_B},Weekly,,\n"
        ",,,,,\n",
        encoding="utf-8",
    )

    result = master_data.import_master(master_data.CLIENTS, source)

    assert (result.added, result.updated) == (1, 0)
    assert [row for row, _ in result.skipped] == [3, 4, 5]
    assert "invalid GSTIN" in result.skipped[0][1]
    assert "duplicate of row 2" in result.skipped[1][1]
    assert "Monthly or Quarterly" in result.skipped[2][1]
    assert _read(workspace.data / "client_master.csv") == [
        {
            "client_code": "C001",
            "legal_name": "Kovai Engineering",
            "gstin": GSTIN_A,
            "filing_frequency": "Quarterly",
            "client_email": "a@example.com",
            "client_whatsapp": "919840099999",
            "turnover_band": "",
        }
    ]


def test_import_reads_the_turnover_band_however_it_is_typed_and_refuses_a_wrong_one(
    workspace: Workspace, tmp_path: Path
) -> None:
    source = tmp_path / "clients.csv"
    source.write_text(
        "Client Code,Client Name,GST No,AATO\n"
        f"C001,Kovai Engineering,{GSTIN_A},up to 1.5 cr\n"
        f"C002,Other Ltd,{GSTIN_B},Above Rs 5 crore\n"
        f"C003,Odd Ltd,{GSTIN_C},about 3 crore\n",
        encoding="utf-8",
    )

    result = master_data.import_master(master_data.CLIENTS, source)

    assert result.added == 2 and [row for row, _ in result.skipped] == [4]
    assert "turnover_band must be one of" in result.skipped[0][1]
    saved = {row["client_code"]: row["turnover_band"] for row in _read(workspace.data / "client_master.csv")}
    assert saved == {"C001": "Up to 1.5 crore", "C002": "Above 5 crore"}
    assert "turnover_band" in master_data.CLIENTS.columns and "turnover_band" in master_data.CLIENTS.hints


def test_a_master_file_without_the_band_column_gets_it_when_a_client_is_saved(workspace: Workspace) -> None:
    (workspace.data / "client_master.csv").write_text(
        "client_code,legal_name,gstin,filing_frequency,client_email,client_whatsapp\n"
        f"C001,Kovai Engineering,{GSTIN_A},Monthly,,\n", encoding="utf-8",
    )

    master_data.save_record(
        master_data.CLIENTS, {**DEMO_CLIENT, "gstin": GSTIN_B, "turnover_band": "1.5 to 5 crore"},
    )

    rows = _read(workspace.data / "client_master.csv")
    assert [(row["client_code"], row["turnover_band"]) for row in rows] == [("C001", ""), ("C999", "1.5 to 5 crore")]


def test_import_merges_updates_and_keeps_existing_data(workspace: Workspace, tmp_path: Path) -> None:
    master = workspace.write_master(DEMO_CLIENT)
    source = tmp_path / "update.csv"
    source.write_text(
        "client_code,legal_name,gstin,client_email\n"
        f"C999,Renamed Engineering Pvt Ltd,{DEMO_CLIENT['gstin']},\n"
        f"C100,Brand New Ltd,{GSTIN_B},new@example.com\n"
        f"C999,Clashing Code Ltd,{GSTIN_C},\n",
        encoding="utf-8",
    )

    result = master_data.import_master(master_data.CLIENTS, source)

    assert (result.added, result.updated, result.unchanged) == (1, 1, 0)
    assert "already used by" in result.skipped[0][1]
    rows = _read(master)
    assert [row["client_code"] for row in rows] == ["C999", "C100"]
    assert rows[0]["legal_name"] == "Renamed Engineering Pvt Ltd"
    assert rows[0]["client_email"] == DEMO_CLIENT["client_email"]  # blank cell does not erase it
    assert rows[1]["filing_frequency"] == "Monthly"  # default for new clients
    assert result.backup is not None
    assert _read(result.backup)[0]["legal_name"] == DEMO_CLIENT["legal_name"]


def test_reimporting_the_same_file_changes_nothing(workspace: Workspace, tmp_path: Path) -> None:
    source = tmp_path / "clients.csv"
    source.write_text(f"client_code,legal_name,gstin\nC1,One Ltd,{GSTIN_A}\n", encoding="utf-8")
    master_data.import_master(master_data.CLIENTS, source)

    result = master_data.import_master(master_data.CLIENTS, source)

    assert (result.added, result.updated, result.unchanged) == (0, 0, 1)
    assert result.backup is None
    assert not (workspace.data / "backups").exists()


def test_import_excel_keeps_numeric_phone_numbers(workspace: Workspace, tmp_path: Path) -> None:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.append(["client_code", "legal_name", "gstin", "client_whatsapp"])
    sheet.append(["C7", "Excel Traders", GSTIN_B, 919840099999])
    source = tmp_path / "clients.xlsx"
    workbook.save(source)

    result = master_data.import_master(master_data.CLIENTS, source)

    assert result.added == 1
    assert _read(workspace.data / "client_master.csv")[0]["client_whatsapp"] == "919840099999"


def test_import_vendors_and_missing_columns(workspace: Workspace, tmp_path: Path) -> None:
    source = tmp_path / "vendors.csv"
    source.write_text(f"GSTIN,Vendor Name,Email\n{GSTIN_A},Steel Co,steel@example.com\n", encoding="utf-8")

    result = master_data.import_master(master_data.VENDORS, source)

    assert result.added == 1
    assert _read(workspace.data / "vendor_master.csv")[0]["supplier_name"] == "Steel Co"

    bad = tmp_path / "bad.csv"
    bad.write_text("name,email\nX,x@example.com\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Missing required column"):
        master_data.import_master(master_data.VENDORS, bad)


def test_unsupported_file_type_is_rejected(workspace: Workspace, tmp_path: Path) -> None:
    source = tmp_path / "clients.pdf"
    source.write_bytes(b"%PDF")

    with pytest.raises(ValueError, match="Unsupported file type"):
        master_data.import_master(master_data.CLIENTS, source)


@pytest.mark.parametrize("suffix", [".csv", ".xlsx"])
def test_generated_template_has_the_columns_and_imports_as_empty(
    workspace: Workspace, tmp_path: Path, suffix: str
) -> None:
    template = master_data.write_template(master_data.CLIENTS, tmp_path / f"clients{suffix}")

    if suffix == ".csv":
        assert template.read_text(encoding="utf-8-sig").strip() == ",".join(master_data.CLIENTS.columns)
    else:
        sheet = load_workbook(template).active
        assert sheet is not None
        assert [cell.value for cell in sheet[1]] == list(master_data.CLIENTS.columns)
        assert "GSTIN" in sheet["C1"].comment.text

    result = master_data.import_master(master_data.CLIENTS, template)
    assert (result.added, result.updated, result.skipped) == (0, 0, ())
    assert not (workspace.data / "client_master.csv").exists()


def _client(**overrides: str) -> dict[str, str]:
    return {**DEMO_CLIENT, **overrides}


def test_save_record_adds_a_client_with_defaults(workspace: Workspace) -> None:
    stored = master_data.save_record(
        master_data.CLIENTS,
        {"client_code": "c5", "legal_name": " Five Ltd ", "gstin": GSTIN_B.lower(), "filing_frequency": ""},
    )

    assert stored["client_code"] == "C5"
    assert stored["filing_frequency"] == "Monthly"
    assert [r["gstin"] for r in master_data.list_records(master_data.CLIENTS)] == [GSTIN_B]


def test_save_record_rejects_duplicates_and_invalid_values(workspace: Workspace) -> None:
    workspace.write_master(DEMO_CLIENT)

    with pytest.raises(ValueError, match="already exists"):
        master_data.save_record(master_data.CLIENTS, _client(client_code="C2"))
    with pytest.raises(ValueError, match="already used by"):
        master_data.save_record(master_data.CLIENTS, _client(gstin=GSTIN_B))
    with pytest.raises(ValueError, match="invalid GSTIN"):
        master_data.save_record(master_data.CLIENTS, _client(client_code="C2", gstin="123"))
    assert len(master_data.list_records(master_data.CLIENTS)) == 1


def test_edit_replaces_values_but_locks_gstin_and_client_code(workspace: Workspace) -> None:
    master = workspace.write_master(DEMO_CLIENT)

    master_data.save_record(
        master_data.CLIENTS,
        _client(legal_name="Renamed Ltd", client_email="", filing_frequency="Quarterly"),
        original_key=DEMO_CLIENT["gstin"],
    )

    row = _read(master)[0]
    assert (row["legal_name"], row["client_email"], row["filing_frequency"]) == ("Renamed Ltd", "", "Quarterly")
    with pytest.raises(ValueError, match="gstin cannot be changed"):
        master_data.save_record(master_data.CLIENTS, _client(gstin=GSTIN_B), original_key=DEMO_CLIENT["gstin"])
    with pytest.raises(ValueError, match="client_code cannot be changed"):
        master_data.save_record(
            master_data.CLIENTS, _client(client_code="C1"), original_key=DEMO_CLIENT["gstin"]
        )
    with pytest.raises(ValueError, match="no longer exists"):
        master_data.save_record(master_data.CLIENTS, _client(), original_key=GSTIN_B)


def test_delete_record_removes_only_that_record_and_keeps_a_backup(workspace: Workspace) -> None:
    other = _client(client_code="C2", gstin=GSTIN_B)
    master = workspace.write_master(DEMO_CLIENT, other)

    master_data.delete_record(master_data.CLIENTS, DEMO_CLIENT["gstin"].lower())

    assert [row["client_code"] for row in _read(master)] == ["C2"]
    backups = list((workspace.data / "backups").glob("client_master_*.csv"))
    assert len(backups) == 1
    assert len(_read(backups[0])) == 2
    with pytest.raises(ValueError, match="no longer exists"):
        master_data.delete_record(master_data.CLIENTS, DEMO_CLIENT["gstin"])


def test_edit_keeps_extra_columns_in_the_file(workspace: Workspace) -> None:
    master = workspace.data / "client_master.csv"
    master.write_text(
        "client_code,legal_name,gstin,filing_frequency,client_email,client_whatsapp,notes\n"
        f"C999,Demo Ltd,{GSTIN_A},Monthly,,,keep me\n",
        encoding="utf-8",
    )

    master_data.save_record(
        master_data.CLIENTS,
        {"client_code": "C999", "legal_name": "Demo Renamed", "gstin": GSTIN_A},
        original_key=GSTIN_A,
    )

    row = _read(master)[0]
    assert (row["legal_name"], row["notes"]) == ("Demo Renamed", "keep me")
