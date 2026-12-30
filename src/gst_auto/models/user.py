"""Who can sign in to the API, and what they may do."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Role = Literal["viewer", "operator", "admin"]
ROLES: tuple[Role, ...] = ("viewer", "operator", "admin")  # weakest first: a role may do everything the ones before it may
DEFAULT_PRACTICE = "default"  # one practice per deployment; the field is where several would be told apart


@dataclass(frozen=True, slots=True)
class User:
    id: int
    username: str
    role: Role
    active: bool = True
    practice: str = DEFAULT_PRACTICE
    totp_enabled: bool = False  # two-factor sign-in (an authenticator app) is on
    email: str = ""  # lower case; what a sign-in through an identity provider is matched on
    password_login: bool = True  # False: no password was ever set, so the user can only sign in through the identity provider
    def allows(self, needed: Role) -> bool:
        """Whether this user's role is at least `needed`."""
        return ROLES.index(self.role) >= ROLES.index(needed)


@dataclass(frozen=True, slots=True)
class TokenPair:
    """What a sign-in or a refresh hands back: the short-lived access token and the single-use refresh token."""

    access_token: str
    refresh_token: str
    expires_in: int  # seconds the access token is good for
