"""Tests for gst_auto.pipeline.setup_clients: folder provisioning from client_master.csv."""
from types import ModuleType

import pytest

from gst_auto.core import app_settings
from gst_auto.core.periods import fy_periods
from gst_auto.pipeline import setup_clients
from tests.sample_clients import Workspace

VALID_GSTIN = "33AABCT1234D1Z1"


@pytest.fixture
def sc(workspace: Workspace) -> ModuleType:
    return workspace.bind(setup_clients)


def client(code: str, gstin: str, name: str = "Some Client") -> dict[str, str]:
    return {**dict.fromkeys(
        ["client_code", "legal_name", "gstin", "filing_frequency", "client_email", "client_whatsapp"], ""),
        "client_code": code, "gstin": gstin, "legal_name": name}


@pytest.mark.parametrize("raw, expected", [
    ("c001", "C001"),
    ("  ab-12_x  ", "AB-12_X"),
    ("C 0/1*2", "C012"),
    ("!!!", ""),
    ("", ""),
])
def test_sanitize_code(raw: str, expected: str) -> None:
    assert setup_clients.sanitize_code(raw) == expected


def test_generate_folders_builds_full_tree(sc: ModuleType, workspace: Workspace, caplog: pytest.LogCaptureFixture) -> None:
    workspace.write_master()

    sc.generate_folders()

    root = workspace.clients / f"C999_{VALID_GSTIN}" / "2026-27"  # the financial year of the default period
    periods = fy_periods("2026-27")
    assert sorted(p.name for p in root.iterdir()) == sorted(periods)
    for period in periods:
        subs = sorted(p.name for p in (root / period).iterdir())
        assert subs == sorted(sc.SUBFOLDERS)

    out = caplog.text
    assert f"[OK] C999_{VALID_GSTIN} (Demo Engineering Pvt Ltd) -> {len(periods)} periods ready" in out
    assert "Provisioned folders for 1 clients" in out
    assert "Skipped invalid rows" not in out


def test_generate_folders_follows_the_default_period_and_can_be_given_a_year(sc: ModuleType, workspace: Workspace) -> None:
    workspace.write_master()
    app_settings.save({"default_period": "05-2027"})

    sc.generate_folders()
    sc.generate_folders("2024-25")

    root = workspace.clients / f"C999_{VALID_GSTIN}"
    assert sorted(p.name for p in root.iterdir()) == ["2024-25", "2027-28"]


def test_generate_folders_normalises_code_and_gstin_case(sc: ModuleType, workspace: Workspace) -> None:
    workspace.write_master(client(" c7 ", VALID_GSTIN.lower()))

    sc.generate_folders()

    assert (workspace.clients / f"C7_{VALID_GSTIN}").is_dir()


def test_generate_folders_skips_invalid_rows_and_reports_them(sc: ModuleType, workspace: Workspace, caplog: pytest.LogCaptureFixture) -> None:
    workspace.write_master(
        client("GOOD", VALID_GSTIN),
        client("BADGST", "NOT-A-GSTIN"),
        client("", VALID_GSTIN),
        client("!!!", VALID_GSTIN),
    )

    sc.generate_folders()

    assert [p.name for p in workspace.clients.iterdir()] == [f"GOOD_{VALID_GSTIN}"]
    out = caplog.text
    assert "Provisioned folders for 1 clients" in out
    assert "Skipped invalid rows:" in out
    assert "Row 3: BADGST | NOT-A-GSTIN -> Invalid client_code or 15-digit GSTIN" in out
    assert "Row 4:  | " + VALID_GSTIN in out
    assert "Row 5:  | " + VALID_GSTIN in out


def test_generate_folders_is_idempotent_and_keeps_existing_files(sc: ModuleType, workspace: Workspace) -> None:
    workspace.write_master()
    sc.generate_folders()
    marker = workspace.period_dir() / "01_Raw_Uploads" / "sales.csv"
    marker.write_text("keep me", encoding="utf-8")

    sc.generate_folders()

    assert marker.read_text(encoding="utf-8") == "keep me"


def test_generate_folders_requires_master_csv(sc: ModuleType) -> None:
    with pytest.raises(FileNotFoundError, match=r"client_master\.csv"):
        sc.generate_folders()
