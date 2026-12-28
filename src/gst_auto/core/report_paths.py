"""Single place that decides where generated reports/logs live, so the project root stays clean.

reports/
  <MM-YYYY>/            per-period outputs
    01_Intake/          pending_reminders_<period>.csv
    03_Hygiene/         all_hygiene_exceptions_<period>.csv
    04_GSTR1/           (no longer written; the frozen GSTR-1 files are in each client's 04_GSTR1_Snapshot folder)
    06_GSTR2B/          gstr2b_consolidated_summary_<period>.csv, vendor_itc_followup_<period>.csv
    09_GSTR3B/          gstr3b_challan_summary_<period>.csv, gstr3b_approvals_log_<period>.csv
    10_Dashboard/       practice_overview_<period>.xlsx
    notifications/      sent_*_log_<period>.csv (de-duplication logs of emails already sent)
  annual/<FY>/          filing_register, gst_notices_register, GSTR9 audit, notice SLA alert log
  system/               logs that are not tied to a period or FY
Per-client data stays under GST_Clients/; hand-maintained master data lives in data/
(client_master.csv, vendor_master.csv, opening_ledgers_*.csv); .env stays in the project root.
"""
from pathlib import Path

from gst_auto.core.workspace import REPORTS_ROOT as REPORTS_ROOT

INTAKE = "01_Intake"
HYGIENE = "03_Hygiene"
GSTR1 = "04_GSTR1"
GSTR2B = "06_GSTR2B"
GSTR3B = "09_GSTR3B"
DASHBOARD = "10_Dashboard"
NOTIFICATIONS = "notifications"


def _ensure(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def period_report(period: str, category: str, filename: str) -> Path:
    return _ensure(REPORTS_ROOT / period / category / filename)


def annual_report(financial_year: str, filename: str) -> Path:
    return _ensure(REPORTS_ROOT / "annual" / financial_year / filename)


def system_report(filename: str) -> Path:
    return _ensure(REPORTS_ROOT / "system" / filename)
