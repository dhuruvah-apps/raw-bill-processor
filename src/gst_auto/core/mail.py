"""Gmail connection details and sign-in shared by the reminder, alert and fetch modules."""
from __future__ import annotations

import imaplib
import os
import smtplib
import ssl

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 465
IMAP_HOST = "imap.gmail.com"
IMAP_PORT = 993
DEFAULT_PRACTICE_NAME = "Your Accounting Practice"
TIMEOUT_SECONDS = 20
SETUP_HINT = "Check the Gmail sender address and App Password in Settings."


def practice_name() -> str:
    """The firm name signed on emails: PRACTICE_NAME from Settings, or a placeholder."""
    return os.environ.get("PRACTICE_NAME", "").strip() or DEFAULT_PRACTICE_NAME


def gmail_credentials() -> tuple[str, str]:
    """``(sender address, app password)`` from the environment; blank when not set."""
    return (
        os.environ.get("GMAIL_SENDER", "").strip(),
        os.environ.get("GMAIL_APP_PASSWORD", "").replace(" ", "").strip(),
    )


def open_smtp(sender: str, password: str) -> smtplib.SMTP_SSL:
    """A signed-in Gmail SMTP connection. Raises RuntimeError with a plain message when it cannot be made."""
    try:
        server = smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, context=ssl.create_default_context(), timeout=TIMEOUT_SECONDS)
    except OSError as exc:
        raise RuntimeError(f"Could not reach {SMTP_HOST}:{SMTP_PORT} ({exc}). Check the internet connection.") from exc
    try:
        server.login(sender, password)
    except smtplib.SMTPAuthenticationError as exc:
        server.close()
        raise RuntimeError(f"Gmail refused the sign-in. {SETUP_HINT}") from exc
    return server


def open_imap(sender: str, password: str) -> imaplib.IMAP4_SSL:
    """A signed-in Gmail IMAP connection. Raises RuntimeError with a plain message when it cannot be made."""
    try:
        mail = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT, timeout=TIMEOUT_SECONDS)
    except OSError as exc:
        raise RuntimeError(f"Could not reach {IMAP_HOST}:{IMAP_PORT} ({exc}). Check the internet connection.") from exc
    try:
        mail.login(sender, password)
    except imaplib.IMAP4.error as exc:
        raise RuntimeError(f"Gmail refused the sign-in. {SETUP_HINT} (IMAP must be enabled in Gmail.)") from exc
    return mail
