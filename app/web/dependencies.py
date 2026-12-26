import logging
import secrets
from typing import Annotated

from fastapi import Depends, HTTPException, Request

from app.core.account_scope import current_account, feature_allowed
from app.core.account_settings import gemini_service_key, integration_settings, mail_ready
from app.core.config import DEFAULTS
from app.core.permissions import Feature
from app.core.system_log import event
from app.integrations.telegram import (
    telegram_chat_enabled,
    telegram_is_configured,
    telegram_notifications_enabled,
)
from app.notifications.admin import count_dead_notifications
from app.notifications.messages import reminder_days
from app.persistence.database import Session, engine, get_session
from app.web.security import active_session


def feature_state(session, values=None):
    """Yapılandırmayı değerlendirir. Harici servislere istek göndermez."""
    if values is None:
        values = integration_settings()
    gemini = bool(gemini_service_key())
    mail = feature_allowed(Feature.MAIL_PDF) and mail_ready(values)
    telegram = telegram_is_configured(values)
    send = telegram and telegram_notifications_enabled(session)
    clocks = []
    if mail and gemini:
        clocks.append("MAIL_SCAN_TIME")
    if send:
        if reminder_days(session):
            clocks.append("DUE_REMINDER_TIME")
        clocks.append("DELAYED_MAIL_NOTIFICATION_TIME")
    return {
        "default_tab": DEFAULTS["DEFAULT_SETTINGS_TAB"],
        "gemini_ready": gemini,
        "mail_ready": mail,
        "can_scan": mail and gemini,
        "can_upload": feature_allowed(Feature.MANUAL_PDF) and gemini,
        "telegram_ready": telegram,
        "chat_visible": telegram and telegram_chat_enabled(session),
        "can_send": send,
        "show_failed": telegram or count_dead_notifications(engine) > 0,
        "clocks": clocks,
    }


def require_gemini():
    if not gemini_service_key():
        admin = current_account.get().role == "admin"
        detail = (
            "Ayarlar → Entegrasyonlar bölümüne Gemini API anahtarınızı girin."
            if admin
            else "Gemini yapılandırması eksik. Yöneticinizle iletişime geçin."
        )
        raise HTTPException(409, detail)


class AuthenticationRequired(Exception):
    pass


def require_page_login(request: Request):
    if current_account.get() is None or not active_session(request.session):
        request.session.clear()
        raise AuthenticationRequired()


def require_api_login(request: Request):
    if current_account.get() is None or not active_session(request.session):
        request.session.clear()
        event(
            "session_failed",
            logging.WARNING,
            operation="session",
            reason="session",
            http_status=401,
        )
        raise HTTPException(status_code=401, detail="Oturum sona erdi. Yeniden giriş yapın.")


def require_admin(request: Request):
    require_api_login(request)
    actor = current_account.get()
    if not actor or actor.role != "admin":
        event("access_denied", logging.WARNING, operation="admin", reason="access", http_status=403)
        raise HTTPException(status_code=403, detail="Bu işlem yönetici yetkisi gerektirir.")


async def require_csrf(request: Request):
    expected = request.session.get("notification_csrf_token", "")
    supplied = request.headers.get("X-CSRF-Token", "")
    content_type = request.headers.get("content-type", "").lower()
    if not supplied and (
        content_type.startswith("application/x-www-form-urlencoded")
        or "multipart/form-data" in content_type
    ):
        supplied = str((await request.form()).get("csrf_token", ""))
    if not expected or not secrets.compare_digest(supplied.encode(), expected.encode()):
        event("access_denied", logging.WARNING, operation="csrf", reason="csrf", http_status=400)
        raise HTTPException(status_code=400, detail="Geçersiz istek.")


PageLogin = Annotated[None, Depends(require_page_login)]
ApiLogin = Annotated[None, Depends(require_api_login)]
CsrfCheck = Annotated[None, Depends(require_csrf)]
DbSession = Annotated[Session, Depends(get_session)]
