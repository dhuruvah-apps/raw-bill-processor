"""Where the API's users and their refresh tokens are kept (a SQLite file in the workspace's data folder).

`UserStore` is the whole interface the rest of the API uses, so a different source of identity (an OpenID Connect
provider, say) can replace `SqliteUserStore` without touching the routers.
"""
from __future__ import annotations

import sqlite3
from contextlib import closing, contextmanager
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


class AuthError(Exception):
    """Sign-in or refresh was refused. The message is safe to show: it never says which part was wrong."""


class Locked(AuthError):
    """The account is locked after too many wrong passwords."""


class UserStore(Protocol):
    def create_user(self, username: str, password: str, role: Role, practice: str = ...) -> User: ...
    def get(self, username: str) -> User | None: ...
    def get_by_id(self, user_id: int) -> User | None: ...
    def list_users(self) -> list[User]: ...
    def authenticate(self, username: str, password: str) -> User: ...
    def change_password(self, username: str, password: str) -> None: ...
    def update(self, username: str, role: Role | None = None, active: bool | None = None) -> User: ...
    def issue_tokens(self, user: User) -> TokenPair: ...
    def rotate_refresh(self, refresh_token: str) -> tuple[User, TokenPair]: ...
    def revoke_refresh(self, refresh_token: str) -> None: ...
    def revoke_all(self, user_id: int) -> None: ...


def clean_username(username: str) -> str:
    name = username.strip().lower()
    if not 3 <= len(name) <= 40 or any(ch not in USERNAME_PATTERN for ch in name):
        raise ValueError("The username must be 3 to 40 characters: letters, digits, dot, dash or underscore.")
    return name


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
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS refresh_tokens (
                    digest TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    expires_at TEXT NOT NULL,
                    revoked INTEGER NOT NULL DEFAULT 0
                );
                """
            )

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
        return User(int(row["id"]), str(row["username"]), _role(str(row["role"])), bool(row["active"]), str(row["practice"]))

    def create_user(self, username: str, password: str, role: Role, practice: str = DEFAULT_PRACTICE) -> User:
        name = clean_username(username)
        security.check_password_strength(password, name)
        with self._connect() as db:
            try:
                cursor = db.execute(
                    "INSERT INTO users (username, password_hash, role, practice, created_at) VALUES (?, ?, ?, ?, ?)",
                    (name, security.hash_password(password), role, practice, _stamp(_now())),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"The username '{name}' is already taken.") from exc
        return User(int(cursor.lastrowid or 0), name, role, True, practice)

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
            elif not correct or not row["active"]:
                failed = int(row["failed_logins"]) + 1
                until = _stamp(_now() + timedelta(minutes=LOCK_MINUTES)) if failed >= MAX_FAILED_LOGINS else ""
                db.execute("UPDATE users SET failed_logins = ?, locked_until = ? WHERE id = ?", (0 if until else failed, until, row["id"]))
                failure = AuthError("The username or password is not right.")
            else:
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
                "UPDATE users SET password_hash = ?, failed_logins = 0, locked_until = '' WHERE username = ?",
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
        return User(current.id, current.username, new_role, new_active, current.practice)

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


def _role(value: str) -> Role:
    for role in ROLES:
        if role == value:
            return role
    raise ValueError(f"Unknown role '{value}' in the user database.")
