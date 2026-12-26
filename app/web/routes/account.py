import heapq
import logging
import secrets
import time
from contextlib import ExitStack, suppress
from datetime import UTC, datetime
from itertools import islice
from typing import Annotated, Literal

from fastapi import APIRouter, Form, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import delete, or_
from sqlmodel import func, select

from app.core.account_scope import AccountUnavailable, account_scope, current_account
from app.core.auth import account_by_username, authenticate_user, update_password
from app.core.config import MIN_PASSWORD_LENGTH
from app.core.locking import file_lock
from app.core.system_log import event
from app.persistence.activity import device_label, get_client_ip
from app.persistence.activity import log_application_activity as write_activity_log
from app.persistence.database import GlobalSession, account_session, engine
from app.persistence.models import ActivityLog, AppUser, AuthSession
from app.statements.validation import format_datetime_display
from app.web.dependencies import ApiLogin, CsrfCheck, PageLogin
from app.web.security import (
    IDLE_SECONDS,
    active_session,
    clear_login_attempts,
    close_session,
    open_session,
    reserve_login,
    session_hash,
    touch_session,
)
from app.web.templates import templates

router = APIRouter()


@router.post("/session/activity")
def session_activity(request: Request, _: PageLogin, csrf: CsrfCheck):
    touch_session(request.session)
    return {"ok": True}


@router.get("/login")
def login_page(request: Request):
    if active_session(request.session):
        return RedirectResponse(url="/", status_code=303)
    csrf_token = request.session.get("login_csrf_token")
    if not csrf_token:
        csrf_token = secrets.token_urlsafe(32)
        request.session["login_csrf_token"] = csrf_token
    return templates.TemplateResponse(
        request,
        "login.html",
        {
            "error": (
                "Giriş sayfasının güvenlik süresi doldu. Lütfen bilgilerinizi yeniden girin."
                if request.query_params.get("expired") == "1"
                else None
            ),
            "success": request.query_params.get("password_changed") == "1",
            "csrf_token": csrf_token,
        },
    )


@router.post("/login")
def login_submit(
    request: Request,
    username: Annotated[str, Form()],
    password: Annotated[str, Form()],
    csrf_token: Annotated[str, Form()],
    remember: Annotated[bool, Form()] = False,
):
    expected_csrf_token = request.session.get("login_csrf_token")
    if not expected_csrf_token or not secrets.compare_digest(
        csrf_token.encode(), expected_csrf_token.encode()
    ):
        request.session.pop("login_csrf_token", None)
        return RedirectResponse(url="/login?expired=1", status_code=303)

    ip = get_client_ip(request)
    if len(username) > 100 or len(password) > 1024:
        raise HTTPException(400, "Giriş bilgileri çok uzun.")
    form_context = {
        "csrf_token": expected_csrf_token,
        "submitted_username": username,
        "remember_selected": remember,
    }
    if not reserve_login(ip, username):
        event(
            "login_failed",
            logging.WARNING,
            operation="login",
            reason="login_limit",
            http_status=429,
        )
        return templates.TemplateResponse(
            request,
            "login.html",
            {
                **form_context,
                "error": "Çok fazla giriş denemesi yapıldı. Lütfen 15 dakika sonra tekrar deneyin.",
            },
            status_code=429,
        )

    user = authenticate_user(engine, username, password)
    if user:
        with file_lock("auth-users"):
            if not open_session(
                request.session, user, remember, client_ip=ip, device=device_label(request)
            ):
                raise HTTPException(409, "Şifre değişti. Yeniden giriş yapın.")
            with account_scope(user):
                write_activity_log("login.ok", "", request)
        clear_login_attempts(ip, user.username)
        request.session["login_arrival"] = True
        return RedirectResponse(url="/", status_code=303)

    if account := account_by_username(engine, username):
        with suppress(AccountUnavailable), account_scope(account):
            write_activity_log("login.failed", "", request)
    event("login_failed", logging.WARNING, operation="login", reason="auth", http_status=401)
    return templates.TemplateResponse(
        request,
        "login.html",
        {**form_context, "error": "Hatalı kullanıcı adı veya şifre."},
        status_code=401,
    )


@router.post("/logout")
def logout(request: Request, _: PageLogin, csrf: CsrfCheck):
    write_activity_log("login.logout", "", request)
    close_session(request.session)
    return RedirectResponse(url="/login", status_code=303)


@router.post("/change-password")
def change_password(
    request: Request,
    current_password: Annotated[str, Form()],
    new_password: Annotated[str, Form()],
    confirm_password: Annotated[str, Form()],
    csrf_token: Annotated[str, Form()],
    _: PageLogin,
):
    wants_json = request.headers.get("x-requested-with") == "XMLHttpRequest"
    expected_token = request.session.get("password_csrf_token")
    if not expected_token or not secrets.compare_digest(
        csrf_token.encode(), expected_token.encode()
    ):
        raise HTTPException(status_code=400, detail="Geçersiz istek.")
    if (
        not MIN_PASSWORD_LENGTH <= len(new_password) <= 1024
        or len(current_password) > 1024
        or new_password != confirm_password
    ):
        write_activity_log("password.rejected", "Yeni şifre doğrulaması başarısız.", request)
        if wants_json:
            return JSONResponse(
                {
                    "ok": False,
                    "detail": f"Yeni şifreler aynı olmalı ve en az {MIN_PASSWORD_LENGTH} karakter içermeli.",
                },
                status_code=400,
            )
        return RedirectResponse(url="/?password_error=1", status_code=303)

    user = update_password(engine, current_account.get().username, current_password, new_password)
    if not user:
        write_activity_log("password.rejected", "Mevcut şifre hatalı.", request)
        if wants_json:
            return JSONResponse({"ok": False, "detail": "Mevcut şifre hatalı."}, status_code=400)
        return RedirectResponse(url="/?password_error=2", status_code=303)

    write_activity_log("password.saved", "", request)
    request.session.clear()
    if wants_json:
        return {
            "ok": True,
            "message": "Şifreniz güncellendi. Tüm oturumlarınız kapatıldı. Yeni şifrenizle giriş yapın.",
            "redirect": "/login",
        }
    return RedirectResponse(url="/login?password_changed=1", status_code=303)


def _valid_sessions(actor, now):
    return (
        AuthSession.user_id == actor.id,
        AuthSession.session_version
        == select(AppUser.session_version).where(AppUser.id == actor.id).scalar_subquery(),
        AuthSession.expires_at > now,
        or_(AuthSession.remember, AuthSession.last_activity >= now - IDLE_SECONDS),
    )


def _devices(request):
    actor = current_account.get()
    now = time.time()
    own = session_hash(request.session["session_id"])
    with GlobalSession(engine) as db:
        sessions = db.exec(
            select(AuthSession)
            .where(*_valid_sessions(actor, now))
            .order_by(AuthSession.last_activity.desc())
        ).all()
    return sorted(
        [
            {
                "id": s.public_id,
                "current": s.token_hash == own,
                "device": s.device or "Bilinmiyor",
                "ip": s.client_ip or "—",
                "age": max(0, int(now - s.last_activity)),
                "last": format_datetime_display(datetime.fromtimestamp(s.last_activity, UTC)),
            }
            for s in sessions
        ],
        key=lambda row: not row["current"],
    )


def _login_rows(status, offset, limit, username):
    actor = current_account.get()
    root = actor.legacy and actor.role == "admin"
    if username and not root:
        raise HTTPException(403, "Kullanıcı filtresi yalnızca ana yöneticiye açıktır.")
    with GlobalSession(engine) as db:
        users = (
            db.exec(
                select(AppUser).where(AppUser.deletion_pending.is_(False)).order_by(AppUser.id)
            ).all()
            if actor.role == "admin"
            else [db.get(AppUser, actor.id)]
        )
    kinds = {"ok": "Giriş yapıldı", "failed": "Başarısız giriş"}
    if status != "all":
        kinds = {status: kinds[status]}
    query = (
        select(ActivityLog)
        .where(
            or_(
                ActivityLog.event_code.in_(["login." + kind for kind in kinds]),
                ActivityLog.event_code.is_(None) & ActivityLog.action.in_(list(kinds.values())),
            )
        )
        .order_by(ActivityLog.created_at.desc(), ActivityLog.id.desc())
    )
    registered = {user.username for user in users}
    names = sorted(registered, key=str.casefold) if root else []
    query = query.where(ActivityLog.username.in_(registered))
    if username:
        query = query.where(ActivityLog.username == username)
    total = 0
    with ExitStack() as stack:
        streams = []
        for user in users:
            try:
                stack.enter_context(account_scope(user))
            except AccountUnavailable:
                continue
            db = stack.enter_context(account_session())
            total += db.exec(
                select(func.count()).select_from(query.order_by(None).subquery())
            ).one()
            if len(users) == 1:
                rows = db.exec(query.offset(offset).limit(limit)).all()
                return rows, total, names
            streams.append(db.exec(query.execution_options(yield_per=limit)))
        rows = heapq.merge(*streams, key=lambda row: row.created_at, reverse=True)
        return list(islice(rows, offset, offset + limit)), total, names


@router.get("/settings/security")
def security_overview(
    request: Request,
    _: ApiLogin,
    status: Literal["all", "ok", "failed"] = "all",
    username: Annotated[str, Query(max_length=100)] = "",
    offset: Annotated[int, Query(ge=0, le=2_147_483_647)] = 0,
    limit: Annotated[int, Query(ge=1, le=25)] = 4,
):
    rows, total, users = _login_rows(status, offset, limit, username)
    events = [
        {
            "success": row.event_code == "login.ok"
            or (row.event_code is None and row.action == "Giriş yapıldı"),
            "username": row.username or "—",
            "device": row.device or "Bilinmiyor",
            "ip": row.client_ip or "—",
            "date": format_datetime_display(row.created_at),
        }
        for row in rows
    ]
    return JSONResponse(
        {
            "sessions": _devices(request),
            "events": events,
            "more": offset + limit < total,
            "total": total,
            "users": users,
        },
        headers={"Cache-Control": "no-store"},
    )


@router.post("/settings/security/revoke")
def revoke_sessions(request: Request, body: dict, _: ApiLogin, csrf: CsrfCheck):
    target = body.get("id")
    if not isinstance(target, str) or not target:
        raise HTTPException(400, "Oturum seçin.")
    actor = current_account.get()
    with file_lock("auth-users"), GlobalSession(engine) as db:
        if not active_session(request.session):
            raise HTTPException(401, "Oturum sona erdi.")
        query = delete(AuthSession).where(
            *_valid_sessions(actor, time.time()),
            AuthSession.token_hash != session_hash(request.session["session_id"]),
        )
        if target != "others":
            query = query.where(AuthSession.public_id == target)
        count = db.exec(query).rowcount
        if not count:
            raise HTTPException(404, "Kapatılabilecek oturum bulunamadı.")
        db.commit()
    write_activity_log("login.revoked", f"Kapatılan oturum sayısı · {count}", request)
    return {"count": count}
