"""Test data shared by conftest.py and test modules (import from here, never from conftest)."""
import csv
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import TypeVar

import pytest

M = TypeVar("M", bound=ModuleType)

DEMO_CLIENT: dict[str, str] = {
    "client_code": "C999",
    "legal_name": "Demo Engineering Pvt Ltd",
    "gstin": "33AABCT1234D1Z1",
    "filing_frequency": "Monthly",
    "client_email": "demo@example.com",
    "client_whatsapp": "919840099999",
}

MASTER_COLUMNS = ["client_code", "legal_name", "gstin", "filing_frequency", "client_email", "client_whatsapp"]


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
