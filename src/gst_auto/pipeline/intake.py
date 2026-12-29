from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Literal, TypeGuard

import numpy as np
import pandas as pd
import pymupdf  # PyMuPDF
from google import genai
from google.genai import types
from PIL import Image
from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from gst_auto.core.exceptions_util import clear_intake_failure, record_intake_failure, resolve_intake_exceptions
from gst_auto.core.gstin import VALID_STATE_CODES, repair_gstin
from gst_auto.core.log_config import setup_logging
from gst_auto.core.workspace import CLIENTS_DIR
from gst_auto.models import Bill
from gst_auto.pipeline.bill_checks import client_match, review_notes
from gst_auto.pipeline.image_prep import prepare_image
from gst_auto.pipeline.invoice_pages import as_invoice_list, merge_pages

# ================= CONFIGURATION =================
BASE_DIR = CLIENTS_DIR
GEMINI_MODEL = "gemini-3.5-flash-lite"
API_DELAY_SECONDS = 6.0
SUPPORTED_EXTS = {".csv", ".xls", ".xlsx", ".pdf", ".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".webp"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".webp"}

GSTIN_REGEX = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1}$")

ITEM_GST_HINTS = [
    ("cake", "1905", 5.0),
    ("candle", "3406", 18.0),
    ("balloon", "9505", 18.0),
    ("ballons", "9505", 18.0),
    ("chocolate", "1806", 18.0),
    ("pepsi", "2202", 28.0),
    ("sprite", "2202", 28.0),
    ("mask", "9505", 18.0),
    ("samosa", "1905", 5.0),
    ("snack", "1905", 5.0),
    ("delivery", "9967", 18.0),
    ("consulting", "9983", 18.0),
    ("software", "9983", 18.0),
    ("service", "9983", 18.0),
]

CANONICAL_COLUMNS = [
    "record_hash", "client_gstin", "return_period", "supply_direction",
    "voucher_type", "invoice_no", "invoice_date", "counterparty_gstin",
    "counterparty_name", "pos_state_code", "hsn_sac", "taxable_value",
    "cgst", "sgst", "igst", "cess", "grand_total", "items_json", "source_file",
    "review_notes", "original_invoice_no", "original_invoice_date", "against_b2cl",
]
# Kept with held bills (not with processed ones) so an operator can see who is on the bill and move it to
# the right client when it was dropped into the wrong folder.
EXCEPTION_EXTRA_COLUMNS = ["seller_gstin", "buyer_gstin", "seller_name", "buyer_name"]

HEADER_MAP = {
    "direction": "supply_direction",
    "type": "supply_direction",
    "transaction type": "supply_direction",
    "gstin/uin": "counterparty_gstin",
    "party gstin": "counterparty_gstin",
    "supplier gstin": "seller_gstin",
    "buyer gstin": "buyer_gstin",
    "recipient gstin": "buyer_gstin",
    "party name": "counterparty_name",
    "vendor name": "counterparty_name",
    "customer name": "counterparty_name",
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

INVOICE_SCHEMA: types.Schema = types.Schema.model_validate({
    "type": "OBJECT",
    "properties": {
        "is_continuation": {
            "type": "BOOLEAN",
            "description": "True when this is the continuation of the previous page's invoice: it has no "
                           "invoice header of its own, only more line items and/or the totals",
        },
        "voucher_type": {"type": "STRING", "description": "INV, CRN, or DBN"},
        "seller_gstin": {"type": "STRING", "description": "15-digit GSTIN of the supplier/issuer"},
        "buyer_gstin": {"type": "STRING", "description": "15-digit GSTIN of the recipient/billed-to party"},
        "counterparty_name": {"type": "STRING", "description": "Vendor/customer legal name from the bill"},
        "seller_name": {"type": "STRING", "description": "Supplier/issuer name printed on the bill"},
        "buyer_name": {"type": "STRING", "description": "Customer/recipient name printed on the bill"},
        "supply_direction": {"type": "STRING", "description": "SALES for sales/order documents, PURCHASE for purchase bills"},
        "invoice_no": {"type": "STRING"},
        "invoice_date": {"type": "STRING", "description": "YYYY-MM-DD format"},
        "original_invoice_no": {
            "type": "STRING",
            "description": "Credit or debit note only: the number of the invoice the note refers to, as printed",
        },
        "original_invoice_date": {
            "type": "STRING",
            "description": "Credit or debit note only: the date of the invoice the note refers to, YYYY-MM-DD",
        },
        "pos_state_code": {"type": "STRING", "description": "2-digit Indian state code"},
        "place_of_supply_printed": {"type": "BOOLEAN", "description": "True only when a state/place of supply is printed"},
        "hsn_sac": {"type": "STRING"},
        "tax_rate": {"type": "NUMBER", "description": "Combined GST rate percentage, if printed"},
        "taxable_value": {"type": "NUMBER"},
        "discount": {"type": "NUMBER", "description": "Printed discount or adjustment, if present"},
        "cgst": {"type": "NUMBER"},
        "sgst": {"type": "NUMBER"},
        "igst": {"type": "NUMBER"},
        "cess": {"type": "NUMBER"},
        "grand_total": {"type": "NUMBER"},
        "items": {
            "type": "ARRAY",
            "description": "Bill line items. Extract every item visible on the bill.",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "item_description": {"type": "STRING"},
                    "hsn_sac": {"type": "STRING"},
                    "quantity": {"type": "NUMBER"},
                    "unit": {"type": "STRING"},
                    "rate": {"type": "NUMBER"},
                    "taxable_value": {"type": "NUMBER"},
                    "tax_rate": {"type": "NUMBER"},
                    "cgst": {"type": "NUMBER"},
                    "sgst": {"type": "NUMBER"},
                    "igst": {"type": "NUMBER"},
                    "cess": {"type": "NUMBER"},
                },
            },
        },
    },
    "required": ["invoice_no", "invoice_date", "items", "is_continuation"],
})

# The model returns every invoice it sees: a page can hold several bills, and an invoice can run over pages.
GST_SCHEMA: types.Schema = types.Schema.model_validate({
    "type": "OBJECT",
    "properties": {
        "invoices": {
            "type": "ARRAY",
            "description": "Every separate bill/invoice on this page, in reading order. Empty if the page "
                           "has no bill on it (blank page, terms and conditions, cover sheet).",
            "items": INVOICE_SCHEMA,
        },
    },
    "required": ["invoices"],
})

EXTRACTION_PROMPT = """
Extract Indian GST invoice/receipt fields accurately from this document page.
- Return one entry in `invoices` for each separate bill on the page. Never merge two different bills, and
  never split one bill into several entries. Return an empty list when the page has no bill on it.
- A bill may continue from the previous page or onto the next ('Page 2 of 3', items table continuing, totals
  on the last page). For a page that continues the previous page's bill, set is_continuation to true, leave
  the header fields (invoice_no, invoice_date, GSTINs, names) empty unless printed on this page, and list only
  the items visible on this page. For a bill that is cut off at the bottom of the page, return what is visible.
- invoice_no and invoice_date: copy them exactly as printed. Leave them empty when not visible on this page.
- voucher_type: 'INV' for Tax Invoice/Bill, 'CRN' for Credit Note, 'DBN' for Debit Note.
- original_invoice_no and original_invoice_date: only for a credit or debit note, the number and date of the
  invoice it refers to, exactly as printed. Leave them empty when the note does not name an invoice.
- seller_gstin: 15-character GSTIN of the vendor/supplier issuing the bill (empty string if absent).
- buyer_gstin: 15-character GSTIN of the customer/recipient being billed (empty string if B2C).
- counterparty_name: vendor/customer legal name printed on the bill.
- seller_name: supplier/issuer name printed on the bill.
- buyer_name: customer/recipient name printed on the bill.
- supply_direction: 'SALES' for sales/order documents, 'PURCHASE' for purchase bills.
- pos_state_code: 2-digit state code from Place of Supply or recipient state (e.g., '33' for Tamil Nadu).
- place_of_supply_printed: true only when a state or place of supply is printed. Otherwise false.
- items: extract each bill line item. Infer hsn_sac only when the description clearly maps to a standard code.
- Use bill totals and tax rates to fill missing tax values. Do not invent a tax rate or HSN/SAC.
- Extract a printed discount separately. If no discount is printed, leave it at zero.
- Preserve a printed zero tax value as zero; leave unavailable values empty.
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


def _image_part(image: Image.Image) -> types.Part:
    """The image as a PNG part, which is what the SDK itself sends for an image that has no source file."""
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return types.Part.from_bytes(data=buffer.getvalue(), mime_type="image/png")


def call_gemini_with_retry(
    image_path: Path | None = None,
    text_payload: str | None = None,
    retries: int = 3,
    page_label: str = "",
) -> dict[str, Any]:
    """Read one page or image. The result is ``{"invoices": [...]}``; `page_label` ("page 2 of 3") helps the
    model recognise a continuation page."""
    prompt = EXTRACTION_PROMPT + (f"\nThis is {page_label} of a multi-page document.\n" if page_label else "")
    parts: list[types.Part] = [types.Part(text=prompt)]
    if image_path:
        with Image.open(image_path) as source:
            prepared = prepare_image(source)
        try:
            parts.append(_image_part(prepared))
        finally:
            prepared.close()
    elif text_payload:
        parts.append(types.Part(text=text_payload))
    contents = [types.Content(role="user", parts=parts)]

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
        pages: list[list[dict[str, Any]]] = []
        with pymupdf.open(file_path) as doc:
            for page_idx, page in enumerate(doc):
                label = _page_label(page_idx, len(doc))
                text = page.get_text().strip()
                if len(text) > 50:
                    data = call_gemini_with_retry(text_payload=text, page_label=label)
                else:
                    pix = page.get_pixmap(dpi=250)
                    tmp_img = file_path.parent / f".tmp_{file_path.stem}_p{page_idx}.png"
                    pix.save(str(tmp_img))
                    try:
                        data = call_gemini_with_retry(image_path=tmp_img, page_label=label)
                    finally:
                        if tmp_img.exists():
                            tmp_img.unlink()
                pages.append(as_invoice_list(data))
        return _invoices_frame(pages)

    if ext in IMAGE_EXTS and ext not in {".tif", ".tiff"}:
        data = call_gemini_with_retry(image_path=file_path)
        return _invoices_frame([as_invoice_list(data)])

    if ext in {".tif", ".tiff"}:
        tiff_pages: list[list[dict[str, Any]]] = []
        with Image.open(file_path) as img:
            frames = getattr(img, "n_frames", 1)
            for frame_idx in range(frames):
                img.seek(frame_idx)
                tmp_img = file_path.parent / f".tmp_{file_path.stem}_p{frame_idx}.png"
                img.convert("RGB").save(tmp_img)
                try:
                    data = call_gemini_with_retry(
                        image_path=tmp_img, page_label=_page_label(frame_idx, frames)
                    )
                    tiff_pages.append(as_invoice_list(data))
                finally:
                    tmp_img.unlink(missing_ok=True)
        return _invoices_frame(tiff_pages)

    raise ValueError(f"Unsupported extension: {ext}")


def _page_label(index: int, total: int) -> str:
    """Hint for the model on multi-page files; empty for a single page."""
    return f"page {index + 1} of {total}" if total > 1 else ""


def _invoices_frame(pages: list[list[dict[str, Any]]]) -> pd.DataFrame:
    """One row per invoice, joining the pages of an invoice that runs over several pages."""
    invoices = merge_pages(pages)
    found = sum(len(page) for page in pages)
    if len(pages) > 1:
        print(f"  -> {len(pages)} pages: {found} invoice part(s) joined into {len(invoices)} invoice(s)")
    return pd.DataFrame(invoices)

def _is_float(value: object) -> TypeGuard[float | np.floating[Any]]:
    return isinstance(value, float | np.floating)


def _is_missing(value: object) -> bool:
    """True for None, NaN, NaT and pd.NA: what pandas treats as a missing value.

    pd.isna() answers with an array for some inputs, which makes it unusable as a plain yes/no test.
    """
    if value is None or value is pd.NaT or value is pd.NA:
        return True
    return _is_float(value) and bool(np.isnan(value))


def _is_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def _is_str_dict(value: object) -> TypeGuard[dict[str, Any]]:
    return isinstance(value, dict)


def _rows(frame: pd.DataFrame) -> list[pd.Series[Any]]:
    """The rows of a frame as Series (iterrows is deprecated, and DataFrame.apply hides the row type)."""
    return [frame.iloc[position] for position in range(len(frame))]


def _bill(row: pd.Series[Any]) -> Bill:
    return Bill.from_row({str(key): value for key, value in row.items()})


def _party_name(row: pd.Series[Any]) -> str:
    """The other party's name: the buyer's on a sale, the seller's on a purchase, else what was extracted."""
    direction, buyer, seller = row["supply_direction"], row["buyer_name"], row["seller_name"]
    if direction == "SALES" and buyer:
        return str(buyer)
    if direction == "PURCHASE" and seller:
        return str(seller)
    return str(row["counterparty_name"])


def classify_direction_and_counterparty(row: pd.Series[Any], file_hint: str) -> tuple[str, str]:
    def clean_gstin(val: object) -> str:
        s = "" if _is_missing(val) else str(val).strip().upper()
        return "" if s in {"NAN", "NONE", "NULL"} else s

    client_gstin = clean_gstin(row.get("client_gstin"))
    explicit_dir = "" if _is_missing(row.get("supply_direction")) else str(row.get("supply_direction")).strip().upper()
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

    wrong_client, _ = client_match(_bill(row))
    if wrong_client:
        reasons.append(wrong_client)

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
        column_order = [*new_df.columns, *(col for col in existing.columns if col not in new_df.columns)]
        combined = combined.reindex(columns=column_order)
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

def _clean_text(value: object) -> str:
    if _is_missing(value):
        return ""
    text = str(value).strip()
    return "" if text.upper() in {"NAN", "NONE", "NULL"} else text

def _number(value: object) -> float:
    if _is_missing(value) or str(value).strip() == "":
        return 0.0
    number = pd.to_numeric(str(value), errors="coerce")
    return float(number) if pd.notna(number) else 0.0

def _is_true(value: object) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"true", "1", "yes"}

def infer_hsn_sac(description: object) -> str:
    text = _clean_text(description).lower()
    for hint, hsn_sac, _ in ITEM_GST_HINTS:
        if hint in text:
            return hsn_sac
    return ""

def infer_tax_rate(description: object) -> float:
    text = _clean_text(description).lower()
    for hint, _, tax_rate in ITEM_GST_HINTS:
        if hint in text:
            return tax_rate
    return 0.0

def _item_taxable(item: dict[str, Any]) -> float:
    taxable = _number(item.get("taxable_value"))
    if taxable <= 0:
        taxable = _number(item.get("quantity")) * _number(item.get("rate"))
    return taxable

def gstin_state_code(gstin: object) -> str:
    clean = _clean_text(gstin).upper()
    return clean[:2] if len(clean) >= 2 and clean[:2].isdigit() else ""

def _items_from_row(row: pd.Series[Any]) -> list[dict[str, Any]]:
    items: object = row.get("items")
    if _is_list(items):
        parsed = [dict(item) for item in items if _is_str_dict(item)]
        if parsed:
            for item in parsed:
                item["taxable_value"] = _item_taxable(item)
            return parsed

    taxable = _number(row.get("taxable_value"))
    return [{
        "item_description": _clean_text(row.get("counterparty_name")) or "Bill item",
        "hsn_sac": _clean_text(row.get("hsn_sac")),
        "taxable_value": taxable,
        "tax_rate": _number(row.get("tax_rate")),
        "cgst": _number(row.get("cgst")),
        "sgst": _number(row.get("sgst")),
        "igst": _number(row.get("igst")),
        "cess": _number(row.get("cess")),
    }]

def enrich_bill_row(row: pd.Series[Any], client_gstin: str) -> pd.Series[Any]:
    """Fill deterministic fields from GSTINs, bill totals and extracted line items."""
    enriched = row.copy()
    client_state = gstin_state_code(client_gstin)
    counterparty_gstin = _clean_text(row.get("counterparty_gstin")).upper()
    pos_state = _clean_text(row.get("pos_state_code"))
    if not _is_true(row.get("place_of_supply_printed")):
        # Not printed: the recipient's location. For a sale to a registered buyer that is the buyer's state; for a
        # purchase, or a sale to an unregistered buyer, it is the client's own state.
        buyer_state = gstin_state_code(counterparty_gstin) if _clean_text(row.get("supply_direction")) == "SALES" else ""
        pos_state = buyer_state if buyer_state in VALID_STATE_CODES else client_state
    elif not pos_state:
        pos_state = gstin_state_code(counterparty_gstin) or client_state
    elif pos_state.isdigit():
        pos_state = pos_state.zfill(2)
    enriched["pos_state_code"] = pos_state

    items = _items_from_row(row)
    guessed: list[str] = []  # items whose GST rate or HSN/SAC came from the item name, not from the bill
    hsn_sac = _clean_text(row.get("hsn_sac"))
    hsn_guessed = False
    if not hsn_sac:
        hsn_sac = next((_clean_text(item.get("hsn_sac")) for item in items if _clean_text(item.get("hsn_sac"))), "")
    if not hsn_sac:
        hsn_sac = next((infer_hsn_sac(item.get("item_description")) for item in items if infer_hsn_sac(item.get("item_description"))), "")
        hsn_guessed = bool(hsn_sac)
    enriched["hsn_sac"] = hsn_sac

    taxable = _number(row.get("taxable_value"))
    if taxable <= 0:
        taxable = sum(_number(item.get("taxable_value")) for item in items)
    enriched["taxable_value"] = taxable

    tax_values = {name: _number(row.get(name)) for name in ["cgst", "sgst", "igst", "cess"]}
    grand_total = _number(row.get("grand_total"))
    discount = _number(row.get("discount"))
    tax_rate = _number(row.get("tax_rate"))
    if tax_rate <= 0:
        tax_rate = next((_number(item.get("tax_rate")) for item in items if _number(item.get("tax_rate")) > 0), 0.0)
    if sum(tax_values.values()) == 0 and taxable > 0:
        item_tax = 0.0
        for item in items:
            item_rate = _number(item.get("tax_rate")) or infer_tax_rate(item.get("item_description")) or tax_rate
            item_taxable = _number(item.get("taxable_value"))
            if item_rate > 0 and item_taxable > 0:
                item_tax += item_taxable * item_rate / 100
        if item_tax > 0:
            if pos_state == client_state:
                tax_values["cgst"] = item_tax / 2
                tax_values["sgst"] = item_tax / 2
            else:
                tax_values["igst"] = item_tax
        elif grand_total > taxable:
            inferred_tax = grand_total - taxable
            if pos_state == client_state:
                tax_values["cgst"] = inferred_tax / 2
                tax_values["sgst"] = inferred_tax / 2
            else:
                tax_values["igst"] = inferred_tax

    for name, value in tax_values.items():
        enriched[name] = value
    expected_total = taxable - discount + sum(tax_values.values())
    if grand_total <= 0 or (discount <= 0 and abs(grand_total - expected_total) > 1.5):
        grand_total = expected_total
    enriched["grand_total"] = grand_total

    for item in items:
        item.setdefault("item_description", "Bill item")
        item["item_description"] = _clean_text(item.get("item_description")) or "Bill item"
        description = item["item_description"]
        printed_hsn, printed_rate = _clean_text(item.get("hsn_sac")), _number(item.get("tax_rate"))
        hinted_hsn = "" if printed_hsn else infer_hsn_sac(description)
        hinted_rate = 0.0 if printed_rate else infer_tax_rate(description)
        item["hsn_sac"] = printed_hsn or hinted_hsn or hsn_sac
        item["taxable_value"] = _item_taxable(item)
        item["tax_rate"] = printed_rate or hinted_rate or tax_rate
        if hinted_hsn or hinted_rate or (hsn_guessed and not printed_hsn):
            guessed.append(description)
        for name in ["cgst", "sgst", "igst", "cess"]:
            item[name] = _number(item.get(name))
    enriched["items_json"] = json.dumps(items, ensure_ascii=False, default=str)
    enriched["guessed_items"] = "; ".join(dict.fromkeys(guessed))
    return enriched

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
        if df.empty:
            raise ValueError("No invoice was found in this file.")
        df.columns = [HEADER_MAP.get(str(c).strip().lower(), str(c).strip().lower()) for c in df.columns]

        df["client_gstin"] = client_gstin
        df["return_period"] = return_period
        df["source_file"] = file_path.name
        def column(name: str, default: str | float) -> pd.Series[Any]:
            return df[name] if name in df.columns else pd.Series(default, index=df.index)

        df["voucher_type"] = column("voucher_type", "INV").fillna("INV").astype(str).str.upper().str.strip()
        df["invoice_no"] = column("invoice_no", "").fillna("").astype(str).str.strip()
        df["counterparty_name"] = column("counterparty_name", "").fillna("").astype(str).str.strip()
        df["seller_name"] = column("seller_name", "").fillna("").astype(str).str.strip()
        df["buyer_name"] = column("buyer_name", "").fillna("").astype(str).str.strip()
        df["pos_state_code"] = column("pos_state_code", "").fillna("").astype(str).str.strip()
        if "place_of_supply_printed" in df.columns:
            df["place_of_supply_printed"] = column("place_of_supply_printed", False).fillna(df["pos_state_code"].ne(""))
        else:
            df["place_of_supply_printed"] = df["pos_state_code"].ne("")
        df["hsn_sac"] = column("hsn_sac", "").fillna("").astype(str).str.strip()
        df["invoice_date"] = parse_mixed_dates(column("invoice_date", ""))
        df["original_invoice_no"] = column("original_invoice_no", "").fillna("").astype(str).str.strip()
        df["original_invoice_date"] = parse_mixed_dates(column("original_invoice_date", ""))
        flag = column("against_b2cl", "").fillna("").astype(str).str.strip().str.upper().str[:1]
        df["against_b2cl"] = flag.where(flag.isin(["Y", "N"]), "")

        for col in ["taxable_value", "cgst", "sgst", "igst", "cess", "grand_total"]:
            df[col] = pd.to_numeric(column(col, 0).tolist(), errors="coerce")

        classified = [classify_direction_and_counterparty(row, file_hint) for row in _rows(df)]
        df["supply_direction"] = [direction for direction, _ in classified]
        repaired = [repair_gstin(counterparty) for _, counterparty in classified]
        df["counterparty_gstin"] = [gstin for gstin, _ in repaired]
        gstin_notes = [note for _, note in repaired]
        df["counterparty_name"] = [_party_name(row) for row in _rows(df)]

        def enrich(row: pd.Series[Any]) -> pd.Series[Any]:
            return enrich_bill_row(row, client_gstin)

        df = df.apply(enrich, axis=1)

        df["record_hash"] = [
            make_hash(row["client_gstin"], row["supply_direction"], row["counterparty_gstin"], row["invoice_no"], return_period)
            for row in _rows(df)
        ]

        df["review_notes"] = [
            review_notes(_bill(row), gstin_note)
            for row, gstin_note in zip(_rows(df), gstin_notes, strict=True)
        ]
        df["exception_reason"] = df.apply(validate_row, axis=1)
        for extra in EXCEPTION_EXTRA_COLUMNS:
            if extra not in df.columns:
                df[extra] = ""
        clean_df = df[df["exception_reason"] == ""][CANONICAL_COLUMNS]
        exc_df = df[df["exception_reason"] != ""][[*CANONICAL_COLUMNS, *EXCEPTION_EXTRA_COLUMNS, "exception_reason"]]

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

def retry_failed_files() -> int:
    """Restore failed bill copies to raw uploads and process them again."""
    failed_copies = sorted(
        failed
        for exc_dir in BASE_DIR.rglob("03_Exceptions")
        if exc_dir.is_dir()
        for failed in exc_dir.glob("FAILED_*")
        if failed.is_file()
    )
    if not failed_copies:
        print("No failed bill files to retry.")
        return 0

    remaining = 0
    for failed_copy in failed_copies:
        original_name = failed_copy.name.removeprefix("FAILED_")
        raw_dir = failed_copy.parent.parent / "01_Raw_Uploads"
        raw_file = raw_dir / original_name
        if raw_file.exists():
            print(f"  -> [ERROR] Cannot retry {original_name}: a raw upload with that name already exists")
            remaining += 1
            continue

        raw_dir.mkdir(parents=True, exist_ok=True)
        shutil.move(str(failed_copy), str(raw_file))
        process_single_file(raw_file)
        if failed_copy.exists():
            remaining += 1

    print(f"Retry complete: {len(failed_copies) - remaining} succeeded, {remaining} still failed")
    return remaining


def main(argv: list[str] | None = None) -> int:
    setup_logging()
    args = list(sys.argv[1:] if argv is None else argv)
    if "--retry-failed" in args:
        return 1 if retry_failed_files() else 0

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
    return 0


if __name__ == "__main__":
    sys.exit(main())
