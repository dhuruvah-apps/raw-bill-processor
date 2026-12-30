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
    try:
        user = store.create_user(body.username, body.password, body.role)
    except ValueError as exc:
        raise HTTPException(UNPROCESSABLE, str(exc)) from exc
    audit("user created", user=user.username, role=user.role, by=admin.username)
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


@router.patch("/{username}", response_model=UserOut, dependencies=[Depends(exclusive)])
def update_user(username: str, body: UserUpdateIn, admin: Admin, store: Store) -> UserOut:
    """Change a user's role, switch them off or on, or set a new password (which signs them out everywhere)."""
    try:
        if body.role is not None or body.active is not None:
            user = store.update(username, role=body.role, active=body.active)
        elif body.new_password is None:
            raise ValueError("Nothing to change: give a role, active or new_password.")
        else:
            found = store.get(username)
            if found is None:
                raise ValueError(f"There is no user '{username}'.")
            user = found
        if body.new_password is not None:
            store.change_password(username, body.new_password)
    except ValueError as exc:
        raise HTTPException(UNPROCESSABLE, str(exc)) from exc
    changed = [name for name, value in (("role", body.role), ("active", body.active), ("password", body.new_password)) if value is not None]
    audit("user updated", user=user.username, changed=",".join(changed), by=admin.username)
    return user_out(user)
