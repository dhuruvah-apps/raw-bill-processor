"""Where the API's users and their refresh tokens are kept (a SQLite file in the workspace's data folder).

`UserStore` is the whole interface the rest of the API uses, so a different source of identity (an OpenID Connect
provider, say) can replace `SqliteUserStore` without touching the routers.
"""
from __future__ import annotations

import secrets
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Protocol

from gst_auto.api import security
from gst_auto.core import data_paths
from gst_auto.models import DEFAULT_PRACTICE, ROLES, Role, TokenPair, User

if TYPE_CHECKING:
    from collections.abc import Iterator

DATABASE_FILE = "api_users.sqlite3"
MAX_FAILED_LOGINS = 5
LOCK_MINUTES = 15
USERNAME_PATTERN = "abcdefghijklmnopqrstuvwxyz0123456789._-"
ADDED_COLUMNS = {  # added after the first release; an older database gets them when it is opened
    "totp_secret": "TEXT NOT NULL DEFAULT ''",
    "totp_enabled": "INTEGER NOT NULL DEFAULT 0",
    "totp_last_step": "INTEGER NOT NULL DEFAULT 0",
    "email": "TEXT NOT NULL DEFAULT ''",
    "password_enabled": "INTEGER NOT NULL DEFAULT 1",
}


class AuthError(Exception):
    """Sign-in or refresh was refused. The message is safe to show: it never says which part was wrong."""


class Locked(AuthError):
    """The account is locked after too many wrong passwords."""


class UserStore(Protocol):
    def create_user(self, username: str, password: str | None, role: Role, practice: str = ..., email: str = ...) -> User: ...
    def get(self, username: str) -> User | None: ...
    def get_by_id(self, user_id: int) -> User | None: ...
    def list_users(self) -> list[User]: ...
    def authenticate(self, username: str, password: str) -> User: ...
    def change_password(self, username: str, password: str) -> None: ...
    def update(self, username: str, role: Role | None = None, active: bool | None = None) -> User: ...
    def set_email(self, username: str, email: str) -> User: ...
    def issue_tokens(self, user: User) -> TokenPair: ...
    def rotate_refresh(self, refresh_token: str) -> tuple[User, TokenPair]: ...
    def revoke_refresh(self, refresh_token: str) -> None: ...
    def revoke_all(self, user_id: int) -> None: ...
    def begin_totp(self, username: str) -> str: ...
    def confirm_totp(self, username: str, code: str) -> list[str]: ...
    def verify_second_factor(self, user_id: int, code: str) -> User: ...
    def disable_totp(self, username: str) -> None: ...
    def find_by_identity(self, issuer: str, subject: str) -> User | None: ...
    def find_by_email(self, email: str) -> User | None: ...
    def link_identity(self, user_id: int, issuer: str, subject: str) -> None: ...
    def has_identity(self, user_id: int, issuer: str) -> bool: ...
    def unlink_identities(self, username: str) -> int: ...
    def create_oidc_user(self, email: str, role: Role = ...) -> User: ...


def clean_username(username: str) -> str:
    name = username.strip().lower()
    if not 3 <= len(name) <= 40 or any(ch not in USERNAME_PATTERN for ch in name):
        raise ValueError("The username must be 3 to 40 characters: letters, digits, dot, dash or underscore.")
    return name


def clean_email(email: str) -> str:
    """An e-mail address as stored (lower case). An empty one is allowed and means none. Raises ValueError for one that is not an address."""
    address = email.strip().lower()
    if not address:
        return ""
    local, _, domain = address.partition("@")
    if not local or "." not in domain or len(address) > 254 or any(ch.isspace() for ch in address) or address.count("@") != 1:
        raise ValueError(f"'{email.strip()}' is not an e-mail address.")
    return address


def _now() -> datetime:
    return datetime.now(UTC)


def _stamp(moment: datetime) -> str:
    return moment.isoformat()


class SqliteUserStore:
    def __init__(self, path: str | None = None) -> None:
        self._path = path
        with self._connect() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL,
                    practice TEXT NOT NULL DEFAULT 'default',
                    active INTEGER NOT NULL DEFAULT 1,
                    failed_logins INTEGER NOT NULL DEFAULT 0,
                    locked_until TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    totp_secret TEXT NOT NULL DEFAULT '',
                    totp_enabled INTEGER NOT NULL DEFAULT 0,
                    totp_last_step INTEGER NOT NULL DEFAULT 0,
                    email TEXT NOT NULL DEFAULT '',
                    password_enabled INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS refresh_tokens (
                    digest TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    expires_at TEXT NOT NULL,
                    revoked INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS recovery_codes (
                    digest TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    used INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS oidc_identities (
                    issuer TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    PRIMARY KEY (issuer, subject)
                );
                """
            )
            known = {str(column["name"]) for column in db.execute("PRAGMA table_info(users)")}
            for name, definition in ADDED_COLUMNS.items():
                if name not in known:
                    db.execute(f"ALTER TABLE users ADD COLUMN {name} {definition}")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS users_email ON users (email) WHERE email != ''")  # an address belongs to one user

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        location = self._path or str(data_paths.data_file(DATABASE_FILE))
        with closing(sqlite3.connect(location, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            with db:  # commits on success, rolls back on an error
                yield db

    @staticmethod
    def _user(row: sqlite3.Row) -> User:
        return User(
            int(row["id"]), str(row["username"]), _role(str(row["role"])), bool(row["active"]), str(row["practice"]), bool(row["totp_enabled"]),
            str(row["email"]), bool(row["password_enabled"]),
        )

    def create_user(
        self, username: str, password: str | None, role: Role, practice: str = DEFAULT_PRACTICE, email: str = "",
    ) -> User:
        """A new user. Without a password the user can only sign in through the identity provider, which needs an e-mail address to match on."""
        name = clean_username(username)
        address = clean_email(email)
        if password is None:
            if not address:
                raise ValueError("Give a password, or an e-mail address for signing in through the identity provider.")
            stored = security.hash_password(secrets.token_urlsafe(32))  # nobody knows it
        else:
            security.check_password_strength(password, name)
            stored = security.hash_password(password)
        with self._connect() as db:
            try:
                cursor = db.execute(
                    "INSERT INTO users (username, password_hash, role, practice, created_at, email, password_enabled) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (name, stored, role, practice, _stamp(_now()), address, int(password is not None)),
                )
            except sqlite3.IntegrityError as exc:
                taken = "e-mail address" if "email" in str(exc) else "username"
                raise ValueError(f"The {taken} '{address if taken == 'e-mail address' else name}' is already taken.") from exc
        return User(int(cursor.lastrowid or 0), name, role, True, practice, False, address, password is not None)

    def get(self, username: str) -> User | None:
        with self._connect() as db:
            row = db.execute("SELECT * FROM users WHERE username = ?", (username.strip().lower(),)).fetchone()
        return self._user(row) if row else None

    def get_by_id(self, user_id: int) -> User | None:
        with self._connect() as db:
            row = db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return self._user(row) if row else None

    def list_users(self) -> list[User]:
        with self._connect() as db:
            return [self._user(row) for row in db.execute("SELECT * FROM users ORDER BY username")]

    def authenticate(self, username: str, password: str) -> User:
        """The user, when the password is right and the account is open. Raises AuthError (Locked after repeated failures)."""
        failure: AuthError | None = None
        with self._connect() as db:
            row = db.execute("SELECT * FROM users WHERE username = ?", (username.strip().lower(),)).fetchone()
            stored = str(row["password_hash"]) if row else None
            correct = security.verify_password(stored, password)
            locked_until = str(row["locked_until"]) if row else ""
            if row is None:
                failure = AuthError("The username or password is not right.")
            elif locked_until and datetime.fromisoformat(locked_until) > _now():
                failure = Locked(f"Too many wrong passwords. Try again in {LOCK_MINUTES} minutes.")
            elif not correct or not row["active"] or not row["password_enabled"]:
                failed = int(row["failed_logins"]) + 1
                until = _stamp(_now() + timedelta(minutes=LOCK_MINUTES)) if failed >= MAX_FAILED_LOGINS else ""
                db.execute("UPDATE users SET failed_logins = ?, locked_until = ? WHERE id = ?", (0 if until else failed, until, row["id"]))
                failure = AuthError("The username or password is not right.")
            else:
                if not row["totp_enabled"]:  # with two-factor on, the count is cleared by the second factor, not by the password alone
                    db.execute("UPDATE users SET failed_logins = 0, locked_until = '' WHERE id = ?", (row["id"],))
                if security.needs_rehash(stored or ""):
                    db.execute("UPDATE users SET password_hash = ? WHERE id = ?", (security.hash_password(password), row["id"]))
        if failure is not None or row is None:  # the transaction has been committed: the failure count is kept
            raise failure or AuthError("The username or password is not right.")
        return self._user(row)

    def change_password(self, username: str, password: str) -> None:
        name = username.strip().lower()
        security.check_password_strength(password, name)
        with self._connect() as db:
            cursor = db.execute(
                "UPDATE users SET password_hash = ?, password_enabled = 1, failed_logins = 0, locked_until = '' WHERE username = ?",
                (security.hash_password(password), name),
            )
            if cursor.rowcount == 0:
                raise ValueError(f"There is no user '{name}'.")
            db.execute("UPDATE refresh_tokens SET revoked = 1 WHERE user_id = (SELECT id FROM users WHERE username = ?)", (name,))

    def update(self, username: str, role: Role | None = None, active: bool | None = None) -> User:
        """Change a user's role or whether they may sign in. The last active admin can be neither demoted nor disabled."""
        name = username.strip().lower()
        current = self.get(name)
        if current is None:
            raise ValueError(f"There is no user '{name}'.")
        new_role = role or current.role
        new_active = current.active if active is None else active
        losing_admin = current.role == "admin" and current.active and (new_role != "admin" or not new_active)
        if losing_admin and sum(user.role == "admin" and user.active for user in self.list_users()) <= 1:
            raise ValueError("There must be at least one active admin.")
        with self._connect() as db:
            db.execute("UPDATE users SET role = ?, active = ? WHERE id = ?", (new_role, int(new_active), current.id))
            if not new_active or new_role != current.role:
                db.execute("UPDATE refresh_tokens SET revoked = 1 WHERE user_id = ?", (current.id,))
        return replace(current, role=new_role, active=new_active)

    def issue_tokens(self, user: User) -> TokenPair:
        refresh = security.new_refresh_token()
        expires = _stamp(_now() + timedelta(days=security.REFRESH_DAYS))
        with self._connect() as db:
            db.execute(
                "INSERT INTO refresh_tokens (digest, user_id, expires_at) VALUES (?, ?, ?)",
                (security.refresh_token_digest(refresh), user.id, expires),
            )
            db.execute("DELETE FROM refresh_tokens WHERE expires_at < ?", (_stamp(_now() - timedelta(days=1)),))
        access = security.create_access_token(user.id, user.username, user.role, user.practice)
        return TokenPair(access, refresh, security.ACCESS_MINUTES * 60)

    def rotate_refresh(self, refresh_token: str) -> tuple[User, TokenPair]:
        """Swap a refresh token for a new pair. A token used twice means it leaked, so every token of that user is revoked."""
        digest = security.refresh_token_digest(refresh_token)
        invalid = AuthError("The refresh token is not valid.")
        failure: AuthError | None = None
        user_id = 0
        with self._connect() as db:
            row = db.execute("SELECT * FROM refresh_tokens WHERE digest = ?", (digest,)).fetchone()
            if row is None:
                failure = invalid
            elif row["revoked"]:
                db.execute("UPDATE refresh_tokens SET revoked = 1 WHERE user_id = ?", (row["user_id"],))
                failure = invalid
            elif datetime.fromisoformat(str(row["expires_at"])) < _now():
                failure = AuthError("The refresh token has expired. Sign in again.")
            else:
                db.execute("UPDATE refresh_tokens SET revoked = 1 WHERE digest = ?", (digest,))
                user_id = int(row["user_id"])
        if failure is not None:  # raised after the transaction, so that revoking the user's tokens is kept
            raise failure
        user = self.get_by_id(user_id)
        if user is None or not user.active:
            raise invalid
        return user, self.issue_tokens(user)

    def revoke_refresh(self, refresh_token: str) -> None:
        with self._connect() as db:
            db.execute("UPDATE refresh_tokens SET revoked = 1 WHERE digest = ?", (security.refresh_token_digest(refresh_token),))

    def revoke_all(self, user_id: int) -> None:
        with self._connect() as db:
            db.execute("UPDATE refresh_tokens SET revoked = 1 WHERE user_id = ?", (user_id,))

    # ---------- e-mail and the identity provider ----------
    def set_email(self, username: str, email: str) -> User:
        """Set (or, with an empty string, clear) the address a sign-in through the identity provider is matched on."""
        name = username.strip().lower()
        address = clean_email(email)
        with self._connect() as db:
            try:
                cursor = db.execute("UPDATE users SET email = ? WHERE username = ?", (address, name))
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"The e-mail address '{address}' belongs to another user.") from exc
            if cursor.rowcount == 0:
                raise ValueError(f"There is no user '{name}'.")
        user = self.get(name)
        if user is None:
            raise ValueError(f"There is no user '{name}'.")
        return user

    def find_by_identity(self, issuer: str, subject: str) -> User | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT users.* FROM users JOIN oidc_identities ON oidc_identities.user_id = users.id "
                "WHERE oidc_identities.issuer = ? AND oidc_identities.subject = ?",
                (issuer, subject),
            ).fetchone()
        return self._user(row) if row else None

    def find_by_email(self, email: str) -> User | None:
        address = clean_email(email)
        if not address:
            return None
        with self._connect() as db:
            row = db.execute("SELECT * FROM users WHERE email = ?", (address,)).fetchone()
        return self._user(row) if row else None

    def has_identity(self, user_id: int, issuer: str) -> bool:
        """Whether the user is already tied to a person at this provider."""
        with self._connect() as db:
            return db.execute("SELECT 1 FROM oidc_identities WHERE user_id = ? AND issuer = ?", (user_id, issuer)).fetchone() is not None

    def link_identity(self, user_id: int, issuer: str, subject: str) -> None:
        with self._connect() as db:
            db.execute("INSERT OR IGNORE INTO oidc_identities (issuer, subject, user_id) VALUES (?, ?, ?)", (issuer, subject, user_id))

    def unlink_identities(self, username: str) -> int:
        """Forget which provider accounts belong to the user, so the next sign-in is matched again from the e-mail address. Their
        sessions end. Returns how many were removed."""
        name = username.strip().lower()
        with self._connect() as db:
            row = db.execute("SELECT id FROM users WHERE username = ?", (name,)).fetchone()
            if row is None:
                raise ValueError(f"There is no user '{name}'.")
            removed = db.execute("DELETE FROM oidc_identities WHERE user_id = ?", (row["id"],)).rowcount
            db.execute("UPDATE refresh_tokens SET revoked = 1 WHERE user_id = ?", (row["id"],))
        return removed

    def create_oidc_user(self, email: str, role: Role = "viewer") -> User:
        """A user made from a verified provider sign-in: no password, and a username from the start of the address (with digits
        added when that is taken or too short)."""
        address = clean_email(email)
        base = "".join(ch for ch in address.partition("@")[0] if ch in USERNAME_PATTERN)[:36].ljust(3, "0")
        for attempt in range(100):
            candidate = base if attempt == 0 else f"{base}{attempt + 1}"
            try:
                return self.create_user(candidate, None, role, email=address)
            except ValueError as exc:
                if "e-mail address" in str(exc):
                    raise
        raise ValueError(f"No free username could be made for {address}.")

    # ---------- two-factor sign-in ----------
    def begin_totp(self, username: str) -> str:
        """Make a new secret for the user's authenticator app. It is not in force until `confirm_totp` has seen a code from it."""
        name = username.strip().lower()
        with self._connect() as db:
            row = db.execute("SELECT * FROM users WHERE username = ?", (name,)).fetchone()
            if row is None:
                raise ValueError(f"There is no user '{name}'.")
            if row["totp_enabled"]:
                raise ValueError("Two-factor sign-in is already on. Turn it off first to set it up again.")
            secret = security.new_totp_secret()
            db.execute(
                "UPDATE users SET totp_secret = ?, totp_last_step = 0 WHERE id = ?", (security.seal_totp_secret(secret), row["id"]),
            )
        return secret

    def confirm_totp(self, username: str, code: str) -> list[str]:
        """Turn two-factor sign-in on after a right code from the new secret, and return the recovery codes (shown only once)."""
        name = username.strip().lower()
        failure: AuthError | None = None
        codes: list[str] = []
        with self._connect() as db:
            row = db.execute("SELECT * FROM users WHERE username = ?", (name,)).fetchone()
            if row is None:
                raise ValueError(f"There is no user '{name}'.")
            if row["totp_enabled"]:
                raise ValueError("Two-factor sign-in is already on.")
            if not row["totp_secret"]:
                raise ValueError("Start the setup first.")
            failure = self._check_second_factor(db, row, code, pending=True)
            if failure is None:
                codes = security.new_recovery_codes()
                db.execute("DELETE FROM recovery_codes WHERE user_id = ?", (row["id"],))
                db.executemany(
                    "INSERT INTO recovery_codes (digest, user_id) VALUES (?, ?)",
                    [(security.recovery_code_digest(code), row["id"]) for code in codes],
                )
                db.execute("UPDATE users SET totp_enabled = 1 WHERE id = ?", (row["id"],))
        if failure is not None:  # raised after the transaction, so the failure count is kept
            raise failure
        return codes

    def verify_second_factor(self, user_id: int, code: str) -> User:
        """The user, when `code` is a right authenticator code or an unused recovery code. Wrong codes count toward the same lock-out as wrong passwords."""
        invalid = AuthError("The code is not right.")
        failure: AuthError | None = None
        with self._connect() as db:
            row = db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            if row is None or not row["active"] or not row["totp_enabled"]:
                failure = invalid
            else:
                failure = self._check_second_factor(db, row, code, pending=False)
        if failure is not None or row is None:
            raise failure or invalid
        return self._user(row)

    def disable_totp(self, username: str) -> None:
        """Turn two-factor sign-in off and forget the secret and the recovery codes. The user's sessions end."""
        name = username.strip().lower()
        with self._connect() as db:
            row = db.execute("SELECT id FROM users WHERE username = ?", (name,)).fetchone()
            if row is None:
                raise ValueError(f"There is no user '{name}'.")
            db.execute("UPDATE users SET totp_secret = '', totp_enabled = 0, totp_last_step = 0 WHERE id = ?", (row["id"],))
            db.execute("DELETE FROM recovery_codes WHERE user_id = ?", (row["id"],))
            db.execute("UPDATE refresh_tokens SET revoked = 1 WHERE user_id = ?", (row["id"],))

    @staticmethod
    def _check_second_factor(db: sqlite3.Connection, row: sqlite3.Row, code: str, *, pending: bool) -> AuthError | None:
        """Check a code inside the caller's transaction and record the outcome; None means it was right. A recovery code is
        tried first, so it works even when the stored secret can no longer be read."""
        locked_until = str(row["locked_until"])
        if locked_until and datetime.fromisoformat(locked_until) > _now():
            return Locked(f"Too many wrong attempts. Try again in {LOCK_MINUTES} minutes.")
        accepted = False
        problem: AuthError | None = None
        if not pending and security.looks_like_recovery_code(code):
            used = db.execute(
                "UPDATE recovery_codes SET used = 1 WHERE user_id = ? AND digest = ? AND used = 0",
                (row["id"], security.recovery_code_digest(code)),
            )
            accepted = used.rowcount > 0
        else:
            try:
                step = security.matching_totp_step(security.open_totp_secret(str(row["totp_secret"])), code.strip(), int(row["totp_last_step"]))
            except security.TokenError:
                problem = AuthError("The two-factor secret cannot be read. Ask an admin to reset your two-factor sign-in.")
            else:
                if step is not None:
                    accepted = True
                    db.execute("UPDATE users SET totp_last_step = ? WHERE id = ?", (step, row["id"]))
        if accepted:
            db.execute("UPDATE users SET failed_logins = 0, locked_until = '' WHERE id = ?", (row["id"],))
            return None
        failed = int(row["failed_logins"]) + 1
        until = _stamp(_now() + timedelta(minutes=LOCK_MINUTES)) if failed >= MAX_FAILED_LOGINS else ""
        db.execute("UPDATE users SET failed_logins = ?, locked_until = ? WHERE id = ?", (0 if until else failed, until, row["id"]))
        return problem or AuthError("The code is not right.")


def _role(value: str) -> Role:
    for role in ROLES:
        if role == value:
            return role
    raise ValueError(f"Unknown role '{value}' in the user database.")
