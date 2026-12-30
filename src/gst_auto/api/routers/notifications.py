"""Notifications: reminder emails to clients who have not uploaded, and fetching what clients emailed."""
import logging
from typing import Literal

from fastapi import APIRouter, HTTPException, Response, status

from gst_auto.api.deps import Jobs, Operator
from gst_auto.api.params import Period, resolve_period
from gst_auto.api.routers.jobs import submit_job
from gst_auto.api.schemas import (
    FetchGmailIn,
    JobOut,
    ReminderPlanOut,
    ReminderTargetOut,
    SendRemindersIn,
    SendVendorRemindersIn,
    VendorReminderPlanOut,
    VendorReminderTargetOut,
)
from gst_auto.core.mail import gmail_credentials
from gst_auto.models import ReminderTarget, VendorReminderTarget
from gst_auto.notify import fetch_gmail_attachments, send_reminders, send_vendor_reminders

router = APIRouter(prefix="/notifications", tags=["notifications"])
logger = logging.getLogger(__name__)
_period = resolve_period


def _need_gmail() -> None:
    """Refuse early, as the desktop app does, instead of failing inside a job."""
    sender, password = gmail_credentials()
    if not sender or not password:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {"code": "email_not_configured", "message": "Set GMAIL_SENDER and GMAIL_APP_PASSWORD first (PUT /settings/secrets)."},
        )


def _action(value: str) -> Literal["SEND", "NO_EMAIL", "ALREADY_SENT"]:
    for known in ("SEND", "NO_EMAIL", "ALREADY_SENT"):
        if value == known:
            return known
    raise ValueError(f"Unknown reminder action '{value}'.")


def _target_out(target: ReminderTarget) -> ReminderTargetOut:
    return ReminderTargetOut(
        client_code=target.code, name=target.name, gstin=target.gstin, email=target.email, action=_action(target.action),
    )


def _plan(period: str) -> list[ReminderTarget]:
    try:
        return send_reminders.plan_reminders(period)
    except FileNotFoundError as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {"code": "scan_needed", "message": f"There is no list of clients to remind for {period}. Run POST /compliance/uploads/scan first."},
        ) from exc


@router.get("/reminders", response_model=ReminderPlanOut)
def reminder_plan(_: Operator, period: Period = None) -> ReminderPlanOut:
    """Who a reminder run would email for the period, and who it would skip (no email address, or already reminded).
    It uses the list the last upload scan made. Sends nothing."""
    chosen = _period(period)
    targets = _plan(chosen)
    return ReminderPlanOut(
        period=chosen,
        to_send=sum(target.action == send_reminders.SEND for target in targets),
        no_email=sum(target.action == send_reminders.NO_EMAIL for target in targets),
        already_sent=sum(target.action == send_reminders.ALREADY_SENT for target in targets),
        targets=[_target_out(target) for target in targets],
    )


@router.post("/reminders/send", response_model=JobOut, status_code=status.HTTP_202_ACCEPTED)
def send_client_reminders(_: SendRemindersIn, operator: Operator, jobs: Jobs, response: Response, period: Period = None) -> JobOut:
    """Email every client on the reminder list who has an address and was not reminded for this period yet. It takes a
    pause between emails, so it runs as a job; poll GET /jobs/{id}. The result lists `sent`, `skipped` and `failed`."""
    chosen = _period(period)
    _need_gmail()
    if not any(target.action == send_reminders.SEND for target in _plan(chosen)):
        raise HTTPException(status.HTTP_409_CONFLICT, {"code": "nothing_to_send", "message": f"No client needs a reminder for {chosen}."})

    def work() -> dict[str, object]:
        result = send_reminders.send_batch_reminders(chosen)
        return {
            "period": chosen, "sent": result.sent, "skipped": result.skipped,
            "failed": [{"client": client, "reason": reason} for client, reason in result.failed],
        }

    return submit_job(jobs, response, "send-reminders", operator.username, work)


@router.post("/gmail/fetch", response_model=JobOut, status_code=status.HTTP_202_ACCEPTED)
def fetch_gmail(body: FetchGmailIn, operator: Operator, jobs: Jobs, response: Response, period: Period = None) -> JobOut:
    """Save the bills clients emailed into their upload folders, and record GSTR-3B approval replies. Emails are only
    read, never marked as read, and one is never saved twice. It runs as a job; poll GET /jobs/{id}. Fetched files are
    then read with POST /bills/process. The result lists the files saved, the clients, the approvals and the emails
    that matched no client."""
    chosen = _period(period)
    _need_gmail()

    def work() -> dict[str, object]:
        result = fetch_gmail_attachments.fetch_attachments_and_approvals(chosen, unread_only=not body.include_read)
        return {
            "period": chosen, "saved_files": result.saved_files, "clients": result.clients, "approvals": result.approvals,
            "unmatched": [
                {"sender": email.sender, "subject": email.subject, "attachments": email.attachments} for email in result.unmatched
            ],
        }

    return submit_job(jobs, response, "fetch-gmail", operator.username, work)


# ---------- vendors ----------
def _vendor_target_out(target: VendorReminderTarget) -> VendorReminderTargetOut:
    return VendorReminderTargetOut(
        client_code=target.client_code, client_name=target.client_name, client_gstin=target.client_gstin, supplier_gstin=target.supplier_gstin,
        supplier_name=target.supplier_name, supplier_email=target.supplier_email, invoices=target.invoices, itc_at_risk=target.itc_at_risk,
        action=_action(target.action),
    )


def _vendor_plan(period: str) -> list[VendorReminderTarget]:
    try:
        return send_vendor_reminders.plan_vendor_reminders(period)
    except FileNotFoundError as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {"code": "reconcile_needed", "message": f"There is no vendor follow-up list for {period}. Run POST /gstr2b/reconcile first."},
        ) from exc


@router.get("/vendor-reminders", response_model=VendorReminderPlanOut)
def vendor_reminder_plan(_: Operator, period: Period = None) -> VendorReminderPlanOut:
    """Which vendors would be emailed about invoices a client booked that GSTR-2B does not show or shows differently, one per
    client and vendor, and which would be skipped (no e-mail address in the vendor master data, or already emailed for this
    period). It uses the list the last GSTR-2B reconciliation made. Sends and writes nothing."""
    chosen = _period(period)
    targets = _vendor_plan(chosen)
    return VendorReminderPlanOut(
        period=chosen,
        to_send=sum(target.action == send_vendor_reminders.SEND for target in targets),
        no_email=sum(target.action == send_vendor_reminders.NO_EMAIL for target in targets),
        already_sent=sum(target.action == send_vendor_reminders.ALREADY_SENT for target in targets),
        targets=[_vendor_target_out(target) for target in targets],
    )


@router.post("/vendor-reminders/send", response_model=JobOut, status_code=status.HTTP_202_ACCEPTED)
def send_vendor_itc_reminders(body: SendVendorRemindersIn, operator: Operator, jobs: Jobs, response: Response, period: Period = None) -> JobOut:
    """Email the vendors on the plan who have an address and were not emailed for this period yet. These go to people outside
    the practice, so check the plan first. It pauses between emails, so it runs as a job; poll GET /jobs/{id}. The result
    lists `sent`, `skipped` and `failed`; a vendor whose email failed is tried again next time."""
    chosen = _period(period)
    _need_gmail()
    if not any(target.action == send_vendor_reminders.SEND for target in _vendor_plan(chosen)):
        raise HTTPException(status.HTTP_409_CONFLICT, {"code": "nothing_to_send", "message": f"No vendor needs a reminder for {chosen}."})

    def work() -> dict[str, object]:
        result = send_vendor_reminders.send_vendor_itc_reminders(chosen, cc_client=body.cc_client)
        return {
            "period": chosen, "sent": result.sent, "skipped": result.skipped,
            "failed": [{"vendor": vendor, "reason": reason} for vendor, reason in result.failed],
        }

    return submit_job(jobs, response, "send-vendor-reminders", operator.username, work)
