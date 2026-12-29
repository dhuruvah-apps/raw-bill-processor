import csv
import json
import shutil
import sys
from pathlib import Path

import pandas as pd

from gst_auto.core import data_paths, report_paths
from gst_auto.core.log_config import setup_logging
from gst_auto.core.workspace import CLIENTS_DIR

MOD36_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
BASE_DIR = CLIENTS_DIR
MASTER_CSV = data_paths.data_file("client_master.csv")
FINANCIAL_YEAR = "2026-27"
DEFAULT_PERIOD = "11-2026"

DUMMY_CLIENT: dict[str, str] = {
    "client_code": "C999",
    "legal_name": "Kovai Demo Engineering Pvt Ltd",
    "gstin": "33AABCT1234D1Z5",
    "filing_frequency": "Monthly",
    "client_email": "demo.client@example.com",
    "client_whatsapp": "919840099999",
    "turnover_band": "Up to 1.5 crore",
}


def make_valid_gstin(prefix14: str) -> str:
    prefix14 = prefix14.strip().upper()[:14]
    total = 0
    for idx, ch in enumerate(prefix14):
        val = MOD36_CHARS.index(ch)
        quotient, remainder = divmod(val * (2 if idx % 2 != 0 else 1), 36)
        total += quotient + remainder
    return prefix14 + MOD36_CHARS[(36 - (total % 36)) % 36]

# Mathematically valid Mod-36 counterparty GSTINs for realistic hygiene testing
DUMMY_CLIENT["gstin"] = make_valid_gstin("33AABCT1234D1Z")
TN_BUYER_GSTIN = make_valid_gstin("33AAHCS5678E1Z")  # Intra-State Tamil Nadu (33)
KA_BUYER_GSTIN = make_valid_gstin("29AAACG7890F1Z") # Inter-State Karnataka (29)
TN_VENDOR_1 = make_valid_gstin("33AABCV1111G1Z")  # Matched in GSTR-2B
MH_VENDOR_2 = make_valid_gstin("27AABCM2222H1Z")  # Matched in GSTR-2B (Inter-State IGST)
TN_VENDOR_MISSING = make_valid_gstin("33AABCU3333J1Z")  # Intentionally omitted from GSTR-2B to test follow-up
DUMMY_VENDORS = {TN_VENDOR_1, MH_VENDOR_2, TN_VENDOR_MISSING}

def ensure_dummy_in_master() -> None:
    fieldnames = [
        "client_code", "legal_name", "gstin", "filing_frequency", "client_email", "client_whatsapp", "turnover_band",
    ]
    rows: list[dict[str, str]] = []
    if MASTER_CSV.exists():
        with open(MASTER_CSV, encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))

    if not any(r.get("gstin", "").strip().upper() == DUMMY_CLIENT["gstin"] for r in rows):
        rows.append(DUMMY_CLIENT)
        with open(MASTER_CSV, mode="w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)
        print(f"[OK] Added {DUMMY_CLIENT['client_code']} ({DUMMY_CLIENT['gstin']}) to client_master.csv")
    else:
        print(f"[OK] {DUMMY_CLIENT['client_code']} already present in client_master.csv")

def build_sample_files(period: str = DEFAULT_PERIOD) -> None:
    ensure_dummy_in_master()

    m_str, y_str = period.split("-")
    fp = f"{m_str}{y_str}"
    period_dir = BASE_DIR / f"{DUMMY_CLIENT['client_code']}_{DUMMY_CLIENT['gstin']}" / FINANCIAL_YEAR / period

    for sub in [
        "01_Raw_Uploads", "02_Processed", "03_Exceptions",
        "04_GSTR1_Snapshot", "05_GSTR2B_Input", "06_2B_Reconciliation",
        "07_GSTR3B_Draft", "08_Filed_Acknowledgments"
    ]:
        (period_dir / sub).mkdir(parents=True, exist_ok=True)

    # 1. Mock Outward Sales CSV (Covers B2B Intra, B2B Inter, B2C Small, and Credit Note)
    sales_file = period_dir / "01_Raw_Uploads" / f"sales_register_{period}.csv"
    sales_rows = [
        {
            "supply_direction": "SALES", "voucher_type": "INV",
            "invoice_no": "KDE/26-27/001", "invoice_date": f"{y_str}-{m_str}-05",
            "counterparty_gstin": TN_BUYER_GSTIN, "pos_state_code": "33",
            "hsn_sac": "8483", "taxable_value": 100000.00,
            "cgst": 9000.00, "sgst": 9000.00, "igst": 0.00, "cess": 0.00,
            "grand_total": 118000.00,
        },
        {
            "supply_direction": "SALES", "voucher_type": "INV",
            "invoice_no": "KDE/26-27/002", "invoice_date": f"{y_str}-{m_str}-12",
            "counterparty_gstin": KA_BUYER_GSTIN, "pos_state_code": "29",
            "hsn_sac": "7326", "taxable_value": 50000.00,
            "cgst": 0.00, "sgst": 0.00, "igst": 9000.00, "cess": 0.00,
            "grand_total": 59000.00,
        },
        {
            "supply_direction": "SALES", "voucher_type": "INV",
            "invoice_no": "KDE/26-27/003", "invoice_date": f"{y_str}-{m_str}-18",
            "counterparty_gstin": "", "pos_state_code": "33",
            "hsn_sac": "8483", "taxable_value": 20000.00,
            "cgst": 1800.00, "sgst": 1800.00, "igst": 0.00, "cess": 0.00,
            "grand_total": 23600.00,
        },
        {
            "supply_direction": "SALES", "voucher_type": "CRN",
            "invoice_no": "CN/26-27/001", "invoice_date": f"{y_str}-{m_str}-22",
            "counterparty_gstin": TN_BUYER_GSTIN, "pos_state_code": "33",
            "hsn_sac": "8483", "taxable_value": 10000.00,
            "cgst": 900.00, "sgst": 900.00, "igst": 0.00, "cess": 0.00,
            "grand_total": 11800.00,
        },
    ]
    with open(sales_file, mode="w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(sales_rows[0].keys()))
        writer.writeheader()
        writer.writerows(sales_rows)

    # 2. Mock Inward Purchases CSV (2 matched bills + 1 missing from GSTR-2B)
    purch_file = period_dir / "01_Raw_Uploads" / f"purchase_register_{period}.csv"
    purch_rows = [
        {
            "supply_direction": "PURCHASE", "voucher_type": "INV",
            "invoice_no": "V1/2026/104", "invoice_date": f"{y_str}-{m_str}-04",
            "counterparty_gstin": TN_VENDOR_1, "pos_state_code": "33",
            "hsn_sac": "7208", "taxable_value": 40000.00,
            "cgst": 3600.00, "sgst": 3600.00, "igst": 0.00, "cess": 0.00,
            "grand_total": 47200.00,
        },
        {
            "supply_direction": "PURCHASE", "voucher_type": "INV",
            "invoice_no": "MH-8892", "invoice_date": f"{y_str}-{m_str}-10",
            "counterparty_gstin": MH_VENDOR_2, "pos_state_code": "33",
            "hsn_sac": "8504", "taxable_value": 30000.00,
            "cgst": 0.00, "sgst": 0.00, "igst": 5400.00, "cess": 0.00,
            "grand_total": 35400.00,
        },
        {
            "supply_direction": "PURCHASE", "voucher_type": "INV",
            "invoice_no": "UNFILED-77", "invoice_date": f"{y_str}-{m_str}-19",
            "counterparty_gstin": TN_VENDOR_MISSING, "pos_state_code": "33",
            "hsn_sac": "3926", "taxable_value": 15000.00,
            "cgst": 1350.00, "sgst": 1350.00, "igst": 0.00, "cess": 0.00,
            "grand_total": 17700.00,
        },
    ]
    with open(purch_file, mode="w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(purch_rows[0].keys()))
        writer.writeheader()
        writer.writerows(purch_rows)

    # 3. Mock Portal GSTR-2B JSON (Includes Vendor 1 & Vendor 2, omits Vendor 3)
    g2b_file = period_dir / "05_GSTR2B_Input" / f"GSTR2B_{DUMMY_CLIENT['gstin']}_{fp}.json"
    g2b_payload = {
        "data": {
            "gstin": DUMMY_CLIENT["gstin"],
            "rtnprd": fp,
            "docdata": {
                "b2b": [
                    {
                        "ctin": TN_VENDOR_1,
                        "trdnm": "Chennai Steel & Alloys",
                        "inv": [
                            {
                                "inum": "V1/2026/104",
                                "dt": f"04-{m_str}-{y_str}",
                                "val": 47200.00,
                                "itcavl": "Y",
                                "items": [{"rt": 18, "txval": 40000.00, "igst": 0.0, "cgst": 3600.0, "sgst": 3600.0, "cess": 0.0}],
                            }
                        ],
                    },
                    {
                        "ctin": MH_VENDOR_2,
                        "trdnm": "Pune Switchgear Components",
                        "inv": [
                            {
                                "inum": "MH-8892",
                                "dt": f"10-{m_str}-{y_str}",
                                "val": 35400.00,
                                "itcavl": "Y",
                                "items": [{"rt": 18, "txval": 30000.00, "igst": 5400.0, "cgst": 0.0, "sgst": 0.0, "cess": 0.0}],
                            }
                        ],
                    },
                ],
                "cdnr": [],
            },
        }
    }
    g2b_file.write_text(json.dumps(g2b_payload, indent=2), encoding="utf-8")

    print(f"\n[TEST DATA READY] Dummy client {DUMMY_CLIENT['client_code']} provisioned for {period}:")
    print(f"  1. Sales CSV   : {sales_file} (4 rows -> Net Outward Tax: Rs. 28,800.00)")
    print(f"  2. Purchase CSV: {purch_file} (3 rows -> Books ITC: Rs. 15,300.00)")
    print(f"  3. GSTR-2B JSON: {g2b_file} (2 matched bills -> Eligible ITC: Rs. 12,600.00 | Held ITC: Rs. 2,700.00)")
    print(f"  -> Expected Net GSTR-3B Cash Payable after Sec 49A/49B Set-Off: Rs. 16,200.00\n")

def scrub_csv_for_dummy(csv_path: Path) -> bool:
    if not csv_path.exists():
        return False
    try:
        df = pd.read_csv(csv_path, dtype=str)
        if df.empty:
            return False
        orig_len = len(df)
        for col in ["gstin", "client_gstin"]:
            if col in df.columns:
                df = df[df[col].fillna("").str.strip().str.upper() != DUMMY_CLIENT["gstin"]]
        if "client_code" in df.columns:
            df = df[df["client_code"].fillna("").str.strip().str.upper() != DUMMY_CLIENT["client_code"]]
        if "supplier_gstin" in df.columns and csv_path.name == "vendor_master.csv":
            df = df[~df["supplier_gstin"].fillna("").str.strip().str.upper().isin(DUMMY_VENDORS)]

        if len(df) != orig_len:
            df.to_csv(csv_path, index=False)
            return True
    except Exception:
        pass
    return False

def cleanup_test_artifacts() -> None:
    code = DUMMY_CLIENT["client_code"]
    print(f"\n=== Cleaning Up All Test Artifacts for {code} ===\n")

    # 1. Remove ALL matching C999_* folders inside GST_Clients (regardless of GSTIN suffix)
    removed_dirs = 0
    if BASE_DIR.exists():
        for folder in BASE_DIR.glob(f"{code}_*"):
            if folder.is_dir():
                shutil.rmtree(folder)
                print(f"[REMOVED] Folder tree: {folder}")
                removed_dirs += 1
    if removed_dirs == 0:
        print(f"[SKIP] No {code}_* folders found in {BASE_DIR}")

    # 2. Scrub dummy client rows from data/ master CSVs and all generated report CSVs (reports/)
    cleaned_csvs = 0
    csv_files = list(data_paths.DATA_DIR.glob("*.csv")) + list(report_paths.REPORTS_ROOT.rglob("*.csv"))
    for csv_file in csv_files:
        if scrub_csv_for_dummy(csv_file):
            print(f"[SCRUBBED] Removed {code} rows from {csv_file.name}")
            cleaned_csvs += 1

    print(f"\n[Cleanup Complete] Removed {removed_dirs} folder(s) and scrubbed {cleaned_csvs} CSV file(s).\n")


def main() -> None:
    setup_logging()
    if "--cleanup-test" in sys.argv:
        cleanup_test_artifacts()
    else:
        target_period = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("--") else DEFAULT_PERIOD
        build_sample_files(target_period)


if __name__ == "__main__":
    main()
