"""Passwords, access tokens and the secret that signs them."""
from __future__ import annotations

import hashlib
import os
import re
import secrets
from datetime import UTC, datetime, timedelta
from typing import cast

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from gst_auto.core import data_paths
from gst_auto.models import DEFAULT_PRACTICE

ACCESS_MINUTES = 15
REFRESH_DAYS = 14
MIN_PASSWORD_LENGTH = 12
SECRET_VARIABLE = "GST_AUTO_API_SECRET"  # the name of the variable that may hold the key
SECRET_FILE = "api_secret.key"  # where a generated key is kept, in data/
MIN_SECRET_LENGTH = 32
ALGORITHM = "HS256"
ISSUER = "gst-auto"

_hasher = PasswordHasher()
_DUMMY_HASH = _hasher.hash("a password nobody has")  # verified when the user does not exist, so timing does not tell


class TokenError(Exception):
    """A token that is missing, expired, forged or of the wrong kind."""


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(stored_hash: str | None, password: str) -> bool:
    """Whether `password` matches. With no stored hash (unknown user) a dummy is checked, so the time taken is alike."""
    try:
        return _hasher.verify(stored_hash or _DUMMY_HASH, password) and stored_hash is not None
    except (VerificationError, InvalidHashError):
        return False


def needs_rehash(stored_hash: str) -> bool:
    return _hasher.check_needs_rehash(stored_hash)


def check_password_strength(password: str, username: str) -> None:
    """Raise ValueError saying what is wrong with a new password."""
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"The password must be at least {MIN_PASSWORD_LENGTH} characters long.")
    if username.lower() in password.lower():
        raise ValueError("The password must not contain the username.")
    if len(set(password)) < 5 or re.fullmatch(r"(.)\1+", password):
        raise ValueError("The password is too repetitive.")


def signing_secret() -> str:
    """The key access tokens are signed with: GST_AUTO_API_SECRET, or one generated into data/ on first use."""
    configured = os.environ.get(SECRET_VARIABLE, "").strip()
    if configured:
        if len(configured) < MIN_SECRET_LENGTH:
            raise RuntimeError(f"{SECRET_VARIABLE} must be at least {MIN_SECRET_LENGTH} characters long.")
        return configured
    path = data_paths.data_file(SECRET_FILE)
    if path.exists():
        return path.read_text(encoding="utf-8").strip()
    generated = secrets.token_urlsafe(48)
    path.write_text(generated, encoding="utf-8")
    try:
        path.chmod(0o600)  # owner only, where the system supports it
    except OSError:
        pass
    return generated


def create_access_token(user_id: int, username: str, role: str, practice: str = DEFAULT_PRACTICE) -> str:
    now = datetime.now(UTC)
    claims = {
        "iss": ISSUER, "typ": "access", "sub": str(user_id), "name": username, "role": role, "practice": practice,
        "iat": now, "exp": now + timedelta(minutes=ACCESS_MINUTES), "jti": secrets.token_hex(8),
    }
    return jwt.encode(claims, signing_secret(), algorithm=ALGORITHM)


def decode_access_token(token: str) -> dict[str, object]:
    """The claims of a valid access token. Raises TokenError for anything else."""
    try:
        claims = cast(
            "dict[str, object]",
            jwt.decode(token, signing_secret(), algorithms=[ALGORITHM], issuer=ISSUER, options={"require": ["exp", "sub"]}),
        )
    except jwt.PyJWTError as exc:
        raise TokenError(str(exc)) from exc
    if claims.get("typ") != "access":
        raise TokenError("not an access token")
    return claims


def new_refresh_token() -> str:
    return secrets.token_urlsafe(48)


def refresh_token_digest(token: str) -> str:
    """What is stored for a refresh token: the token itself is never kept."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
