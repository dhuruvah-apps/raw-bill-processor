"""Typed records for building a GSTR-1 from a client's approved sales (see ``pipeline/gstr1_payload``)."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Gstr1Line:
    """One rate of a document: the amounts reported under one GST rate, and what Table 12 needs about the goods."""

    rate: float
    txval: float
    iamt: float
    camt: float
    samt: float
    csamt: float
    hsn: str
    uqc: str  # the GST unit code: NOS, KGS, ... OTH when the bill has none, NA for services
    qty: float
    assumed: bool  # the quantity or the unit was not on the bill and was filled in


@dataclass(frozen=True)
class Gstr1Doc:
    """An invoice, credit note or debit note as it goes into the return."""

    vtype: str  # INV, CRN or DBN
    number: str
    date: str  # DD-MM-YYYY
    cp_gstin: str  # the buyer's GSTIN, or "" for an unregistered buyer
    pos: str
    value: float
    inter_state: bool
    lines: tuple[Gstr1Line, ...]
    original: str = ""  # a note: the number of the invoice it corrects, as printed on the note
    against: str = ""  # a note to an unregistered buyer: "Y" when the original was a B2CL invoice, "N" when not, "" unknown


@dataclass(frozen=True)
class SeriesRange:
    """A series of document numbers (such as INV/26-27/001 to INV/26-27/010) as Table 13 reports it."""

    doc_num: int  # 1 invoices, 4 debit notes, 5 credit notes
    series: str  # the text before the running number
    first: str
    last: str
    found: int  # documents in the data
    missing: tuple[str, ...]  # numbers between first and last that are not in the data
