"""The GSTR-1 JSON for one client and period, built from the client's approved sales.

It follows the structure of the GST offline utility's JSON (version GST3.2.5): Table 4 (``b2b``), 5 (``b2cl``),
7 (``b2cs``), 9B (``cdnr``, ``cdnur``), 12 (``hsn``, split into ``hsn_b2b`` and ``hsn_b2c``) and 13 (``doc_issue``).
Exports, SEZ supplies, nil-rated or exempt supplies, reverse charge, advances and amendments are not built.

A bill that cannot be reported correctly (an invoice number the portal rejects, a tax that is not a GST rate, line
items that do not add up to the bill) is refused with a message naming it, rather than reported wrongly.
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, datetime
from typing import TYPE_CHECKING, TypedDict

from gst_auto.core.gstin import VALID_GST_RATES
from gst_auto.core.hsn_rules import NO_HSN_RULES, hsn_problem, may_have_no_hsn
from gst_auto.models import Gstr1Doc, Gstr1Line, HsnRules, SeriesRange, as_number, as_text, parse_items
from gst_auto.pipeline.bill_amounts import item_tax

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    import pandas as pd

    from gst_auto.models import LineItem

GSTN_VERSION = "GST3.2.5"
B2CL_THRESHOLD = 100000.0  # an inter-state sale to an unregistered buyer above this invoice value is "B2C large"
QUANTITY_CHECK_FROM = 50000.0  # a B2B invoice above this value should show a quantity and a unit
DOC_NUMBERS = {"INV": 1, "DBN": 4, "CRN": 5}  # the document types of Table 13
INVOICE_NUMBER = re.compile(r"[A-Za-z0-9/-]{1,16}")  # what the portal accepts as a document number
HSN_LENGTHS = {4, 6, 8}
MONEY_TOLERANCE = 1.0  # rupees: line items may differ from the bill's totals by this much
SPLIT_TOLERANCE = 0.02  # CGST and SGST on one bill must match to within this
RATE_TOLERANCE = 0.10  # percentage points between the worked-out rate and the nearest GST rate
RATE_CHECK_FROM = 500.0  # the rate is checked on bills of more than this value
MAX_SPAN = 100_000  # a series wider than this is not searched for missing numbers
MAX_SHOWN = 5  # how many problem bills a message names

UQC_CODES = {
    "BAG", "BAL", "BDL", "BKL", "BOU", "BOX", "BTL", "BUN", "CAN", "CBM", "CCM", "CMS", "CTN", "DOZ", "DRM", "GGK",
    "GMS", "GRS", "GYD", "KGS", "KLR", "KME", "LTR", "MLT", "MTR", "MTS", "NOS", "OTH", "PAC", "PCS", "PRS", "QTL",
    "ROL", "SET", "SQF", "SQM", "SQY", "TBS", "TGM", "THD", "TON", "TUB", "UGS", "UNT", "YDS",
}
UQC_WORDS = {  # what bills write, to the unit code
    "PC": "PCS", "PIECE": "PCS", "PIECES": "PCS", "NO": "NOS", "NUMBER": "NOS", "NUMBERS": "NOS", "KG": "KGS",
    "KILOGRAM": "KGS", "KILOGRAMS": "KGS", "G": "GMS", "GM": "GMS", "GRAM": "GMS", "GRAMS": "GMS", "L": "LTR",
    "LITRE": "LTR", "LITRES": "LTR", "LTRS": "LTR", "M": "MTR", "METER": "MTR", "METRE": "MTR", "METERS": "MTR",
    "METRES": "MTR", "BOXES": "BOX", "SETS": "SET", "DOZEN": "DOZ", "PAIR": "PRS", "PAIRS": "PRS", "BAGS": "BAG",
    "BOTTLE": "BTL", "BOTTLES": "BTL", "UNIT": "UNT", "UNITS": "UNT", "PACK": "PAC", "PACKS": "PAC", "ROLL": "ROL",
    "ROLLS": "ROL", "TONNE": "TON", "TONNES": "TON", "MTRS": "MTR", "RMT": "MTR", "SQFT": "SQF", "SQMT": "SQM",
    "PKT": "PAC", "PKTS": "PAC", "PACKET": "PAC", "PACKETS": "PAC", "CARTON": "CTN", "CARTONS": "CTN", "BX": "BOX",
    "ML": "MLT", "QUINTALS": "QTL", "QUINTAL": "QTL", "BUNDLE": "BDL", "BUNDLES": "BDL", "CANS": "CAN",
    "DRUM": "DRM", "DRUMS": "DRM", "GROSS": "GRS",
}


class SalesDataError(ValueError):
    """The sales file holds bills that cannot go into a GSTR-1. The message names them and says why."""


class UnplacedNoteError(SalesDataError):
    """Credit or debit notes to unregistered buyers in another state, where it is not known whether the invoice each
    corrects was a B2CL invoice. `notes` holds ``(document type, number)`` for each of them."""

    def __init__(self, message: str, notes: list[tuple[str, str]]) -> None:
        super().__init__(message)
        self.notes = notes


class ItemDet(TypedDict):
    txval: float
    rt: float
    iamt: float
    camt: float
    samt: float
    csamt: float


class InterItemDet(TypedDict):
    """Items of an inter-state sale to an unregistered buyer (Table 5 and 9B unregistered) have no CGST or SGST."""

    txval: float
    rt: float
    iamt: float
    csamt: float


class ItemDetail(TypedDict):
    num: int
    itm_det: ItemDet


class InterItemDetail(TypedDict):
    num: int
    itm_det: InterItemDet


class B2BInvoice(TypedDict):
    inum: str
    idt: str
    val: float
    pos: str
    rchrg: str
    inv_typ: str
    itms: list[ItemDetail]


class B2BEntry(TypedDict):
    ctin: str
    inv: list[B2BInvoice]


class B2CLInvoice(TypedDict):
    inum: str
    idt: str
    val: float
    inv_typ: str
    itms: list[InterItemDetail]


class B2CLEntry(TypedDict):
    pos: str
    inv: list[B2CLInvoice]


class B2CSIntra(TypedDict):
    sply_ty: str
    rt: float
    typ: str
    pos: str
    txval: float
    camt: float
    samt: float
    csamt: float


class B2CSInter(TypedDict):
    sply_ty: str
    rt: float
    typ: str
    pos: str
    txval: float
    iamt: float
    csamt: float


class CdnrNote(TypedDict):
    ntty: str
    nt_num: str
    nt_dt: str
    val: float
    pos: str
    rchrg: str
    inv_typ: str
    itms: list[ItemDetail]


class CdnrEntry(TypedDict):
    ctin: str
    nt: list[CdnrNote]


class CdnurRow(TypedDict):
    typ: str
    ntty: str
    nt_num: str
    nt_dt: str
    val: float
    pos: str
    itms: list[InterItemDetail]


class HsnRow(TypedDict):
    num: int
    hsn_sc: str
    uqc: str
    qty: float
    rt: float
    txval: float
    iamt: float
    camt: float
    samt: float
    csamt: float


class HsnSection(TypedDict, total=False):
    """Table 12 is reported in two parts since the May 2025 return period: to registered buyers and to the rest."""

    hsn_b2b: list[HsnRow]
    hsn_b2c: list[HsnRow]


DocRange = TypedDict("DocRange", {"num": int, "from": str, "to": str, "totnum": int, "cancel": int, "net_issue": int})


class DocDetail(TypedDict):
    doc_num: int
    docs: list[DocRange]


class DocIssueSection(TypedDict):
    doc_det: list[DocDetail]


class Gstr1Payload(TypedDict):
    gstin: str
    fp: str
    version: str
    hash: str
    b2b: list[B2BEntry]
    b2cl: list[B2CLEntry]
    b2cs: list[B2CSIntra | B2CSInter]
    cdnr: list[CdnrEntry]
    cdnur: list[CdnurRow]
    hsn: HsnSection
    doc_issue: DocIssueSection


class Gstr1Totals(TypedDict):
    nil_return: bool
    nil_source: str
    b2b_invoices: int
    b2cl_invoices: int
    b2cs_buckets: int
    cdnr_notes: int
    hsn_rows: int
    assumed_unit_lines: int  # Table 12 lines whose quantity or unit was not on the bill
    net_taxable: float
    net_igst: float
    net_cgst: float
    net_sgst: float
    net_cess: float
    iff_excluded: int  # invoices and notes left out of Tables 4 and 9B because the IFF already furnished them


def _money(value: float) -> float:
    return round(value, 2) + 0.0  # + 0.0 turns -0.0 into 0.0


def _rate(value: float) -> float:
    return int(value) if float(value).is_integer() else round(value, 2)


def format_gstn_date(iso_date: str) -> str:
    """Converts YYYY-MM-DD to DD-MM-YYYY required by GSTN GSTR-1 JSON."""
    return datetime.strptime(str(iso_date).strip(), "%Y-%m-%d").strftime("%d-%m-%Y")


def normalise_uqc(unit: str, hsn: str) -> tuple[str, bool]:
    """``(unit code, assumed)``: NA for services, the code for a unit written on the bill, else OTH (assumed)."""
    if hsn.startswith("99"):
        return "NA", False
    word = re.sub(r"[^A-Z]", "", unit.upper())
    code = UQC_WORDS.get(word, word if word in UQC_CODES else "")
    return (code, False) if code else ("OTH", True)


def single_rate(taxable: float, tax: float, value: float) -> float | None:
    """The GST rate a bill without line items was charged at, or None when its tax is not one GST rate."""
    if taxable <= 0:
        return None
    effective = tax / taxable * 100
    slab = min(VALID_GST_RATES, key=lambda rate: abs(rate - effective))
    if abs(tax - taxable * slab / 100) > MONEY_TOLERANCE:
        return None
    if value > RATE_CHECK_FROM and abs(effective - slab) > RATE_TOLERANCE:
        return None
    return slab


def _line(item_hsn: str, unit: str, quantity: float, rate: float, amounts: tuple[float, float, float, float, float]) -> Gstr1Line:
    txval, iamt, camt, samt, csamt = amounts
    if item_hsn.startswith("99"):
        uqc, qty, assumed = "NA", 0.0, False
    else:
        uqc, unit_assumed = normalise_uqc(unit, item_hsn)
        qty, assumed = (quantity, unit_assumed) if quantity > 0 else (1.0, True)
    return Gstr1Line(rate, txval, iamt, camt, samt, csamt, item_hsn, uqc, qty, assumed)


def _split_item(item: LineItem, inter: bool) -> tuple[float, float, float, float, float]:
    split = item_tax(item.taxable_value, item.tax_rate, inter_state=inter)
    return item.taxable_value, split.igst, split.cgst, split.sgst, item.cess


def _fit_to_header(lines: list[Gstr1Line], header: tuple[float, float, float, float, float]) -> list[Gstr1Line]:
    """Add the rounding difference between the line items and the bill's own totals to the largest line."""
    sums = [sum(getattr(line, name) for line in lines) for name in ("txval", "iamt", "camt", "samt", "csamt")]
    largest = max(range(len(lines)), key=lambda index: lines[index].txval)
    big = lines[largest]
    fitted = Gstr1Line(
        big.rate, big.txval + header[0] - sums[0], big.iamt + header[1] - sums[1], big.camt + header[2] - sums[2],
        big.samt + header[3] - sums[3], big.csamt + header[4] - sums[4], big.hsn, big.uqc, big.qty, big.assumed,
    )
    return [fitted if index == largest else line for index, line in enumerate(lines)]


def _lines(row: Mapping[str, object], number: str, inter: bool, hsn: str, problems: list[str]) -> list[Gstr1Line]:
    header = (
        as_number(row.get("taxable_value")), as_number(row.get("igst")), as_number(row.get("cgst")),
        as_number(row.get("sgst")), as_number(row.get("cess")),
    )
    txval, iamt, camt, samt, csamt = header
    value = abs(as_number(row.get("grand_total"))) or txval + iamt + camt + samt + csamt
    items = [item for item in parse_items(row.get("items_json")) if item.taxable_value > 0]
    rated = [item for item in items if item.tax_rate > 0]

    if txval <= 0:
        problems.append(f"{number}: has no taxable value")
        return []
    if not inter and abs(camt - samt) > SPLIT_TOLERANCE:
        problems.append(f"{number}: CGST ({camt:.2f}) and SGST ({samt:.2f}) are not equal")
        return []

    if rated and len(rated) < len(items):
        problems.append(f"{number}: a line has no GST rate (nil-rated or exempt lines go in Table 8, which is not built)")
        return []
    if rated:
        lines = [
            _line(re.sub(r"\D", "", item.hsn_sac) or hsn, item.unit, item.quantity, item.tax_rate, _split_item(item, inter))
            for item in rated
        ]
        sums = (
            sum(line.txval for line in lines), sum(line.iamt for line in lines), sum(line.camt for line in lines),
            sum(line.samt for line in lines), sum(line.csamt for line in lines),
        )
        if any(abs(a - b) > MONEY_TOLERANCE for a, b in zip(sums, header, strict=True)):
            problems.append(
                f"{number}: the line items add up to {sums[0]:.2f} taxable value and {sums[1] + sums[2] + sums[3]:.2f} tax,"
                f" but the bill says {txval:.2f} and {iamt + camt + samt:.2f}"
            )
            return []
        return _fit_to_header(lines, header)

    rate = single_rate(txval, iamt + camt + samt, value)
    if rate is None:
        problems.append(f"{number}: the tax is not a single GST rate (a bill with several rates needs its line items)")
        return []
    return [_line(hsn, "", 0.0, rate, header)]


def _period_bounds(period: str) -> tuple[date, date, bool]:
    """``(first day of the period, first day of its financial year, whether earlier-year bills are no longer allowed)``.
    Bills of a previous financial year can be reported only up to 30 November, so from the November period on they are
    refused."""
    month, year = (int(part) for part in period.split("-"))
    fy_year = year if month >= 4 else year - 1
    return date(year, month, 1), date(fy_year, 4, 1), month >= 11 or month <= 3


def earlier_dated(docs: list[Gstr1Doc], period: str) -> int:
    """How many documents are dated before the period (they are reported in this period; the operator is told)."""
    if not period:
        return 0
    first = _period_bounds(period)[0]
    return sum(datetime.strptime(doc.date, "%d-%m-%Y").date() < first for doc in docs)


def read_documents(
    df: pd.DataFrame, client_gstin: str, period: str = "", *, rules: HsnRules = NO_HSN_RULES,
) -> list[Gstr1Doc]:
    """The sales as documents. Raises SalesDataError naming every bill that cannot be reported correctly.

    `rules` are the HSN/SAC rules of the client (see ``core/hsn_rules``)."""
    client_state = client_gstin[:2]
    docs: list[Gstr1Doc] = []
    problems: list[str] = []
    year_start, closed_for_earlier_year = _period_bounds(period)[1:] if period else (None, False)
    for position in range(len(df)):
        row = {str(key): value for key, value in df.iloc[position].items()}
        number = as_text(row.get("invoice_no"))
        shown = number or f"row {position + 2}"
        vtype = as_text(row.get("voucher_type")).upper() or "INV"
        found = len(problems)
        if vtype not in DOC_NUMBERS:
            problems.append(f"{shown}: the document type '{vtype}' is not an invoice, credit note or debit note")
        if not INVOICE_NUMBER.fullmatch(number):
            problems.append(f"{shown}: not a valid document number (letters, digits, / and - only, up to 16 characters)")
        try:
            date_text = format_gstn_date(as_text(row.get("invoice_date")))
        except ValueError:
            problems.append(f"{shown}: has no valid date")
            date_text = ""
        if date_text and year_start and closed_for_earlier_year and (
            datetime.strptime(date_text, "%d-%m-%Y").date() < year_start
        ):
            problems.append(f"{shown}: is dated {date_text}, in an earlier financial year; it can no longer be reported")
        pos = as_text(row.get("pos_state_code")).zfill(2)
        inter = pos != client_state
        hsn = re.sub(r"\D", "", as_text(row.get("hsn_sac")))
        cp_gstin = as_text(row.get("counterparty_gstin")).upper()
        lines = _lines(row, shown, inter, hsn, problems)
        for line in lines:
            if not line.hsn and may_have_no_hsn(rules, registered_buyer=bool(cp_gstin)):
                continue  # a sale to an unregistered buyer by a client up to Rs 5 crore may have no HSN/SAC
            if len(line.hsn) not in HSN_LENGTHS:
                problems.append(f"{shown}: the HSN/SAC code '{line.hsn}' must have 4, 6 or 8 digits")
                break
            if rule := hsn_problem(line.hsn, rules):
                problems.append(f"{shown}: {rule}")
                break
            if line.rate <= 0:
                problems.append(f"{shown}: has no tax (nil-rated and exempt supplies go in Table 8, which is not built)")
                break
        if len(problems) > found:
            continue
        txval = sum(line.txval for line in lines)
        total = sum(line.txval + line.iamt + line.camt + line.samt + line.csamt for line in lines)
        value = as_number(row.get("grand_total"))
        original = as_text(row.get("original_invoice_no"))
        against = as_text(row.get("against_b2cl")).upper()[:1]
        docs.append(Gstr1Doc(
            vtype, number, date_text, cp_gstin, pos, _money(value if value > 0 else total or txval), inter, tuple(lines),
            original, against if against in {"Y", "N"} else "",
        ))
    _refuse(problems)
    return docs


def _refuse(problems: list[str]) -> None:
    """Raise SalesDataError naming the first few problem bills, when there are any."""
    if problems:
        extra = f" and {len(problems) - MAX_SHOWN} more" if len(problems) > MAX_SHOWN else ""
        raise SalesDataError("; ".join(problems[:MAX_SHOWN]) + extra)


def invoice_key(number: str) -> str:
    """A document number for comparing: letters and digits only, in capitals (what the bill record hash uses)."""
    return re.sub(r"[^A-Z0-9]", "", number.upper())


def is_b2cl(doc: Gstr1Doc) -> bool:
    """An invoice to an unregistered buyer in another state, above Rs 1,00,000: reported as B2C large."""
    return doc.vtype == "INV" and not doc.cp_gstin and doc.inter_state and doc.value > B2CL_THRESHOLD


def quantity_check(docs: list[Gstr1Doc]) -> list[str]:
    """The numbers of B2B invoices above Rs 50,000 whose quantity or unit was not on the bill and was filled in (1 and
    OTH). The return accepts that, but a tax invoice should show the quantity, so the operator is asked to look at the
    bill first. It never blocks anything."""
    return [
        doc.number for doc in docs
        if doc.vtype == "INV" and doc.cp_gstin and doc.value > QUANTITY_CHECK_FROM and any(line.assumed for line in doc.lines)
    ]


def b2cl_invoices(docs: list[Gstr1Doc]) -> dict[str, bool]:
    """For each invoice, whether it was a B2CL invoice, by its number. A number used twice with different
    outcomes is left out, since it cannot say what a note to it refers to."""
    seen: defaultdict[str, set[bool]] = defaultdict(set)
    for doc in docs:
        if doc.vtype == "INV":
            seen[invoice_key(doc.number)].add(is_b2cl(doc))
    return {key: next(iter(outcomes)) for key, outcomes in seen.items() if len(outcomes) == 1}


def note_against_b2cl(doc: Gstr1Doc, originals: Mapping[str, bool]) -> bool | None:
    """Whether a credit or debit note to an unregistered buyer corrects a B2CL invoice (so it goes to CDNUR), or
    None when that cannot be told.

    In order: a note within the state never does (B2CL is for other states); a credit note above Rs 1,00,000 must
    correct an invoice above that; then the operator's answer; then the invoice named on the note, looked up in the
    client's own sales.
    """
    if not doc.inter_state:
        return False
    if doc.vtype == "CRN" and doc.value > B2CL_THRESHOLD:
        return True
    if doc.against in {"Y", "N"}:
        return doc.against == "Y"
    return originals.get(invoice_key(doc.original)) if doc.original else None


def series_ranges(docs: list[Gstr1Doc]) -> list[SeriesRange]:
    """The document series for Table 13: per document type and number prefix, the first and last number and any
    numbers in between that are not in the data."""
    groups: defaultdict[tuple[int, str], dict[str, int | None]] = defaultdict(dict)
    for doc in docs:
        match = re.fullmatch(r"(.*?)(\d+)", doc.number)
        prefix, digits = (match.group(1), match.group(2)) if match else (doc.number, "")
        groups[(DOC_NUMBERS[doc.vtype], prefix)][doc.number] = int(digits) if digits else None

    ranges: list[SeriesRange] = []
    for (doc_num, prefix), numbers in sorted(groups.items()):
        numeric = {number: value for number, value in numbers.items() if value is not None}
        if not numeric:
            only = next(iter(numbers))
            ranges.append(SeriesRange(doc_num, prefix, only, only, 1, ()))
            continue
        first, last = min(numeric, key=lambda n: numeric[n] or 0), max(numeric, key=lambda n: numeric[n] or 0)
        low, high = numeric[first] or 0, numeric[last] or 0
        widths = {len(number) - len(prefix) for number in numeric}
        width = widths.pop() if len(widths) == 1 else 0
        present = set(numeric.values())
        missing = (
            tuple(f"{prefix}{value:0{width}d}" for value in range(low, high + 1) if value not in present)
            if high - low <= MAX_SPAN else ()
        )
        ranges.append(SeriesRange(doc_num, prefix, first, last, len(numeric), missing))
    return ranges


def _by_rate(lines: tuple[Gstr1Line, ...]) -> list[tuple[float, list[float]]]:
    """The amounts of a document summed per GST rate: ``(rate, [txval, iamt, camt, samt, csamt])``, rate order."""
    by_rate: dict[float, list[float]] = {}
    for line in lines:
        sums = by_rate.setdefault(line.rate, [0.0] * 5)
        for index, value in enumerate((line.txval, line.iamt, line.camt, line.samt, line.csamt)):
            sums[index] += value
    return sorted(by_rate.items())


def _items(lines: tuple[Gstr1Line, ...]) -> list[ItemDetail]:
    """One item per GST rate, numbered as the portal expects (rate x 100 + 1: 1801 for 18%)."""
    return [
        {"num": round(rate * 100) + 1, "itm_det": {
            "txval": _money(s[0]), "rt": _rate(rate), "iamt": _money(s[1]), "camt": _money(s[2]),
            "samt": _money(s[3]), "csamt": _money(s[4])}}
        for rate, s in _by_rate(lines)
    ]


def _inter_items(lines: tuple[Gstr1Line, ...]) -> list[InterItemDetail]:
    """The same for an inter-state sale to an unregistered buyer, which has no CGST or SGST."""
    return [
        {"num": round(rate * 100) + 1, "itm_det": {
            "txval": _money(s[0]), "rt": _rate(rate), "iamt": _money(s[1]), "csamt": _money(s[4])}}
        for rate, s in _by_rate(lines)
    ]


def _hsn_rows(buckets: dict[tuple[str, str, float], list[float]]) -> list[HsnRow]:
    rows: list[HsnRow] = []
    for number, ((hsn, uqc, rate), s) in enumerate(sorted(buckets.items()), start=1):
        qty = round(s[5], 3)
        rows.append({
            "num": number, "hsn_sc": hsn, "uqc": uqc, "qty": int(qty) if float(qty).is_integer() else qty,
            "rt": _rate(rate), "txval": _money(s[0]), "iamt": _money(s[1]), "camt": _money(s[2]),
            "samt": _money(s[3]), "csamt": _money(s[4]),
        })
    return rows


def _doc_det(ranges: list[SeriesRange], gaps_cancelled: bool) -> list[DocDetail]:
    """Table 13: one line per series. Numbers missing from a series are reported as cancelled only when the operator
    has confirmed that; then the total issued includes them and net issued is what is in the data."""
    details: list[DocDetail] = []
    for doc_num in sorted({series.doc_num for series in ranges}):
        docs: list[DocRange] = []
        for series in (s for s in ranges if s.doc_num == doc_num):
            cancelled = len(series.missing) if gaps_cancelled else 0
            docs.append({
                "num": len(docs) + 1, "from": series.first, "to": series.last, "totnum": series.found + cancelled,
                "cancel": cancelled, "net_issue": series.found,
            })
        details.append({"doc_num": doc_num, "docs": docs})
    return details


def note_routes(docs: list[Gstr1Doc], originals: Callable[[], Mapping[str, bool]] | None = None) -> list[bool]:
    """For each document, whether it is a note to an unregistered buyer that corrects a B2CL invoice.

    The invoice a note names is looked up in the earlier sales only when the note cannot be placed without it.
    A note that cannot be placed at all is refused, naming it: the operator answers in the bill editor.
    """
    known: dict[str, bool] | None = None
    routes: list[bool] = []
    problems: list[str] = []
    unplaced: list[tuple[str, str]] = []
    for doc in docs:
        if doc.vtype == "INV" or doc.cp_gstin:
            routes.append(False)
            continue
        result = note_against_b2cl(doc, {})
        if result is None and doc.original:
            if known is None:
                known = {**(originals() if originals else {}), **b2cl_invoices(docs)}
            result = note_against_b2cl(doc, known)
        if result is None:
            kind = "credit" if doc.vtype == "CRN" else "debit"
            where = (
                f"the invoice it names ({doc.original}) is not in this client's bills" if doc.original
                else "the note names no invoice"
            )
            problems.append(
                f"{doc.number}: it is not known whether the invoice this {kind} note to an unregistered buyer in "
                f"another state corrects was above Rs 1,00,000 ({where})"
            )
            unplaced.append((doc.vtype, doc.number))
        routes.append(bool(result))
    if problems:
        extra = f" and {len(problems) - MAX_SHOWN} more" if len(problems) > MAX_SHOWN else ""
        raise UnplacedNoteError("; ".join(problems[:MAX_SHOWN]) + extra, unplaced)
    return routes


def build_gstr1_payload(
    client_gstin: str, period: str, df: pd.DataFrame, nil_source: str = "", *, gaps_cancelled: bool = False,
    originals: Callable[[], Mapping[str, bool]] | None = None, rules: HsnRules = NO_HSN_RULES,
    furnished: frozenset[tuple[str, str]] = frozenset(),
) -> tuple[Gstr1Payload, Gstr1Totals]:
    """The GSTR-1 JSON and its totals for the sales in `df`. With `gaps_cancelled`, the numbers missing from a
    document series are reported as cancelled (the operator has confirmed that). `originals` gives, only when a
    note needs it, the earlier invoices of the client and whether each was a B2CL invoice (see note_against_b2cl).
    `rules` are the HSN rules of ``read_documents``; a sale without an HSN is left out of Table 12 but kept in the
    totals. `furnished` are the ``(buyer's GSTIN, number)`` of invoices and notes already furnished through the IFF:
    they stay in Tables 12 and 13 and in the totals but are not reported again in Tables 4 and 9B."""
    docs = read_documents(df, client_gstin, period, rules=rules)
    against_b2cl = note_routes(docs, originals)
    excluded = 0

    b2b: defaultdict[str, list[B2BInvoice]] = defaultdict(list)
    b2cl: defaultdict[str, list[B2CLInvoice]] = defaultdict(list)
    b2cs: defaultdict[tuple[str, str, float], list[float]] = defaultdict(lambda: [0.0] * 5)
    cdnr: defaultdict[str, list[CdnrNote]] = defaultdict(list)
    cdnur: list[CdnurRow] = []
    hsn: dict[str, defaultdict[tuple[str, str, float], list[float]]] = {
        "hsn_b2b": defaultdict(lambda: [0.0] * 6), "hsn_b2c": defaultdict(lambda: [0.0] * 6),
    }

    net = [0.0] * 5  # taxable value, IGST, CGST, SGST and cess of every line, whether or not it has an HSN

    for position, doc in enumerate(docs):
        sign = -1.0 if doc.vtype == "CRN" else 1.0
        tab = hsn["hsn_b2b" if doc.cp_gstin else "hsn_b2c"]
        for line in doc.lines:
            for index, value in enumerate((line.txval, line.iamt, line.camt, line.samt, line.csamt)):
                net[index] += sign * value
            if not line.hsn:
                continue  # allowed only for a sale to an unregistered buyer (see read_documents): not in Table 12
            bucket = tab[(line.hsn, line.uqc, line.rate)]
            for index, value in enumerate((line.txval, line.iamt, line.camt, line.samt, line.csamt, line.qty)):
                bucket[index] += sign * value
        note = doc.vtype != "INV"
        note_type = "C" if doc.vtype == "CRN" else "D"
        if doc.cp_gstin and (doc.cp_gstin, invoice_key(doc.number)) in furnished:
            excluded += 1  # furnished through the IFF already: in Tables 12 and 13, not in Tables 4 and 9B again
            continue
        if doc.cp_gstin and not note:
            b2b[doc.cp_gstin].append({
                "inum": doc.number, "idt": doc.date, "val": doc.value, "pos": doc.pos, "rchrg": "N", "inv_typ": "R",
                "itms": _items(doc.lines),
            })
        elif doc.cp_gstin:
            cdnr[doc.cp_gstin].append({
                "ntty": note_type, "nt_num": doc.number, "nt_dt": doc.date, "val": doc.value, "pos": doc.pos,
                "rchrg": "N", "inv_typ": "R", "itms": _items(doc.lines),
            })
        elif doc.inter_state and doc.value > B2CL_THRESHOLD and not note:
            b2cl[doc.pos].append({
                "inum": doc.number, "idt": doc.date, "val": doc.value, "inv_typ": "R", "itms": _inter_items(doc.lines),
            })
        elif note and against_b2cl[position]:
            cdnur.append({
                "typ": "B2CL", "ntty": note_type, "nt_num": doc.number, "nt_dt": doc.date, "val": doc.value,
                "pos": doc.pos, "itms": _inter_items(doc.lines),
            })
        else:
            supply = "INTER" if doc.inter_state else "INTRA"
            for line in doc.lines:
                bucket = b2cs[(supply, doc.pos, line.rate)]
                for index, value in enumerate((line.txval, line.iamt, line.camt, line.samt, line.csamt)):
                    bucket[index] += sign * value

    b2cs_rows: list[B2CSIntra | B2CSInter] = []
    for (supply, pos, rate), s in sorted(b2cs.items()):
        if supply == "INTRA":
            b2cs_rows.append({
                "sply_ty": supply, "rt": _rate(rate), "typ": "OE", "pos": pos, "txval": _money(s[0]),
                "camt": _money(s[2]), "samt": _money(s[3]), "csamt": _money(s[4]),
            })
        else:
            b2cs_rows.append({
                "sply_ty": supply, "rt": _rate(rate), "typ": "OE", "pos": pos, "txval": _money(s[0]),
                "iamt": _money(s[1]), "csamt": _money(s[4]),
            })

    section: HsnSection = {}
    if hsn["hsn_b2b"]:
        section["hsn_b2b"] = _hsn_rows(hsn["hsn_b2b"])
    if hsn["hsn_b2c"]:
        section["hsn_b2c"] = _hsn_rows(hsn["hsn_b2c"])
    hsn_all = [*section.get("hsn_b2b", []), *section.get("hsn_b2c", [])]

    payload: Gstr1Payload = {
        "gstin": client_gstin,
        "fp": period.replace("-", ""),  # MMYYYY format for GSTN JSON
        "version": GSTN_VERSION,
        "hash": "hash",
        "b2b": [{"ctin": ctin, "inv": invoices} for ctin, invoices in sorted(b2b.items())],
        "b2cl": [{"pos": pos, "inv": invoices} for pos, invoices in sorted(b2cl.items())],
        "b2cs": b2cs_rows,
        "cdnr": [{"ctin": ctin, "nt": notes} for ctin, notes in sorted(cdnr.items())],
        "cdnur": cdnur,
        "hsn": section,
        "doc_issue": {"doc_det": _doc_det(series_ranges(docs), gaps_cancelled)},
    }
    totals: Gstr1Totals = {
        "nil_return": df.empty,
        "nil_source": nil_source if df.empty else "",
        "b2b_invoices": sum(len(entry["inv"]) for entry in payload["b2b"]),
        "b2cl_invoices": sum(len(entry["inv"]) for entry in payload["b2cl"]),
        "b2cs_buckets": len(b2cs_rows),
        "cdnr_notes": sum(len(entry["nt"]) for entry in payload["cdnr"]),
        "hsn_rows": len(hsn_all),
        "assumed_unit_lines": sum(line.assumed for doc in docs for line in doc.lines),
        "net_taxable": _money(net[0]),
        "net_igst": _money(net[1]),
        "net_cgst": _money(net[2]),
        "net_sgst": _money(net[3]),
        "net_cess": _money(net[4]),
        "iff_excluded": excluded,
    }
    return payload, totals
