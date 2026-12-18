from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any, Literal

import pandas as pd
import pymupdf  # PyMuPDF
from google import genai
from google.genai import types
from PIL import Image
from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from gst_auto.core.exceptions_util import clear_intake_failure, record_intake_failure, resolve_intake_exceptions
from gst_auto.core.log_config import setup_logging
from gst_auto.core.workspace import CLIENTS_DIR

# ================= CONFIGURATION =================
BASE_DIR = CLIENTS_DIR
GEMINI_MODEL = "gemini-2.5-flash-lite"
API_DELAY_SECONDS = 6.0
SUPPORTED_EXTS = {".csv", ".xls", ".xlsx", ".pdf", ".jpg", ".jpeg", ".png"}

GSTIN_REGEX = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1}$")

CANONICAL_COLUMNS = [
    "record_hash", "client_gstin", "return_period", "supply_direction",
    "voucher_type", "invoice_no", "invoice_date", "counterparty_gstin",
    "pos_state_code", "hsn_sac", "taxable_value", "cgst", "sgst",
    "igst", "cess", "grand_total", "source_file"
]

HEADER_MAP = {
    "direction": "supply_direction",
    "type": "supply_direction",
    "transaction type": "supply_direction",
    "gstin/uin": "counterparty_gstin",
    "party gstin": "counterparty_gstin",
    "supplier gstin": "seller_gstin",
    "buyer gstin": "buyer_gstin",
    "recipient gstin": "buyer_gstin",
    "voucher no": "invoice_no",
    "invoice number": "invoice_no",
    "inv no": "invoice_no",
    "date": "invoice_date",
    "invoice date": "invoice_date",
    "place of supply": "pos_state_code",
    "pos": "pos_state_code",
    "hsn": "hsn_sac",
    "hsn/sac": "hsn_sac",
    "taxable amount": "taxable_value",
    "taxable val": "taxable_value",
    "total": "grand_total",
    "invoice value": "grand_total",
}

GST_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "voucher_type": {"type": "STRING", "description": "INV, CRN, or DBN"},
        "seller_gstin": {"type": "STRING", "description": "15-digit GSTIN of the supplier/issuer"},
        "buyer_gstin": {"type": "STRING", "description": "15-digit GSTIN of the recipient/billed-to party"},
        "invoice_no": {"type": "STRING"},
        "invoice_date": {"type": "STRING", "description": "YYYY-MM-DD format"},
        "pos_state_code": {"type": "STRING", "description": "2-digit Indian state code"},
        "hsn_sac": {"type": "STRING"},
        "taxable_value": {"type": "NUMBER"},
        "cgst": {"type": "NUMBER"},
        "sgst": {"type": "NUMBER"},
        "igst": {"type": "NUMBER"},
        "cess": {"type": "NUMBER"},
        "grand_total": {"type": "NUMBER"},
    },
    "required": ["invoice_no", "invoice_date", "taxable_value", "grand_total"],
}

EXTRACTION_PROMPT = """
Extract Indian GST invoice/receipt fields accurately from this document.
- voucher_type: 'INV' for Tax Invoice/Bill, 'CRN' for Credit Note, 'DBN' for Debit Note.
- seller_gstin: 15-character GSTIN of the vendor/supplier issuing the bill (empty string if absent).
- buyer_gstin: 15-character GSTIN of the customer/recipient being billed (empty string if B2C).
- pos_state_code: 2-digit state code from Place of Supply or recipient state (e.g., '33' for Tamil Nadu).
- Set missing tax values (cgst, sgst, igst, cess) to 0.
"""

_ai_client: genai.Client | None = None


def get_ai_client() -> genai.Client:
    """Create the Gemini client on first use so importing this module never needs an API key."""
    global _ai_client
    if _ai_client is None:
        if "GEMINI_API_KEY" not in os.environ:
            raise RuntimeError("Missing GEMINI_API_KEY environment variable. Set it before running.")
        _ai_client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    return _ai_client


def call_gemini_with_retry(image_path: Path | None = None, text_payload: str | None = None, retries: int = 3) -> dict[str, Any]:
    contents: list[types.PartUnionDict] = [EXTRACTION_PROMPT]
    img: Image.Image | None = None
    if image_path:
        img = Image.open(image_path)
        contents.append(img)
    elif text_payload:
        contents.append(text_payload)

    for attempt in range(1, retries + 1):
        try:
            time.sleep(API_DELAY_SECONDS)
            response = get_ai_client().models.generate_content(
                model=GEMINI_MODEL,
                contents=contents,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=GST_SCHEMA,
                    temperature=0.0,
                ),
            )
            if img:
                img.close()
            if response.text is None:
                raise TypeError("the JSON object must be str, bytes or bytearray, not NoneType")
            data: dict[str, Any] = json.loads(response.text)
            return data
        except Exception as exc:
            if "429" in str(exc) and attempt < retries:
                wait = 30 * attempt
                print(f"[Rate Limit] Sleeping {wait}s before retry {attempt}/{retries}...")
                time.sleep(wait)
            else:
                if img:
                    img.close()
                raise
    raise ValueError("retries must be at least 1")

def extract_from_file(file_path: Path) -> pd.DataFrame:
    ext = file_path.suffix.lower()
    if ext == ".csv":
        return pd.read_csv(file_path)
    if ext in {".xls", ".xlsx"}:
        engine: Literal["xlrd", "openpyxl"] = "xlrd" if ext == ".xls" else "openpyxl"
        return pd.read_excel(file_path, engine=engine)

    if ext == ".pdf":
        rows: list[dict[str, Any]] = []
        with pymupdf.open(file_path) as doc:
            for page_idx, page in enumerate(doc):
                text = page.get_text().strip()
                if len(text) > 50:
                    data = call_gemini_with_retry(text_payload=text)
                else:
                    pix = page.get_pixmap(dpi=250)
                    tmp_img = file_path.parent / f".tmp_{file_path.stem}_p{page_idx}.png"
                    pix.save(str(tmp_img))
                    try:
                        data = call_gemini_with_retry(image_path=tmp_img)
                    finally:
                        if tmp_img.exists():
                            tmp_img.unlink()
                rows.append(data)
        return pd.DataFrame(rows)

    if ext in {".jpg", ".jpeg", ".png"}:
        data = call_gemini_with_retry(image_path=file_path)
        return pd.DataFrame([data])

    raise ValueError(f"Unsupported extension: {ext}")

def classify_direction_and_counterparty(row: pd.Series[Any], file_hint: str) -> tuple[str, str]:
    def clean_gstin(val: object) -> str:
        s = "" if pd.isna(val) else str(val).strip().upper()
        return "" if s in {"NAN", "NONE", "NULL"} else s

    client_gstin = clean_gstin(row.get("client_gstin"))
    explicit_dir = "" if pd.isna(row.get("supply_direction")) else str(row.get("supply_direction")).strip().upper()
    seller = clean_gstin(row.get("seller_gstin"))
    buyer = clean_gstin(row.get("buyer_gstin"))
    cp = clean_gstin(row.get("counterparty_gstin"))

    if explicit_dir in {"SALE", "SALES", "OUTWARD"}:
        return "SALES", (cp or buyer)
    if explicit_dir in {"PURCHASE", "PURCHASES", "INWARD"}:
        return "PURCHASE", (cp or seller)

    if seller == client_gstin and buyer != client_gstin:
        return "SALES", buyer
    if buyer == client_gstin and seller != client_gstin:
        return "PURCHASE", seller

    if file_hint == "SALES":
        return "SALES", (cp or buyer)
    if file_hint == "PURCHASE":
        return "PURCHASE", (cp or seller)

    return "UNKNOWN", (cp or seller or buyer)

def make_hash(client_gstin: str, direction: str, cp_gstin: str, inv_no: str, period: str) -> str:
    clean_inv = re.sub(r"[^A-Z0-9]", "", str(inv_no).upper())
    raw_key = f"{client_gstin}|{direction}|{cp_gstin}|{clean_inv}|{period}"
    return hashlib.sha256(raw_key.encode()).hexdigest()[:16]

def validate_row(row: pd.Series[Any]) -> str:
    reasons: list[str] = []
    if row["supply_direction"] not in {"SALES", "PURCHASE"}:
        reasons.append("AMBIGUOUS_SUPPLY_DIRECTION")
    if not str(row["invoice_no"]).strip() or str(row["invoice_no"]).lower() == "nan":
        reasons.append("MISSING_INVOICE_NO")
    if pd.isna(row["invoice_date"]) or str(row["invoice_date"]) == "NaT":
        reasons.append("INVALID_DATE")
    if row["taxable_value"] <= 0:
        reasons.append("ZERO_OR_NEGATIVE_TAXABLE")

    cp_gstin = "" if pd.isna(row["counterparty_gstin"]) else str(row["counterparty_gstin"]).strip().upper()
    if cp_gstin in {"NAN", "NONE", "NULL"}:
        cp_gstin = ""
    if cp_gstin and not GSTIN_REGEX.match(cp_gstin):
        reasons.append("INVALID_GSTIN_FORMAT")

    calc_total = row["taxable_value"] + row["cgst"] + row["sgst"] + row["igst"] + row["cess"]
    if row["grand_total"] > 0 and abs(calc_total - row["grand_total"]) > 1.5:
        reasons.append(f"MATH_MISMATCH(calc={calc_total:.2f},doc={row['grand_total']:.2f})")

    return "; ".join(reasons)

def parse_context_from_path(file_path: Path) -> tuple[str, str, Path] | None:
    raw_dir = file_path.parent
    if raw_dir.name != "01_Raw_Uploads":
        return None
    period_dir = raw_dir.parent
    client_dir = period_dir.parent.parent
    parts = client_dir.name.split("_")
    client_gstin = parts[-1].strip().upper() if len(parts) >= 2 else "UNKNOWN_GSTIN"
    return client_gstin, period_dir.name, period_dir

def append_deduplicated_csv(csv_path: Path, new_df: pd.DataFrame, subset_col: str = "record_hash") -> None:
    if csv_path.exists():
        existing = pd.read_csv(csv_path, dtype=str)
        combined = pd.concat([existing, new_df.astype(str)], ignore_index=True)
    else:
        combined = new_df.astype(str)
    combined = combined.drop_duplicates(subset=[subset_col], keep="last")
    combined.to_csv(csv_path, index=False)

def parse_mixed_dates(series: pd.Series[Any]) -> pd.Series[str]:
    """Parses ISO YYYY-MM-DD without swapping month/day, and falls back to dayfirst=True for DD-MM-YYYY."""
    s = series.fillna("").astype(str).str.strip()
    iso_mask = s.str.match(r"^\d{4}-\d{2}-\d{2}$")
    parsed = pd.Series(pd.NaT, index=s.index, dtype="datetime64[ns]")
    parsed.loc[iso_mask] = pd.to_datetime(s.loc[iso_mask], format="%Y-%m-%d", errors="coerce")
    parsed.loc[~iso_mask] = pd.to_datetime(s.loc[~iso_mask], dayfirst=True, format="mixed", errors="coerce")
    formatted: pd.Series[str] = parsed.dt.strftime("%Y-%m-%d")
    return formatted

def process_single_file(file_path: Path) -> None:
    if not file_path.exists() or file_path.name.startswith(".") or file_path.suffix.lower() not in SUPPORTED_EXTS:
        return

    ctx = parse_context_from_path(file_path)
    if not ctx:
        return

    client_gstin, return_period, period_dir = ctx
    processed_dir = period_dir / "02_Processed"
    exceptions_dir = period_dir / "03_Exceptions"
    archive_dir = processed_dir / "raw_archive"
    processed_dir.mkdir(parents=True, exist_ok=True)
    exceptions_dir.mkdir(parents=True, exist_ok=True)
    archive_dir.mkdir(parents=True, exist_ok=True)

    fname_lower = file_path.name.lower()
    file_hint = "SALES" if "sale" in fname_lower else ("PURCHASE" if "purch" in fname_lower or "pur_" in fname_lower else "")

    print(f"[Processing] {client_gstin} | {return_period} | {file_path.name}")
    try:
        df = extract_from_file(file_path)
        df.columns = [HEADER_MAP.get(str(c).strip().lower(), str(c).strip().lower()) for c in df.columns]

        df["client_gstin"] = client_gstin
        df["return_period"] = return_period
        df["source_file"] = file_path.name
        def column(name: str, default: str | float) -> pd.Series[Any]:
            return df[name] if name in df.columns else pd.Series(default, index=df.index)

        df["voucher_type"] = column("voucher_type", "INV").fillna("INV").astype(str).str.upper().str.strip()
        df["invoice_no"] = column("invoice_no", "").fillna("").astype(str).str.strip()
        df["pos_state_code"] = column("pos_state_code", "").fillna("").astype(str).str.strip().str.zfill(2)
        df["hsn_sac"] = column("hsn_sac", "").fillna("").astype(str).str.strip()
        df["invoice_date"] = parse_mixed_dates(column("invoice_date", ""))

        for col in ["taxable_value", "cgst", "sgst", "igst", "cess", "grand_total"]:
            df[col] = pd.to_numeric(column(col, 0), errors="coerce").fillna(0.0)

        classified = df.apply(lambda r: classify_direction_and_counterparty(r, file_hint), axis=1)
        df["supply_direction"] = [c[0] for c in classified]
        df["counterparty_gstin"] = [c[1] for c in classified]

        df["record_hash"] = df.apply(
            lambda r: make_hash(r["client_gstin"], r["supply_direction"], r["counterparty_gstin"], r["invoice_no"], return_period),
            axis=1,
        )

        df["exception_reason"] = df.apply(validate_row, axis=1)
        clean_df = df[df["exception_reason"] == ""][CANONICAL_COLUMNS]
        exc_df = df[df["exception_reason"] != ""][[*CANONICAL_COLUMNS, "exception_reason"]]

        # A successful (re)run of this file supersedes its earlier failures/exceptions
        resolve_intake_exceptions(exceptions_dir, file_path.name, set(clean_df["record_hash"]))
        clear_intake_failure(exceptions_dir, file_path.name)

        if not clean_df.empty:
            append_deduplicated_csv(processed_dir / "canonical_ready.csv", clean_df)
        if not exc_df.empty:
            append_deduplicated_csv(exceptions_dir / "intake_exceptions.csv", exc_df)

        shutil.move(str(file_path), str(archive_dir / file_path.name))
        print(f"  -> Done: {len(clean_df)} clean, {len(exc_df)} exceptions")

    except Exception as exc:
        print(f"  -> [ERROR] Failed on {file_path.name}: {exc}")
        record_intake_failure(exceptions_dir, file_path.name, str(exc))
        shutil.move(str(file_path), str(exceptions_dir / f"FAILED_{file_path.name}"))

class IntakeEventHandler(FileSystemEventHandler):
    def on_created(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            time.sleep(1.5)
            process_single_file(Path(os.fsdecode(event.src_path)))

def sweep_existing_backlog() -> None:
    print("Sweeping existing files in 01_Raw_Uploads folders...")
    for raw_file in BASE_DIR.rglob("01_Raw_Uploads/*"):
        if raw_file.is_file():
            process_single_file(raw_file)

def main() -> None:
    setup_logging()
    get_ai_client()  # fail fast if GEMINI_API_KEY is missing
    BASE_DIR.mkdir(parents=True, exist_ok=True)
    sweep_existing_backlog()
    observer = Observer()
    observer.schedule(IntakeEventHandler(), str(BASE_DIR), recursive=True)
    observer.start()
    print(f"Watching {BASE_DIR} for incoming client files... (Press Ctrl+C to stop)")
    try:
        while True:
            time.sleep(5)
    except KeyboardInterrupt:
        observer.stop()
    observer.join()


if __name__ == "__main__":
    main()
