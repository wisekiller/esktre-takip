import secrets
from datetime import datetime
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlmodel import select
from starlette.concurrency import run_in_threadpool

from app.core.account_scope import AccountUnavailable, async_account_scope
from app.core.config import SETTINGS, TURKEY_TIMEZONE
from app.integrations.telegram import (
    NOTIFICATIONS_DISABLED,
    _telegram_credentials,
    delete_telegram_message,
    get_telegram_webhook_secret,
    send_telegram_file,
    send_telegram_message_detailed,
)
from app.notifications.admin import (
    confirm_uncertain_notifications,
    count_dead_notifications,
    delete_dead_notifications,
    list_dead_notifications,
    retry_dead_notifications,
)
from app.notifications.history import store_outgoing_message, telegram_result_datetime
from app.persistence.activity import log_application_activity
from app.persistence.activity_events import file_detail
from app.persistence.database import GlobalSession, Session, engine
from app.persistence.models import AppUser, TelegramMessage
from app.statements.validation import format_datetime_display
from app.web.dependencies import ApiLogin, CsrfCheck
from app.web.schemas import OutboxKeysRequest

router = APIRouter(prefix="/telegram", tags=["telegram"])


settings_router = APIRouter(prefix="/settings", tags=["settings"])


MAX_TELEGRAM_FILE_SIZE = SETTINGS.max_telegram_file_bytes


def _write_activity_log(action: str, details: str, request: Request | None = None):
    log_application_activity(action, details, request, username=None if request else "Telegram")


@settings_router.get("/telegram/failed-notifications")
def failed_notifications(page: int = 1, *, _: ApiLogin):
    if page < 1:
        raise HTTPException(status_code=400, detail="Geçersiz sayfa numarası.")
    page_size = 20
    total = count_dead_notifications(engine)
    pages = max(1, (total + page_size - 1) // page_size)
    page = min(page, pages)
    items = list_dead_notifications(engine, limit=page_size, offset=(page - 1) * page_size)
    for item in items:
        item["intended_at_display"] = (
            datetime.fromtimestamp(item["intended_at"], TURKEY_TIMEZONE).strftime("%d/%m/%Y %H:%M")
            if item["intended_at"]
            else "-"
        )
        item["failed_at_display"] = (
            datetime.fromtimestamp(item["failed_at"], TURKEY_TIMEZONE).strftime("%d/%m/%Y %H:%M")
            if item["failed_at"]
            else "Eski kayıtta yok"
        )
    return {"items": items, "page": page, "pages": pages, "total": total}


async def _validated_outbox_keys(request: Request) -> list[str]:
    try:
        return OutboxKeysRequest.model_validate(await request.json()).keys
    except (ValueError, ValidationError):
        raise HTTPException(status_code=400, detail="Geçersiz bildirim listesi.") from None


@settings_router.post("/telegram/failed-notifications/retry")
async def retry_failed_notifications(
    request: Request,
    _: ApiLogin,
    csrf: CsrfCheck,
):
    keys = await _validated_outbox_keys(request)
    try:
        count = await run_in_threadpool(retry_dead_notifications, engine, keys)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if count:
        _write_activity_log(
            "tg.retry",
            f"{count} bildirim",
            request,
        )
    return {"ok": True, "count": count, "message": f"{count} bildirim yeniden kuyruğa alındı."}


@settings_router.post("/telegram/failed-notifications/confirm")
async def confirm_failed_notifications(
    request: Request,
    _: ApiLogin,
    csrf: CsrfCheck,
):
    keys = await _validated_outbox_keys(request)
    count = await run_in_threadpool(confirm_uncertain_notifications, engine, keys)
    if count:
        _write_activity_log("tg.confirm", f"{count} bildirim · Elle doğrulandı", request)
    return {
        "ok": True,
        "count": count,
        "message": f"{count} bildirim teslim edildi olarak işaretlendi.",
    }


@settings_router.post("/telegram/failed-notifications/delete")
async def delete_failed_notifications(
    request: Request,
    _: ApiLogin,
    csrf: CsrfCheck,
):
    keys = await _validated_outbox_keys(request)
    count = await run_in_threadpool(delete_dead_notifications, engine, keys)
    if count:
        _write_activity_log("tg.cleared", f"{count} bildirim", request)
    return {"ok": True, "count": count, "message": f"{count} başarısız bildirim silindi."}


@router.get("/messages")
def telegram_messages(_: ApiLogin):
    with Session(engine) as session:
        messages = session.exec(
            select(TelegramMessage).order_by(TelegramMessage.sent_at.desc()).limit(50)
        ).all()
    return {
        "items": [
            {
                "id": message.id,
                "direction": message.direction,
                "text": message.text,
                "sent_at": format_datetime_display(message.sent_at),
                "deletable": message.direction == "outgoing"
                and message.telegram_message_id is not None,
            }
            for message in reversed(messages)
        ]
    }


async def _delete_remote_messages(remote_items):
    deleted_ids, failures = [], []
    for local_id, telegram_message_id in remote_items:
        if telegram_message_id is None:
            failures.append({"id": local_id, "reason": "Telegram mesaj kimliği bulunmuyor."})
            continue
        success, error = await run_in_threadpool(delete_telegram_message, telegram_message_id)
        if success:
            deleted_ids.append(local_id)
        else:
            failures.append(
                {"id": local_id, "reason": error or "Telegram mesajı silmeyi reddetti."}
            )
    return deleted_ids, failures


@router.post("/messages/delete")
async def telegram_messages_delete(
    request: Request,
    _: ApiLogin,
    csrf: CsrfCheck,
):
    try:
        payload = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Geçersiz mesaj listesi.") from None
    ids = payload.get("ids") if isinstance(payload, dict) else None
    if (
        not isinstance(ids, list)
        or not ids
        or len(ids) > 50
        or any(not isinstance(item, int) for item in ids)
    ):
        raise HTTPException(status_code=400, detail="Silinecek mesajları seçin.")
    unique_ids = list(dict.fromkeys(ids))
    with Session(engine) as session:
        messages = session.exec(
            select(TelegramMessage).where(TelegramMessage.id.in_(unique_ids))
        ).all()
        if len(messages) != len(unique_ids):
            raise HTTPException(status_code=404, detail="Seçilen mesajlardan biri bulunamadı.")
        if any(message.direction != "outgoing" for message in messages):
            raise HTTPException(
                status_code=400, detail="Yalnızca botun gönderdiği mesajlar silinebilir."
            )
        remote_items = [(message.id, message.telegram_message_id) for message in messages]
    deleted_ids, failures = await _delete_remote_messages(remote_items)
    with Session(engine) as session:
        for message in (
            session.exec(select(TelegramMessage).where(TelegramMessage.id.in_(deleted_ids))).all()
            if deleted_ids
            else []
        ):
            session.delete(message)
        session.commit()
    if deleted_ids:
        _write_activity_log(
            "tg.deleted",
            f"{len(deleted_ids)} mesaj · Telegram ve panel",
            request,
        )
    if failures:
        _write_activity_log(
            "tg.delete_failed",
            f"{len(failures)} mesaj · Telegram silme işlemini doğrulamadı",
            request,
        )
        return JSONResponse(
            {"ok": False, "deleted_ids": deleted_ids, "failures": failures}, status_code=409
        )
    return {"ok": True, "deleted_ids": deleted_ids, "failures": []}


@router.post("/send")
async def telegram_send(
    request: Request,
    _: ApiLogin,
    csrf: CsrfCheck,
):
    try:
        payload = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Geçersiz mesaj.") from None
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Mesaj gövdesi bir JSON nesnesi olmalı.")
    if not isinstance(payload.get("message"), str):
        raise HTTPException(status_code=400, detail="Mesaj metin olmalı.")
    message_text = payload["message"].strip()
    if not message_text:
        raise HTTPException(status_code=400, detail="Mesaj boş olamaz.")
    if len(message_text) > 4000:
        raise HTTPException(status_code=400, detail="Mesaj en fazla 4000 karakter olabilir.")
    success, error, telegram_result = await run_in_threadpool(
        send_telegram_message_detailed, message_text
    )
    if not success:
        raise HTTPException(
            status_code=409 if error == NOTIFICATIONS_DISABLED else 502,
            detail=error or "Telegram mesajı gönderilemedi.",
        )
    store_outgoing_message(telegram_result, message_text)
    _write_activity_log("tg.message", "Panel üzerinden", request)
    return {"ok": True}


@router.post("/send-file")
async def telegram_send_file_endpoint(
    request: Request,
    file: Annotated[UploadFile, File()],
    caption: Annotated[str, Form()] = "",
    *,
    _: ApiLogin,
    csrf: CsrfCheck,
):
    filename = Path(file.filename or "dosya").name
    content = await file.read(MAX_TELEGRAM_FILE_SIZE + 1)
    if len(content) > MAX_TELEGRAM_FILE_SIZE:
        raise HTTPException(
            status_code=413, detail=f"Dosya en fazla {SETTINGS.max_telegram_file_mb} MB olabilir."
        )
    if not content:
        raise HTTPException(status_code=400, detail="Dosya boş.")
    content_type = file.content_type or "application/octet-stream"
    success, error, telegram_result = await run_in_threadpool(
        send_telegram_file, filename, content, content_type, caption.strip()
    )
    if not success:
        raise HTTPException(
            status_code=409 if error == NOTIFICATIONS_DISABLED else 502,
            detail=error or "Dosya gönderilemedi.",
        )
    history_text = f"📎 {filename}" + (f"\n{caption.strip()[:1024]}" if caption.strip() else "")
    store_outgoing_message(telegram_result, history_text)
    _write_activity_log(
        "tg.file",
        file_detail(
            "PDF"
            if content_type == "application/pdf"
            else "Görsel"
            if content_type.startswith("image/")
            else "Dosya",
            len(content),
        ),
        request,
    )
    return {"ok": True}


@router.post("/webhook")
@router.post("/webhook/{account_id}")
async def telegram_webhook(request: Request, account_id: int | None = None):
    def lookup():
        with GlobalSession(engine) as db:
            if account_id is not None:
                return db.get(AppUser, account_id)
            return db.exec(select(AppUser).where(AppUser.username == SETTINGS.app_user)).first()

    user = await run_in_threadpool(lookup)
    if not user or not user.active:
        raise HTTPException(status_code=403, detail="Geçersiz webhook isteği.")
    try:
        async with async_account_scope(user):
            return await _receive_webhook(request)
    except AccountUnavailable as exc:
        raise HTTPException(403, "Geçersiz webhook isteği.") from exc


def _message_text(message):
    text = message.get("text")
    if not isinstance(text, str):
        caption = message.get("caption") if isinstance(message.get("caption"), str) else ""
        document = message.get("document") if isinstance(message.get("document"), dict) else {}
        photos = message.get("photo") if isinstance(message.get("photo"), list) else []
        if document:
            text = f"📎 {document.get('file_name') or 'Dosya'}"
        elif photos:
            text = "🖼 Fotoğraf"
        if isinstance(text, str) and caption:
            text += f"\n{caption}"
    return text


async def _receive_webhook(request: Request):
    expected_secret = get_telegram_webhook_secret()
    supplied_secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not expected_secret or not secrets.compare_digest(supplied_secret, expected_secret):
        raise HTTPException(status_code=403, detail="Geçersiz webhook isteği.")
    try:
        update = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Geçersiz webhook verisi.") from None
    if not isinstance(update, dict):
        raise HTTPException(status_code=400, detail="Webhook gövdesi bir JSON nesnesi olmalı.")
    message = update.get("message") or {}
    if not isinstance(message, dict):
        return {"ok": True}
    chat = message.get("chat") or {}
    if not isinstance(chat, dict):
        return {"ok": True}
    text = _message_text(message)
    message_id = message.get("message_id")
    bot_token, configured_chat_id = _telegram_credentials()
    if not bot_token or not configured_chat_id:
        return {"ok": True}
    if (
        not isinstance(message_id, int)
        or not isinstance(chat.get("id"), int)
        or str(chat.get("id")) != configured_chat_id
        or not isinstance(text, str)
    ):
        return {"ok": True}
    with Session(engine) as session:
        existing = session.exec(
            select(TelegramMessage).where(
                TelegramMessage.telegram_message_id == message_id,
                TelegramMessage.direction == "incoming",
            )
        ).first()
        if not existing:
            telegram_date = message.get("date")
            session.add(
                TelegramMessage(
                    telegram_message_id=message_id,
                    direction="incoming",
                    text=text[:4000],
                    sent_at=telegram_result_datetime(telegram_date),
                )
            )
            session.commit()
            _write_activity_log("tg.received", "Bağlı sohbet")
    return {"ok": True}
