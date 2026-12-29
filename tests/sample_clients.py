"""Test data shared by conftest.py and test modules (import from here, never from conftest)."""
import csv
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import TypeVar

import pandas as pd
import pytest

from gst_auto.pipeline import intake

M = TypeVar("M", bound=ModuleType)

DEMO_CLIENT: dict[str, str] = {
    "client_code": "C999",
    "legal_name": "Demo Engineering Pvt Ltd",
    "gstin": "33AABCT1234D1Z1",
    "filing_frequency": "Monthly",
    "client_email": "demo@example.com",
    "client_whatsapp": "919840099999",
    "turnover_band": "Up to 1.5 crore",
}

MASTER_COLUMNS = [
    "client_code", "legal_name", "gstin", "filing_frequency", "client_email", "client_whatsapp", "turnover_band",
]

SECOND_CLIENT: dict[str, str] = {
    **DEMO_CLIENT, "client_code": "C200", "legal_name": "Second Ltd", "gstin": "27AAPFU0939F1ZV",
}
HELD_VENDOR_GSTIN = "29AAACB1234C1Z5"
HELD_PERIOD = "11-2026"
HELD_COLUMNS = [*intake.CANONICAL_COLUMNS, *intake.EXCEPTION_EXTRA_COLUMNS, "exception_reason"]


def held_row(invoice_no: str = "INV-1", **overrides: str) -> dict[str, str]:
    """A bill held in 03_Exceptions (by default for DEMO_CLIENT, missing nothing but its reason)."""
    row = dict.fromkeys(HELD_COLUMNS, "")
    row.update(
        client_gstin=DEMO_CLIENT["gstin"], return_period=HELD_PERIOD, supply_direction="PURCHASE",
        voucher_type="INV", invoice_no=invoice_no, invoice_date="2026-11-05", counterparty_gstin=HELD_VENDOR_GSTIN,
        counterparty_name="Vendor", pos_state_code="33", hsn_sac="998311", taxable_value="1000", cgst="0",
        sgst="0", igst="180", cess="0", grand_total="1180", items_json="[]", source_file="bill.png",
        seller_gstin=HELD_VENDOR_GSTIN, buyer_gstin=DEMO_CLIENT["gstin"], exception_reason="MISSING_INVOICE_NO",
    )
    row.update(overrides)
    row["record_hash"] = intake.make_hash(
        row["client_gstin"], row["supply_direction"], row["counterparty_gstin"], row["invoice_no"], HELD_PERIOD
    )
    return row


@dataclass
class Workspace:
    """Throw-away workspace: temp dirs plus helpers to rebind module-level paths onto them."""

    root: Path
    data: Path
    clients: Path
    reports: Path
    monkeypatch: pytest.MonkeyPatch
    client: dict[str, str] = field(default_factory=lambda: DEMO_CLIENT)

    @property
    def patched(self) -> dict[str, Path]:
        return {
            "BASE_DIR": self.clients,
            "MASTER_CSV": self.data / "client_master.csv",
            "CLIENT_MASTER_CSV": self.data / "client_master.csv",
            "VENDOR_MASTER_CSV": self.data / "vendor_master.csv",
            "EIGHT_DIGIT_CSV": self.data / "hsn_eight_digit_prefixes.csv",
            "HSN_MASTER_JSON": self.data / "hsn_master.json",
            "SAC_MASTER_JSON": self.data / "sac_master.json",
            "ENV_FILE": self.root / ".env",
        }

    def bind(self, module: M) -> M:
        for name, value in self.patched.items():
            if hasattr(module, name):
                self.monkeypatch.setattr(module, name, value)
        return module

    def write_master(self, *clients: dict[str, str]) -> Path:
        master = self.patched["MASTER_CSV"]
        with open(master, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=MASTER_COLUMNS)
            writer.writeheader()
            writer.writerows(clients or [DEMO_CLIENT])
        return master

    def period_dir(
        self, client: dict[str, str] = DEMO_CLIENT, period: str = "11-2026", fy: str = "2026-27"
    ) -> Path:
        path = self.clients / f"{client['client_code']}_{client['gstin']}" / fy / period
        path.mkdir(parents=True, exist_ok=True)
        return path


def write_held(workspace: Workspace, client: dict[str, str], *rows: dict[str, str]) -> Path:
    """Write bills held back in the client's 03_Exceptions folder; returns that folder."""
    folder = workspace.period_dir(client) / "03_Exceptions"
    folder.mkdir(exist_ok=True)
    pd.DataFrame(rows, columns=HELD_COLUMNS).to_csv(folder / "intake_exceptions.csv", index=False)
    return folder
