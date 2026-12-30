"""User administration (admin only)."""
from dataclasses import replace

from fastapi import APIRouter, Depends, HTTPException, status

from gst_auto.api.deps import UNPROCESSABLE, Admin, Store, exclusive
from gst_auto.api.routers.auth import user_out
from gst_auto.api.schemas import UserCreateIn, UserOut, UserUpdateIn
from gst_auto.core.log_config import audit

router = APIRouter(prefix="/users", tags=["users"])


@router.get("", response_model=list[UserOut])
def list_users(_: Admin, store: Store) -> list[UserOut]:
    return [user_out(user) for user in store.list_users()]


@router.post("", response_model=UserOut, status_code=status.HTTP_201_CREATED, dependencies=[Depends(exclusive)])
def create_user(body: UserCreateIn, admin: Admin, store: Store) -> UserOut:
    """Make a user. With a password they can sign in with it; without one (and with an `email`) they can only sign in through the
    identity provider, which matches them on that address."""
    try:
        user = store.create_user(body.username, body.password, body.role, email=body.email)
    except ValueError as exc:
        raise HTTPException(UNPROCESSABLE, str(exc)) from exc
    audit("user created", user=user.username, role=user.role, by=admin.username, password=user.password_login, email=bool(user.email))
    return user_out(user)


@router.delete("/{username}/totp", response_model=UserOut)
def reset_totp(username: str, admin: Admin, store: Store) -> UserOut:
    """Turn a user's two-factor sign-in off, for when they have lost their phone and recovery codes. Their sessions end, and
    they can set it up again after signing in with their password."""
    found = store.get(username)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"There is no user '{username}'.")
    store.disable_totp(username)
    audit("totp reset", user=found.username, by=admin.username)
    return user_out(replace(found, totp_enabled=False))


@router.delete("/{username}/oidc", response_model=UserOut)
def unlink_identity(username: str, admin: Admin, store: Store) -> UserOut:
    """Forget which identity-provider account belongs to a user, for when the wrong person was matched or the account
    changed hands. The next provider sign-in is matched again from the user's e-mail address. Their sessions end."""
    found = store.get(username)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"There is no user '{username}'.")
    removed = store.unlink_identities(username)
    audit("oidc identity unlinked", user=found.username, removed=removed, by=admin.username)
    return user_out(found)


@router.patch("/{username}", response_model=UserOut, dependencies=[Depends(exclusive)])
def update_user(username: str, body: UserUpdateIn, admin: Admin, store: Store) -> UserOut:
    """Change a user's role, switch them off or on, set their e-mail address, or set a new password (which signs them out
    everywhere)."""
    try:
        if body.role is None and body.active is None and body.new_password is None and body.email is None:
            raise ValueError("Nothing to change: give a role, active, email or new_password.")
        if body.email is not None:
            store.set_email(username, body.email)
        user = store.update(username, role=body.role, active=body.active)
        if body.new_password is not None:
            store.change_password(username, body.new_password)
            user = replace(user, password_login=True)
        if body.email is not None:
            user = replace(user, email=body.email.strip().lower())
    except ValueError as exc:
        raise HTTPException(UNPROCESSABLE, str(exc)) from exc
    changed = [
        name for name, value in (("role", body.role), ("active", body.active), ("email", body.email), ("password", body.new_password))
        if value is not None
    ]
    audit("user updated", user=user.username, changed=",".join(changed), by=admin.username)
    return user_out(user)
