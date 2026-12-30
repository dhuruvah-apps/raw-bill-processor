"""The tuning settings (data/app_settings.json) and the secrets kept in .env (write-only)."""
import os

from fastapi import APIRouter, Depends, HTTPException

from gst_auto.api.deps import UNPROCESSABLE, Admin, Viewer, exclusive
from gst_auto.api.schemas import (
    SecretName,
    SecretsStatusOut,
    SecretsUpdateIn,
    SettingOut,
    SettingsResetIn,
    SettingsUpdateIn,
)
from gst_auto.core import app_settings, log_config
from gst_auto.core.log_config import audit
from gst_auto.core.secrets import save_settings

router = APIRouter(prefix="/settings", tags=["settings"])
SECRET_NAMES: tuple[SecretName, ...] = ("GEMINI_API_KEY", "GMAIL_SENDER", "GMAIL_APP_PASSWORD", "PARTNER_ALERT_EMAILS", "PRACTICE_NAME")


def _out(key: str) -> SettingOut:
    setting = app_settings.definition(key)
    return SettingOut(
        key=key, group=setting.group, kind=setting.kind, value=app_settings.current(key), default=setting.default,
        is_default=app_settings.is_default(key), minimum=setting.minimum, maximum=setting.maximum,
    )


@router.get("", response_model=list[SettingOut])
def list_settings(_: Viewer) -> list[SettingOut]:
    """Every setting with its current value and its default, in the order the Settings screen shows them."""
    return [_out(setting.key) for setting in app_settings.SETTINGS]


@router.put("", response_model=list[SettingOut], dependencies=[Depends(exclusive)])
def update_settings(body: SettingsUpdateIn, admin: Admin) -> list[SettingOut]:
    """Save settings by key. Every value is checked first: if any is wrong nothing is saved, and the 422 names it."""
    unknown = sorted(set(body.values) - {setting.key for setting in app_settings.SETTINGS})
    if unknown:
        raise HTTPException(UNPROCESSABLE, f"Unknown setting: {', '.join(unknown)}")
    try:
        app_settings.save(body.values)
    except app_settings.SettingError as exc:
        raise HTTPException(UNPROCESSABLE, {"setting": exc.key, "reason": exc.reason}) from exc
    log_config.set_level()
    audit("settings updated", keys=",".join(sorted(body.values)), by=admin.username)
    return [_out(key) for key in body.values]


@router.post("/reset", response_model=list[SettingOut], dependencies=[Depends(exclusive)])
def reset_settings(body: SettingsResetIn, admin: Admin) -> list[SettingOut]:
    """Put settings back to their defaults."""
    unknown = sorted(set(body.keys) - {setting.key for setting in app_settings.SETTINGS})
    if unknown:
        raise HTTPException(UNPROCESSABLE, f"Unknown setting: {', '.join(unknown)}")
    app_settings.reset(body.keys)
    log_config.set_level()
    audit("settings reset", keys=",".join(sorted(body.keys)), by=admin.username)
    return [_out(key) for key in body.keys]


@router.get("/secrets", response_model=SecretsStatusOut)
def secrets_status(_: Admin) -> SecretsStatusOut:
    """Which of the .env settings are filled in. The API key and the Gmail password are never returned."""
    return SecretsStatusOut(
        configured={name: bool(os.environ.get(name, "").strip()) for name in SECRET_NAMES},
        practice_name=os.environ.get("PRACTICE_NAME", ""),
        gmail_sender=os.environ.get("GMAIL_SENDER", ""),
        partner_alert_emails=os.environ.get("PARTNER_ALERT_EMAILS", ""),
    )


@router.put("/secrets", response_model=SecretsStatusOut, dependencies=[Depends(exclusive)])
def update_secrets(body: SecretsUpdateIn, admin: Admin) -> SecretsStatusOut:
    """Set the .env settings. A value left out is unchanged; an empty string clears it. Only the names are logged."""
    values = {name: value.strip() for name, value in body.model_dump(exclude_none=True).items()}
    if not values:
        raise HTTPException(UNPROCESSABLE, "Nothing to change.")
    try:
        save_settings(values)
    except (ValueError, OSError) as exc:
        raise HTTPException(UNPROCESSABLE, str(exc)) from exc
    audit("secrets updated", names=",".join(sorted(values)), by=admin.username)
    return secrets_status(admin)
