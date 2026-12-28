"""Tests for the shared Gmail connection details and sign-in."""
from __future__ import annotations

import imaplib
import smtplib
from typing import ClassVar

import pytest

from gst_auto.core import mail


class FakeSmtp:
    instances: ClassVar[list[FakeSmtp]] = []
    refuse_login: ClassVar[bool] = False

    def __init__(self, host: str, port: int, *, context: object = None, timeout: object = None) -> None:
        self.address = (host, port)
        self.logged_in: tuple[str, str] | None = None
        self.instances.append(self)

    def login(self, user: str, password: str) -> None:
        if self.refuse_login:
            raise smtplib.SMTPAuthenticationError(535, b"bad credentials")
        self.logged_in = (user, password)

    def close(self) -> None:
        pass


class FakeImap:
    instances: ClassVar[list[FakeImap]] = []
    refuse_login: ClassVar[bool] = False

    def __init__(self, host: str, port: int, *, timeout: object = None) -> None:
        self.address = (host, port)
        self.logged_in: tuple[str, str] | None = None
        self.instances.append(self)

    def login(self, user: str, password: str) -> None:
        if self.refuse_login:
            raise imaplib.IMAP4.error("LOGIN failed")
        self.logged_in = (user, password)


@pytest.fixture(autouse=True)
def fakes(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeSmtp.instances, FakeSmtp.refuse_login = [], False
    FakeImap.instances, FakeImap.refuse_login = [], False
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSmtp)
    monkeypatch.setattr(imaplib, "IMAP4_SSL", FakeImap)


def test_gmails_real_server_names_are_used() -> None:
    mail.open_smtp("firm@example.com", "pw")
    mail.open_imap("firm@example.com", "pw")

    (smtp,), (imap,) = FakeSmtp.instances, FakeImap.instances
    assert (smtp.address, smtp.logged_in) == (("smtp.gmail.com", 465), ("firm@example.com", "pw"))
    assert (imap.address, imap.logged_in) == (("imap.gmail.com", 993), ("firm@example.com", "pw"))


def test_a_refused_sign_in_says_what_to_check() -> None:
    FakeSmtp.refuse_login = FakeImap.refuse_login = True

    for connect in (mail.open_smtp, mail.open_imap):
        with pytest.raises(RuntimeError, match=r"Gmail refused the sign-in.*Settings"):
            connect("firm@example.com", "wrong")


def test_an_unreachable_server_is_reported_plainly(monkeypatch: pytest.MonkeyPatch) -> None:
    def offline(*_args: object, **_kwargs: object) -> None:
        raise OSError("timed out")

    monkeypatch.setattr(smtplib, "SMTP_SSL", offline)
    monkeypatch.setattr(imaplib, "IMAP4_SSL", offline)

    with pytest.raises(RuntimeError, match=r"Could not reach smtp\.gmail\.com:465 \(timed out\)"):
        mail.open_smtp("firm@example.com", "pw")
    with pytest.raises(RuntimeError, match=r"Could not reach imap\.gmail\.com:993"):
        mail.open_imap("firm@example.com", "pw")


def test_credentials_ignore_spaces_in_the_app_password(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GMAIL_SENDER", " firm@example.com ")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "abcd efgh ijkl mnop")

    assert mail.gmail_credentials() == ("firm@example.com", "abcdefghijklmnop")


def test_the_firm_name_comes_from_settings_with_a_placeholder_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PRACTICE_NAME", raising=False)
    assert mail.practice_name() == mail.DEFAULT_PRACTICE_NAME

    monkeypatch.setenv("PRACTICE_NAME", " Dhuruvah & Co ")
    assert mail.practice_name() == "Dhuruvah & Co"
