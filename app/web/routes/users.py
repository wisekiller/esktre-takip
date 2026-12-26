import json
import re
from datetime import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, func
from sqlmodel import Session, select

from app.core.account_scope import account_scope, current_account, feature_allowed
from app.core.account_settings import (
    SECRET_FIELDS,
    integration_settings,
    mail_ready,
    save_integration_settings,
    shared_panel_name,
)
from app.core.auth import USERNAME_PATTERN, hash_password, validate_new_password
from app.core.config import APP_USER, MIN_PASSWORD_LENGTH, SETTINGS
from app.core.locking import file_lock
from app.core.permissions import FEATURE_DESCRIPTIONS, FEATURE_LABELS, Feature, disabled_features
from app.integrations.telegram import ensure_telegram_webhook
from app.persistence.account_deletion import LAST_DELETED_ID, delete_account
from app.persistence.activity import log_application_activity
from app.persistence.activity_events import setting_detail, summary
from app.persistence.database import Session as AccountSession
from app.persistence.database import engine
from app.persistence.models import AppSetting, AppUser, AuthSession
from app.persistence.models.account import DeletedAccount
from app.web.dependencies import feature_state, require_admin, require_api_login, require_csrf

router = APIRouter(prefix="/settings", tags=["settings"])
ADMIN_INTEGRATION_FIELDS = {"app_name", "gemini_api_key"}


def _hidden_integration_fields():
    hidden = ADMIN_INTEGRATION_FIELDS.copy() if current_account.get().role != "admin" else set()
    if not feature_allowed(Feature.MAIL_PDF):
        hidden.update(
            {"mail_enabled", "email_user", "email_password", "mail_folder", "mail_scan_time"}
        )
    return hidden


class UserChange(BaseModel):
    active: bool
    role: Literal["admin", "user"] | None = None


class UserCreate(BaseModel):
    username: str = Field(pattern=USERNAME_PATTERN)
    password: str = Field(max_length=1024)


class UserPermissions(BaseModel):
    disabled_features: set[Feature] | None = None
    role: Literal["admin", "user"] | None = None


def _invalidate_sessions(db, user):
    user.session_version += 1
    db.exec(delete(AuthSession).where(AuthSession.user_id == user.id))


def _role(role):
    return "Yönetici" if role == "admin" else "Standart kullanıcı"


def _log_user(code, before, after):
    details = []
    if before["active"] != after["active"]:
        details.append("Pasif → Aktif" if after["active"] else "Aktif → Pasif")
    if before["role"] != after["role"]:
        details.append(f"{_role(before['role'])} → {_role(after['role'])}")
    for feature, label in FEATURE_LABELS.items():
        disabled = feature.value in after["disabled_features"]
        if disabled != (feature.value in before["disabled_features"]):
            details.append(f"{label} {'kapatıldı' if disabled else 'açıldı'}")
    if details:
        log_application_activity(code, summary(after["username"], *details))


def _summary(user):
    return {
        "id": user.id,
        "username": user.username,
        "role": user.role,
        "active": user.active,
        "deletion_pending": user.deletion_pending,
        "protected": user.username == APP_USER or user.id == current_account.get().id,
        "disabled_features": sorted(disabled_features(user.disabled_features)),
    }


@router.get("/users", dependencies=[Depends(require_admin)])
def list_users():
    with Session(engine) as db:
        return {
            "items": [
                _summary(user) for user in db.exec(select(AppUser).order_by(AppUser.id)).all()
            ],
            "features": [
                {"key": feature.value, "label": label, "description": FEATURE_DESCRIPTIONS[feature]}
                for feature, label in FEATURE_LABELS.items()
            ],
        }


@router.post(
    "/users", dependencies=[Depends(require_admin), Depends(require_csrf)], status_code=201
)
def create_user(body: UserCreate):
    try:
        validate_new_password(body.password, MIN_PASSWORD_LENGTH)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    with file_lock("auth-users"), Session(engine) as db:
        if db.exec(
            select(AppUser.id).where(func.lower(AppUser.username) == body.username.lower())
        ).first():
            raise HTTPException(409, "Bu kullanıcı adı zaten kayıtlı.")
        if (
            db.exec(
                select(DeletedAccount.id).where(DeletedAccount.username == body.username.lower())
            ).first()
            is not None
        ):
            raise HTTPException(409, "Silinen bir hesabın kullanıcı adı tekrar kullanılamaz.")
        deleted = db.get(AppSetting, LAST_DELETED_ID)
        last_id = max(
            int(deleted.value) if deleted else 0,
            db.exec(select(func.max(AppUser.id))).one() or 0,
            db.exec(select(func.max(DeletedAccount.id))).one() or 0,
        )
        user = AppUser(
            id=last_id + 1,
            username=body.username,
            password_hash=hash_password(body.password),
            role="user",
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        result = _summary(user)
    log_application_activity("user.created", summary(result["username"], _role(result["role"])))
    return result


@router.delete("/users/{user_id}", dependencies=[Depends(require_admin), Depends(require_csrf)])
def delete_user(user_id: int):
    with file_lock("auth-users"), Session(engine) as db:
        user = db.get(AppUser, user_id)
        if not user:
            raise HTTPException(404, "Kullanıcı bulunamadı.")
        if _summary(user)["protected"]:
            raise HTTPException(409, "Bu yönetici hesabı silinemez.")
        username = user.username
        try:
            delete_account(db, user)
        except BlockingIOError as exc:
            raise HTTPException(409, "Hesap kullanımda. İşlem bitince tekrar deneyin.") from exc
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(
                409, "Hesap yolları doğrulanamadığı için silme durduruldu."
            ) from exc
        except OSError as exc:
            raise HTTPException(
                409, "Silme tamamlanamadı. Dosya erişimini kontrol edip tekrar deneyin."
            ) from exc
    log_application_activity("user.deleted", summary(username))
    return {"message": "Kullanıcı silindi."}


@router.post(
    "/users/{user_id}/status", dependencies=[Depends(require_admin), Depends(require_csrf)]
)
def change_user_status(user_id: int, change: UserChange):
    with file_lock("auth-users"), Session(engine) as db:
        user = db.get(AppUser, user_id)
        if not user:
            raise HTTPException(404, "Kullanıcı bulunamadı.")
        if user.deletion_pending:
            raise HTTPException(409, "Silinmekte olan hesap değiştirilemez.")
        before = _summary(user)
        role = change.role or user.role
        if (not change.active or role != "admin") and (
            user.id == current_account.get().id or user.username == APP_USER
        ):
            raise HTTPException(409, "Bu yönetici hesabının rolü veya erişimi değiştirilemez.")
        if user.active != change.active or user.role != role:
            user.active = change.active
            user.role = role
            _invalidate_sessions(db, user)
            db.commit()
            db.refresh(user)
        result = _summary(user)
    _log_user("user.status", before, result)
    return result


@router.post(
    "/users/{user_id}/permissions", dependencies=[Depends(require_admin), Depends(require_csrf)]
)
def change_user_permissions(user_id: int, change: UserPermissions):
    if change.role is None and change.disabled_features is None:
        raise HTTPException(422, "Rol veya izin seçimi gerekli.")
    with file_lock("auth-users"), Session(engine) as db:
        user = db.get(AppUser, user_id)
        if not user:
            raise HTTPException(404, "Kullanıcı bulunamadı.")
        if user.deletion_pending:
            raise HTTPException(409, "Silinmekte olan hesap değiştirilemez.")
        before = _summary(user)
        if before["protected"]:
            raise HTTPException(409, "Bu yönetici hesabının izinleri değiştirilemez.")
        if change.role is not None and change.role != user.role:
            user.role = change.role
            _invalidate_sessions(db, user)
        if change.disabled_features is not None:
            user.disabled_features = json.dumps(
                sorted(feature.value for feature in change.disabled_features)
            )
        db.commit()
        db.refresh(user)
        result = _summary(user)
    _log_user("user.permissions", before, result)
    return result


@router.get("/integrations", dependencies=[Depends(require_api_login)])
def get_integrations():
    values = integration_settings()
    with AccountSession(engine) as db:
        features = feature_state(db, values)
    hidden = _hidden_integration_fields() | {"card_owners", "card_owners_enabled"}
    if "app_name" not in hidden:
        values["app_name"] = shared_panel_name()
    return {
        "values": {
            key: value for key, value in values.items() if key not in SECRET_FIELDS | hidden
        },
        "configured": {key: bool(values[key]) for key in SECRET_FIELDS - hidden},
        "gemini_model": SETTINGS.gemini_model,
        "gemini_ready": "gemini_api_key" not in hidden and features["gemini_ready"],
        "telegram_configured": features["telegram_ready"],
        "features": features,
    }


@router.post(
    "/integrations/secret/{field}", dependencies=[Depends(require_api_login), Depends(require_csrf)]
)
def reveal_integration_secret(field: str):
    if field not in SECRET_FIELDS or field in _hidden_integration_fields():
        raise HTTPException(404, "Bu alan bulunamadı.")
    return JSONResponse(
        {"value": integration_settings()[field]}, headers={"Cache-Control": "no-store"}
    )


def _gmail_address(value):
    value = value.strip()
    if value:
        if "@" not in value:
            value += "@gmail.com"
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]*@gmail\.com", value, re.IGNORECASE):
            raise HTTPException(
                400, "Mail taraması şu an yalnızca @gmail.com adreslerini destekler."
            )
    return value


def _integration_value(key, value):
    if key in {"mail_enabled", "telegram_enabled"}:
        if type(value) is not bool:
            raise HTTPException(400, "Bu ayar açık veya kapalı olmalı.")
    elif not isinstance(value, str) or len(value) > 2048 or any(c in value for c in "\r\n"):
        raise HTTPException(400, "Geçersiz entegrasyon değeri.")
    elif key in {"mail_folder", "gemini_api_key", "telegram_bot_token", "telegram_chat_id"}:
        value = value.strip()
        if key == "mail_folder" and not value:
            raise HTTPException(400, "Mail klasörünü boş bırakmayın.")
    elif key == "email_user":
        return _gmail_address(value)
    elif key.endswith("_time"):
        try:
            value = time.fromisoformat(value).strftime("%H:%M")
        except ValueError as exc:
            raise HTTPException(400, "Saat SS:DD biçiminde olmalı.") from exc
    return value


def _check_bot_owner(bot_id):
    if bot_id:
        actor_id = current_account.get().id
        with Session(engine) as db:
            for user in db.exec(
                select(AppUser).where(AppUser.id != actor_id, AppUser.deletion_pending.is_(False))
            ).all():
                with account_scope(user):
                    if integration_settings()["telegram_bot_token"].partition(":")[0] == bot_id:
                        raise HTTPException(409, "Bu Telegram botu başka bir hesaba bağlı.")


@router.post("/integrations", dependencies=[Depends(require_api_login), Depends(require_csrf)])
def update_integrations(changes: dict):
    with file_lock("auth-users"):
        values = integration_settings()
        if changes.keys() & _hidden_integration_fields():
            raise HTTPException(403, "Bu ayarı değiştirme yetkiniz yok.")
        if {"card_owners", "card_owners_enabled"} & changes.keys() or set(changes) - (
            values.keys() | {"app_name"}
        ):
            raise HTTPException(400, "Bilinmeyen entegrasyon ayarı.")
        before = values.copy()
        if "app_name" in changes:
            before["app_name"] = shared_panel_name()
        for key, value in changes.items():
            values[key] = _integration_value(key, value)
        if (
            {"mail_enabled", "email_user", "email_password", "mail_folder"} & changes.keys()
            and values["mail_enabled"]
            and not mail_ready(values)
        ):
            raise HTTPException(400, "Gmail adresini ve uygulama parolasını girin.")
        telegram_changed = bool(
            {"telegram_enabled", "telegram_bot_token", "telegram_chat_id"} & changes.keys()
        )
        if (
            telegram_changed
            and values["telegram_enabled"]
            and not (values["telegram_bot_token"].strip() and values["telegram_chat_id"].strip())
        ):
            raise HTTPException(400, "Telegram sohbet kimliğini ve bot anahtarını girin.")
        bot_id = values["telegram_bot_token"].partition(":")[0]
        _check_bot_owner(bot_id)
        panel_name = values.pop("app_name").strip() if "app_name" in changes else None
        detail = setting_detail(
            before, {key: panel_name if key == "app_name" else values[key] for key in changes}
        )
        save_integration_settings(values, panel_name=panel_name)
    if telegram_changed and values["telegram_enabled"]:
        ensure_telegram_webhook(force=True)
    if detail:
        log_application_activity("settings.integrations", detail)
    return get_integrations()
