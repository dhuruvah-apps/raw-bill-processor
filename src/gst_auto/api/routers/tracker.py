"""The filing tracker: acknowledgement numbers of returns, portal notices and their replies, and the deadline alerts."""
import logging
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status

from gst_auto.api.deps import UNPROCESSABLE, Operator, Viewer, exclusive
from gst_auto.api.params import FinancialYear, Period, resolve_financial_year, resolve_period
from gst_auto.api.schemas import (
    AlertsSentOut,
    ArnIn,
    ClientRefOut,
    FilingOut,
    NoticeAlertOut,
    NoticeAlertsOut,
    NoticeIn,
    NoticeOut,
    NoticeReplyIn,
    SendAlertsIn,
    TrackerOut,
)
from gst_auto.core.log_config import audit
from gst_auto.models import FilingRow, NoticeAlert, NoticeRow, TrackerSnapshot
from gst_auto.pipeline import filing_tracker_and_audit as tracker

router = APIRouter(prefix="/tracker", tags=["tracker"])
logger = logging.getLogger(__name__)


def _unprocessable(message: str) -> HTTPException:
    return HTTPException(UNPROCESSABLE, message)


def _not_in_future(value: date, what: str) -> None:
    if value > date.today():
        raise _unprocessable(f"{what} {value.isoformat()} is in the future.")


def _clean_arn(arn: str) -> str:
    try:
        return tracker.clean_arn(arn)
    except ValueError as exc:
        raise _unprocessable(str(exc)) from exc


def _filing_out(row: FilingRow) -> FilingOut:
    return FilingOut(
        client_code=row.client_code, name=row.legal_name, gstin=row.gstin, period=row.period, return_type=row.return_type,
        due_date=row.due_date, status=row.status, arn=row.arn, filed_date=row.filed_date, late_fee=row.late_fee,
    )


def _notice_out(row: NoticeRow) -> NoticeOut:
    return NoticeOut(
        ref_id=row.ref_id, client_code=row.client_code, name=row.legal_name, gstin=row.gstin, form_type=row.form_type,
        reply_due=row.reply_due, days_remaining=row.days_remaining, status=row.status, is_open=row.is_open, demand=row.demand,
        reply_arn=row.reply_arn, remarks=row.remarks,
    )


def _tracker_out(snapshot: TrackerSnapshot) -> TrackerOut:
    return TrackerOut(
        period=snapshot.period, fy=snapshot.fy, filings=[_filing_out(row) for row in snapshot.filings],
        notices=[_notice_out(row) for row in snapshot.notices],
        clients=[ClientRefOut(client_code=choice.code, name=choice.name, gstin=choice.gstin) for choice in snapshot.clients],
    )


def _load(period: str) -> TrackerSnapshot:
    try:
        return tracker.load_tracker(period)
    except FileNotFoundError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except (ValueError, OSError) as exc:
        raise _unprocessable(str(exc)) from exc


def _notices(fy: str) -> list[NoticeRow]:
    try:
        return tracker.load_notices(fy)
    except FileNotFoundError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except (ValueError, OSError) as exc:
        raise _unprocessable(str(exc)) from exc


def _find_notice(notices: list[NoticeRow], ref_id: str) -> NoticeRow | None:
    wanted = ref_id.strip().upper()
    return next((row for row in notices if row.ref_id.strip().upper() == wanted), None)


# ---------- returns ----------
@router.get("", response_model=TrackerOut, dependencies=[Depends(exclusive)])
def read_tracker(_: Viewer, period: Period = None) -> TrackerOut:
    """The period's returns of every client with their deadlines and status, and the year's notices. Reading it brings
    the registers up to date, so while a background job has the files it answers 409 and can be tried again."""
    return _tracker_out(_load(resolve_period(period)))


@router.post("/returns/arn", response_model=FilingOut, dependencies=[Depends(exclusive)])
def record_arn(body: ArnIn, operator: Operator) -> FilingOut:
    """Record the acknowledgement number and date a return was filed on the GST portal. This marks it filed, on time or
    late, and works out any late fee. Recording again replaces the earlier entry."""
    arn = _clean_arn(body.arn)
    _not_in_future(body.filed_date, "The filing date")
    gstin = body.gstin.strip().upper()
    _load(body.period)  # makes sure the period's register exists and has its rows
    try:
        tracker.log_arn_entry(gstin, body.period, body.return_type, arn, body.filed_date.isoformat())
    except ValueError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No {body.return_type} is due for {gstin} in {body.period}.") from exc
    except OSError as exc:
        raise _unprocessable(str(exc)) from exc
    audit("return arn recorded", gstin=gstin, period=body.period, return_type=body.return_type, by=operator.username)
    saved = next(
        row for row in _load(body.period).filings
        if row.gstin.upper() == gstin and row.period == body.period and row.return_type == body.return_type
    )
    return _filing_out(saved)


# ---------- notices ----------
@router.get("/notices", response_model=list[NoticeOut], dependencies=[Depends(exclusive)])
def list_notices(_: Viewer, fy: FinancialYear = None) -> list[NoticeOut]:
    """The financial year's portal notices, with days left to reply."""
    return [_notice_out(row) for row in _notices(resolve_financial_year(fy))]


@router.post("/notices", response_model=NoticeOut, status_code=status.HTTP_201_CREATED, dependencies=[Depends(exclusive)])
def add_notice(body: NoticeIn, operator: Operator, fy: FinancialYear = None) -> NoticeOut:
    """Log a notice received on the GST portal. The reply deadline is the one given, or the standard time for its
    form. A notice with the same reference is replaced only when `replace_existing` is true."""
    chosen = resolve_financial_year(fy)
    _not_in_future(body.issue_date, "The issue date")
    if body.due_date is not None and body.due_date < body.issue_date:
        raise _unprocessable("The reply due date is before the issue date.")
    ref_id = body.ref_id.strip()
    if not ref_id:
        raise _unprocessable("Enter the reference number on the notice.")
    if _find_notice(_notices(chosen), ref_id) is not None and not body.replace_existing:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {"code": "notice_exists", "message": f"Notice {ref_id} is already logged. Send replace_existing to overwrite it."},
        )
    try:
        tracker.log_portal_notice(
            body.gstin, body.form_type, ref_id, body.issue_date.isoformat(), demand_rs=body.demand,
            due_date_str="" if body.due_date is None else body.due_date.isoformat(), section_invoked=body.section,
            remarks=body.remarks, fy=chosen,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except (ValueError, OSError) as exc:
        raise _unprocessable(str(exc)) from exc
    audit("portal notice logged", ref=ref_id, form=body.form_type.strip().upper(), fy=chosen, by=operator.username)
    saved = _find_notice(_notices(chosen), ref_id)
    if saved is None:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "The notice was saved but cannot be read back.")
    return _notice_out(saved)


@router.post("/notices/reply", response_model=NoticeOut, dependencies=[Depends(exclusive)])
def record_reply(body: NoticeReplyIn, operator: Operator, fy: FinancialYear = None) -> NoticeOut:
    """Record the acknowledgement number and date of the reply filed for a notice. This closes the notice."""
    chosen = resolve_financial_year(fy)
    arn = _clean_arn(body.arn)
    _not_in_future(body.replied_date, "The reply date")
    notice = _find_notice(_notices(chosen), body.ref_id)
    if notice is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"There is no notice {body.ref_id.strip()} in {chosen}.")
    if not notice.is_open:
        raise HTTPException(status.HTTP_409_CONFLICT, {"code": "notice_closed", "message": f"Notice {notice.ref_id} already has a reply."})
    try:
        tracker.log_notice_reply(notice.ref_id, arn, body.replied_date.isoformat(), fy=chosen)
    except (ValueError, OSError) as exc:
        raise _unprocessable(str(exc)) from exc
    audit("notice reply recorded", ref=notice.ref_id, fy=chosen, by=operator.username)
    saved = _find_notice(_notices(chosen), notice.ref_id)
    if saved is None:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "The reply was saved but the notice cannot be read back.")
    return _notice_out(saved)


# ---------- deadline alerts ----------
def _tier(value: str) -> Literal["OVERDUE", "CRITICAL_48H", "URGENT_7D"]:
    for known in ("OVERDUE", "CRITICAL_48H", "URGENT_7D"):
        if value == known:
            return known
    raise ValueError(f"Unknown alert level '{value}'.")


def _alert_out(alert: NoticeAlert) -> NoticeAlertOut:
    return NoticeAlertOut(
        tier=_tier(alert.tier), days_left=alert.days_left, ref_id=alert.ref_id, client_code=alert.client_code, name=alert.legal_name,
        gstin=alert.gstin, form_type=alert.form_type, section=alert.section, reply_due=alert.reply_due, demand=alert.demand,
        remarks=alert.remarks,
    )


@router.get("/notices/alerts", response_model=NoticeAlertsOut, dependencies=[Depends(exclusive)])
def pending_alerts(_: Operator, fy: FinancialYear = None) -> NoticeAlertsOut:
    """The open notices that are within a week of the reply deadline, within 48 hours, or overdue, which the partners
    have not been emailed about at that level yet, and who the email would go to. Sends nothing."""
    chosen = resolve_financial_year(fy)
    try:
        alerts = tracker.notice_alerts(chosen)
        recipients = tracker.alert_recipients()
    except FileNotFoundError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except (ValueError, OSError) as exc:
        raise _unprocessable(str(exc)) from exc
    return NoticeAlertsOut(recipients=recipients, alerts=[_alert_out(alert) for alert in alerts])


@router.post("/notices/alerts/send", response_model=AlertsSentOut, dependencies=[Depends(exclusive)])
def send_alerts(_: SendAlertsIn, operator: Operator, fy: FinancialYear = None) -> AlertsSentOut:
    """Email the partners about those notices. It needs the Gmail sender set in Settings, and each notice is reported
    once per level. Answers `sent: 0` when there was nothing new to report."""
    chosen = resolve_financial_year(fy)
    recipients = tracker.alert_recipients()
    if not recipients:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {"code": "no_recipients", "message": "Set PARTNER_ALERT_EMAILS or the Gmail sender so there is someone to email."},
        )
    try:
        sent = tracker.email_notice_alerts(chosen)
    except RuntimeError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, {"code": "email_not_configured", "message": str(exc)}) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except ValueError as exc:
        raise _unprocessable(str(exc)) from exc
    except OSError as exc:
        logger.exception("Could not send the notice alerts")
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "The email could not be sent. See the log for details.") from exc
    audit("notice alerts requested", fy=chosen, sent=sent, by=operator.username)
    return AlertsSentOut(sent=sent, recipients=recipients)
