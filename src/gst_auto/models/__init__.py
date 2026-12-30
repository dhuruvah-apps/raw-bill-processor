"""Typed records shared by the pipeline, the notification code and the desktop app.

Plain data only: no file access and no knowledge of the pipeline modules that produce them, so any module can
import them without a cycle. Everything is importable from here, e.g. ``from gst_auto.models import Bill``.

- ``bill``: a bill, its amounts and line items, a held bill, and the results of editing and moving them
- ``master``: master data sets and the result of importing one
- ``compliance``: the GST error check, client uploads, and the filing tracker with its notices
- ``mail``: reminder emails and bills fetched from Gmail
- ``scoring``: the results of scoring the extraction against correct answers

New dataclasses belong in one of these modules (or a new one here), not in the code that uses them.
"""
from gst_auto.models.bill import (
    Amounts,
    Bill,
    HeldBill,
    LineItem,
    MoveResult,
    PreparedEdit,
    TaxSplit,
    as_number,
    as_text,
    parse_items,
)
from gst_auto.models.compliance import (
    ClientChoice,
    ClientHygiene,
    ClientOverview,
    ClientUpload,
    FilingRow,
    Gstr1Client,
    Gstr1Overview,
    HygieneReport,
    NewNotice,
    NoticeAlert,
    NoticeRow,
    PracticeOverview,
    ReviewCounts,
    TrackerSnapshot,
    UploadStatusReport,
)
from gst_auto.models.export import TallyFile
from gst_auto.models.gstr1 import Gstr1Doc, Gstr1Line, HsnRules, IffFile, SeriesRange
from gst_auto.models.gstr2b import Recon2bClient, Recon2bReport
from gst_auto.models.job import Job, JobStatus
from gst_auto.models.mail import FetchResult, ReminderResult, ReminderTarget, UnmatchedEmail, VendorReminderTarget
from gst_auto.models.master import Dataset, ImportResult
from gst_auto.models.oidc import OidcConfig, OidcEndpoints, OidcIdentity
from gst_auto.models.scoring import BillScore, ExpectedBill, FieldResult, ScoreReport
from gst_auto.models.settings import Setting
from gst_auto.models.user import DEFAULT_PRACTICE, ROLES, Role, TokenPair, User

__all__ = [
    "DEFAULT_PRACTICE",
    "ROLES",
    "Amounts",
    "Bill",
    "BillScore",
    "ClientChoice",
    "ClientHygiene",
    "ClientOverview",
    "ClientUpload",
    "Dataset",
    "ExpectedBill",
    "FetchResult",
    "FieldResult",
    "FilingRow",
    "Gstr1Client",
    "Gstr1Doc",
    "Gstr1Line",
    "Gstr1Overview",
    "HeldBill",
    "HsnRules",
    "HygieneReport",
    "IffFile",
    "ImportResult",
    "Job",
    "JobStatus",
    "LineItem",
    "MoveResult",
    "NewNotice",
    "NoticeAlert",
    "NoticeRow",
    "OidcConfig",
    "OidcEndpoints",
    "OidcIdentity",
    "PracticeOverview",
    "PreparedEdit",
    "Recon2bClient",
    "Recon2bReport",
    "ReminderResult",
    "ReminderTarget",
    "ReviewCounts",
    "Role",
    "ScoreReport",
    "SeriesRange",
    "Setting",
    "TallyFile",
    "TaxSplit",
    "TokenPair",
    "TrackerSnapshot",
    "UnmatchedEmail",
    "UploadStatusReport",
    "User",
    "VendorReminderTarget",
    "as_number",
    "as_text",
    "parse_items",
]
