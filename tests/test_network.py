"""Tests for the process-wide network settings."""
import socket
import subprocess
import sys

import pytest

from gst_auto.core import network


def test_force_ipv4_asks_the_resolver_for_ipv4_only(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[int] = []

    def fake_resolver(host: object, port: object, family: int = 0, *args: object) -> list[object]:
        asked.append(family)
        return []

    monkeypatch.setattr(network, "_original_getaddrinfo", fake_resolver)
    monkeypatch.setattr(socket, "getaddrinfo", socket.getaddrinfo)  # restored when the test ends

    network.force_ipv4()
    network.force_ipv4()  # calling it again must not wrap the resolver twice
    socket.getaddrinfo("smtp.gmail.com", 465, socket.AF_UNSPEC)

    assert asked == [socket.AF_INET]


def test_importing_the_mail_modules_leaves_name_resolution_alone() -> None:
    script = (
        "import socket\n"
        "before = socket.getaddrinfo\n"
        "import gst_auto.notify.send_reminders, gst_auto.notify.fetch_gmail_attachments\n"
        "import gst_auto.notify.send_vendor_reminders, gst_auto.pipeline.gstr3b_and_challan_alerts\n"
        "assert socket.getaddrinfo is before\n"
    )

    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=False)

    assert result.returncode == 0, result.stderr
