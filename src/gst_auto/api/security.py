"""Passwords, access tokens, two-factor codes and the secret that signs them."""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
import time
from datetime import UTC, datetime, timedelta
from typing import cast

import jwt
import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from cryptography.fernet import Fernet, InvalidToken
from pyotp.totp import TOTP

from gst_auto.core import data_paths
from gst_auto.models import DEFAULT_PRACTICE, ROLES, Role

ACCESS_MINUTES = 15
REFRESH_DAYS = 14
MFA_MINUTES = 5  # how long after the password the second factor may be given
MIN_PASSWORD_LENGTH = 12
TOTP_PERIOD = 30
TOTP_DIGITS = 6
TOTP_ISSUER = "Raw Bill Processor"
RECOVERY_CODE_COUNT = 10
SECRET_VARIABLE = "GST_AUTO_API_SECRET"  # the name of the variable that may hold the key
REQUIRE_TOTP_VARIABLE = "GST_AUTO_API_REQUIRE_TOTP"  # the weakest role that must use two-factor sign-in, or "off"
DEFAULT_REQUIRE_TOTP = "admin"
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


# ---------- two-factor sign-in (TOTP) ----------
def create_mfa_token(user_id: int) -> str:
    """Proof that the password was right, good for a few minutes and only for giving the second factor. It is not an access token."""
    now = datetime.now(UTC)
    claims = {"iss": ISSUER, "typ": "mfa", "sub": str(user_id), "iat": now, "exp": now + timedelta(minutes=MFA_MINUTES), "jti": secrets.token_hex(8)}
    return jwt.encode(claims, signing_secret(), algorithm=ALGORITHM)


def decode_mfa_token(token: str) -> int:
    """The user id in a valid mfa token. Raises TokenError for anything else, an access token included."""
    try:
        claims = cast("dict[str, object]", jwt.decode(token, signing_secret(), algorithms=[ALGORITHM], issuer=ISSUER, options={"require": ["exp", "sub"]}))
        if claims.get("typ") != "mfa":
            raise TokenError("not an mfa token")
        return int(str(claims["sub"]))
    except (jwt.PyJWTError, ValueError) as exc:
        raise TokenError(str(exc)) from exc


def new_totp_secret() -> str:
    return pyotp.random_base32()


def totp_required_from() -> Role | None:
    """The weakest role that must use two-factor sign-in (that role and every stronger one), or None when it is optional for
    all. From GST_AUTO_API_REQUIRE_TOTP: ``off``, ``viewer``, ``operator`` or ``admin`` (the default). Raises RuntimeError for
    anything else, so a typo stops the server instead of switching the protection off."""
    value = os.environ.get(REQUIRE_TOTP_VARIABLE, "").strip().lower() or DEFAULT_REQUIRE_TOTP
    if value == "off":
        return None
    for role in ROLES:
        if value == role:
            return role
    raise RuntimeError(f"{REQUIRE_TOTP_VARIABLE} must be off, viewer, operator or admin (it is '{value}').")


def totp_required_for(role: Role) -> bool:
    weakest = totp_required_from()
    return weakest is not None and ROLES.index(role) >= ROLES.index(weakest)


def totp_uri(secret: str, username: str) -> str:
    """The otpauth:// address an authenticator app reads from a QR code."""
    return TOTP(secret, digits=TOTP_DIGITS, interval=TOTP_PERIOD).provisioning_uri(name=username, issuer_name=TOTP_ISSUER)


def clock() -> float:
    """Seconds since 1970, for the time step of a code; one place to change when a test needs another time."""
    return time.time()


def matching_totp_step(secret: str, code: str, after_step: int, now: float | None = None) -> int | None:
    """The time step `code` is the code of, or None. The step before and after the current one are accepted (clocks differ a
    little), but never one at or before `after_step`, so a code that was used once cannot be used again."""
    if len(code) != TOTP_DIGITS or not code.isdigit():
        return None
    totp = TOTP(secret, digits=TOTP_DIGITS, interval=TOTP_PERIOD)
    current = int((clock() if now is None else now) // TOTP_PERIOD)
    for step in (current - 1, current, current + 1):
        if step > after_step and hmac.compare_digest(totp.at(step * TOTP_PERIOD), code):
            return step
    return None


def _secret_box() -> Fernet:
    key = hashlib.sha256(b"gst-auto totp secret v1" + signing_secret().encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def seal_totp_secret(secret: str) -> str:
    """The secret as it is stored: encrypted with a key made from the signing secret, so the database alone does not give it up."""
    return _secret_box().encrypt(secret.encode("utf-8")).decode("ascii")


def open_totp_secret(sealed: str) -> str:
    """The secret again. Raises TokenError when it cannot be read, which happens after the signing secret was changed."""
    try:
        return _secret_box().decrypt(sealed.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise TokenError("the two-factor secret cannot be read with the current signing secret") from exc


def new_recovery_codes() -> list[str]:
    """One-time codes for when the phone is lost, like ``1a2b3-c4d5e-6f708-9a0b1``; shown once and stored only as digests."""
    codes: list[str] = []
    for _ in range(RECOVERY_CODE_COUNT):
        raw = secrets.token_hex(10)
        codes.append("-".join(raw[i : i + 5] for i in range(0, 20, 5)))
    return codes


def recovery_code_digest(code: str) -> str:
    """The digest of a recovery code typed with or without dashes, spaces and capitals."""
    plain = re.sub(r"[\s-]", "", code).lower()
    return hashlib.sha256(plain.encode("utf-8")).hexdigest()


def looks_like_recovery_code(code: str) -> bool:
    return re.fullmatch(r"[0-9a-f]{20}", re.sub(r"[\s-]", "", code).lower()) is not None
