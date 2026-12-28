"""Network settings applied once when the program starts."""
from __future__ import annotations

import socket
from typing import Literal

_AddrInfo = list[
    tuple[Literal[socket.AddressFamily.AF_INET], socket.SocketKind, int, str, tuple[str, int]]
    | tuple[
        Literal[socket.AddressFamily.AF_INET6],
        socket.SocketKind,
        int,
        str,
        tuple[str, int, int, int] | tuple[int, bytes],
    ]
]
_original_getaddrinfo = socket.getaddrinfo


def _ipv4_only_getaddrinfo(
    host: bytes | str | None,
    port: bytes | str | int | None,
    family: int = 0,
    type: int = 0,
    proto: int = 0,
    flags: int = 0,
) -> _AddrInfo:
    return _original_getaddrinfo(host, port, socket.AF_INET, type, proto, flags)


def force_ipv4() -> None:
    """Resolve every host name to an IPv4 address, for the whole process (Gmail, Gemini and the rest).

    Indian mobile hotspots often advertise an IPv6 route that goes nowhere, so a connection that tries IPv6 first
    hangs until it times out. Safe to call more than once.
    """
    socket.getaddrinfo = _ipv4_only_getaddrinfo
