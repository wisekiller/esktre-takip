import base64
import hashlib
import hmac
import json
import os
from datetime import time

from cryptography.fernet import Fernet
from sqlmodel import Session, select

from app.core.account_scope import account_scope, current_account
from app.core.config import APP_USER, DEFAULTS, EDITABLE_PARAMETER_DEFAULTS, SETTINGS, runtime_clock
from app.persistence.database import engine
from app.persistence.models import AccountIntegration, AppSetting, AppUser

SECRET_FIELDS = {"gemini_api_key", "email_password", "telegram_bot_token"}
PANEL_NAME_KEY = "global_panel_name"


def account_cipher(user_id: int, purpose: str = "hesap"):
    secret = os.environ.get("INTEGRATION_ENCRYPTION_KEY") or SETTINGS.secret_key
    key = hmac.new(secret.encode(), f"ekstre:{purpose}:{user_id}".encode(), hashlib.sha256).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def integration_settings():
    actor = current_account.get()
    if actor:
        with Session(engine) as db:
            record = db.get(AccountIntegration, actor.id)
            if record:
                settings = json.loads(
                    account_cipher(actor.id).decrypt(record.encrypted_settings.encode())
                )
                return _account_preferences(settings)
    result = {
        "gemini_api_key": "",
        "email_user": "",
        "email_password": "",
        "mail_folder": DEFAULTS["MAIL_FOLDER"],
        "telegram_bot_token": "",
        "telegram_chat_id": "",
        "app_name": SETTINGS.app_name,
        **{key.lower(): value for key, value in EDITABLE_PARAMETER_DEFAULTS.items()},
    }
    if actor is None or actor.legacy:
        for key in (
            "gemini_api_key",
            "email_user",
            "email_password",
            "telegram_bot_token",
            "telegram_chat_id",
        ):
            result[key] = getattr(SETTINGS, key)
        result["mail_folder"] = SETTINGS.mail_folder
        result.update(
            {
                key.lower(): runtime_clock(key).strftime("%H:%M")
                for key in EDITABLE_PARAMETER_DEFAULTS
            }
        )
    return _account_preferences(result)


def mail_ready(settings):
    return bool(
        settings.get("mail_enabled", True)
        and settings.get("email_user", "").strip()
        and settings.get("email_password", "").strip()
    )


def _account_preferences(settings):
    if not isinstance(settings, dict):
        raise TypeError("Geçersiz hesap ayarları.")
    # Eski hesaplarda açık bir tercih yoksa mevcut bağlantıyı koru.
    settings.setdefault("mail_enabled", mail_ready(settings))
    settings.setdefault(
        "telegram_enabled",
        bool(settings.get("telegram_bot_token") and settings.get("telegram_chat_id"))
        or DEFAULTS["TELEGRAM_ENABLED"],
    )
    return settings


def shared_panel_name() -> str:
    with Session(engine) as db:
        setting = db.get(AppSetting, PANEL_NAME_KEY)
        return (setting.value if setting else "") or SETTINGS.app_name


def migrate_panel_name(db, legacy_settings):
    if db.get(AppSetting, PANEL_NAME_KEY) is None:
        previous_name = (legacy_settings.get("app_name") or "").strip()
        if previous_name and previous_name != SETTINGS.app_name:
            db.add(AppSetting(key=PANEL_NAME_KEY, value=previous_name))
            db.commit()


def save_integration_settings(values, *, panel_name: str | None = None):
    account = current_account.get()
    if not account:
        raise RuntimeError("Hesap oturumu gerekli.")
    encrypted = (
        account_cipher(account.id).encrypt(json.dumps(values, ensure_ascii=False).encode()).decode()
    )
    with Session(engine) as db:
        record = db.get(AccountIntegration, account.id)
        if record:
            record.encrypted_settings = encrypted
        else:
            db.add(AccountIntegration(user_id=account.id, encrypted_settings=encrypted))
        if panel_name is not None:
            setting = db.get(AppSetting, PANEL_NAME_KEY)
            if setting:
                setting.value = panel_name
            else:
                db.add(AppSetting(key=PANEL_NAME_KEY, value=panel_name))
        db.commit()


def account_clock(key: str):
    return time.fromisoformat(integration_settings()[key.lower()])


def gemini_service_key():
    account = current_account.get()
    if account is None or account.legacy:
        return integration_settings()["gemini_api_key"].strip()
    if account.role == "admin":
        own_key = integration_settings()["gemini_api_key"].strip()
        if own_key:
            return own_key
    with Session(engine) as db:
        administrator = db.exec(select(AppUser).where(AppUser.username == APP_USER)).first()
    if administrator is None:
        return ""
    with account_scope(administrator):
        return integration_settings()["gemini_api_key"].strip()
