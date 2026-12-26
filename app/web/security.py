import asyncio
import hashlib
import secrets
import tempfile
import time
from datetime import UTC

from sqlalchemy import delete
from sqlmodel import Session, func, select
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

from app.core.account_scope import AccountUnavailable, async_account_scope
from app.core.config import SETTINGS
from app.core.locking import file_lock
from app.persistence.database import engine
from app.persistence.models import AppUser, AuthSession, LoginAttempt

IDLE_SECONDS = SETTINGS.session_idle_minutes * 60
ABSOLUTE_SECONDS = SETTINGS.session_max_days * 24 * 60 * 60


def session_hash(token):
    return hashlib.sha256(str(token).encode()).hexdigest()


def active_session(cookie):
    token = cookie.get("session_id")
    if not token:
        return None
    with Session(engine) as db:
        record = db.get(AuthSession, session_hash(token))
        now = time.time()
        if (
            not record
            or now >= record.expires_at
            or (not record.remember and now - record.last_activity > IDLE_SECONDS)
        ):
            return None
        user = db.get(AppUser, record.user_id)
        if not user or not user.active or user.session_version != record.session_version:
            return None
        return record


def open_session(cookie, user, remember=False, *, client_ip=None, device=None):
    token = secrets.token_urlsafe(32)
    now = time.time()
    with Session(engine) as db:
        current = db.get(AppUser, user.id)
        if not current or not current.active or current.password_hash != user.password_hash:
            return False
        db.exec(delete(AuthSession).where(AuthSession.expires_at < now))
        db.add(
            AuthSession(
                token_hash=session_hash(token),
                user_id=user.id,
                device=device,
                client_ip=client_ip,
                session_version=current.session_version,
                last_activity=now,
                expires_at=now + ABSOLUTE_SECONDS,
                remember=remember,
            )
        )
        db.commit()
    cookie.clear()
    cookie.update(
        session_id=token,
        notification_csrf_token=secrets.token_urlsafe(32),
        password_csrf_token=secrets.token_urlsafe(32),
    )
    return True


class AccountScopeMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        def resolve():
            record = active_session(scope.get("session", {}))
            if record:
                with Session(engine) as db:
                    user = db.get(AppUser, record.user_id)
                    if user and user.active and user.session_version == record.session_version:
                        return user
            return None

        user = (
            await run_in_threadpool(resolve) if scope.get("session", {}).get("session_id") else None
        )
        if user is None:
            return await self.app(scope, receive, send)
        try:
            async with async_account_scope(user):
                return await self.app(scope, receive, send)
        except AccountUnavailable:
            return await JSONResponse({"detail": "Oturum sona erdi."}, 401)(scope, receive, send)


def close_session(cookie):
    with Session(engine) as db:
        record = db.get(AuthSession, session_hash(cookie.get("session_id", "")))
        if record:
            db.delete(record)
            db.commit()
    cookie.clear()


def touch_session(cookie):
    record = active_session(cookie)
    if record:
        with Session(engine) as db:
            current = db.get(AuthSession, record.token_hash)
            if current:
                current.last_activity = time.time()
                db.add(current)
                db.commit()


def _login_account_key(username: str) -> str:
    return "v2:" + hashlib.sha256(username.strip().lower().encode()).hexdigest()


def reserve_login(ip, username):
    from datetime import datetime, timedelta

    account = _login_account_key(username)
    now = datetime.now(UTC)
    cutoff = now - timedelta(minutes=15)
    with file_lock("login-rate"), Session(engine) as db:
        db.exec(delete(LoginAttempt).where(LoginAttempt.attempted_at < cutoff))
        pair_count = db.exec(
            select(func.count())
            .select_from(LoginAttempt)
            .where(
                LoginAttempt.client_ip == ip,
                LoginAttempt.account_key == account,
            )
        ).one()
        ip_total = db.exec(
            select(func.count())
            .select_from(LoginAttempt)
            .where(
                LoginAttempt.client_ip == ip,
                LoginAttempt.account_key.startswith("v2:"),
            )
        ).one()
        account_count = db.exec(
            select(func.count())
            .select_from(LoginAttempt)
            .where(LoginAttempt.account_key == account)
        ).one()
        if pair_count >= 5 or account_count >= 20 or ip_total >= 60:
            db.commit()
            return False
        db.add(LoginAttempt(client_ip=ip, account_key=account))
        db.commit()
        return True


def clear_login_attempts(ip, username):
    with file_lock("login-rate"), Session(engine) as db:
        db.exec(
            delete(LoginAttempt).where(
                LoginAttempt.client_ip == ip,
                LoginAttempt.account_key == _login_account_key(username),
            )
        )
        db.commit()


def _body_limit(path, files):
    if path == "/telegram/send-file":
        limit = SETTINGS.max_telegram_file_bytes + 1024 * 1024
    elif path == "/settings/banks":
        from app.statements.bank_logos import MAX_LOGO_BYTES

        limit = MAX_LOGO_BYTES + 64 * 1024
    elif files:
        limit = SETTINGS.max_upload_bytes + 1024 * 1024
    else:
        limit = 64 * 1024
    return limit


def _body_replay(body, total, receive):
    delivered = False

    async def replay():
        nonlocal delivered
        if delivered:
            return await receive()
        chunk = await run_in_threadpool(body.read, 64 * 1024)
        more = body.tell() < total
        delivered = not more
        return {"type": "http.request", "body": chunk, "more_body": more}

    return replay


class RequestLimitsMiddleware:
    def __init__(self, app):
        self.app = app
        self.body_slots = asyncio.Semaphore(8)
        self.file_slots = asyncio.Semaphore(2)
        self.public_slots = asyncio.Semaphore(2)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in ("POST", "PUT", "PATCH"):
            return await self.app(scope, receive, send)
        path = scope["path"]
        headers = dict(scope.get("headers", []))
        cookie = scope.get("session", {})
        files = path in ("/upload", "/telegram/send-file", "/settings/banks")
        public_paths = (
            ("/login", "/telegram/webhook", path)
            if path.startswith("/telegram/webhook/")
            else ("/login", "/telegram/webhook")
        )
        if (path not in public_paths) and (not await run_in_threadpool(active_session, cookie)):
            return await JSONResponse({"detail": "Oturum sona erdi."}, 401)(scope, receive, send)
        if files:
            expected = cookie.get("notification_csrf_token", "")
            supplied = headers.get(b"x-csrf-token", b"").decode("latin1")
            if not expected or not secrets.compare_digest(expected.encode(), supplied.encode()):
                return await JSONResponse({"detail": "Geçersiz istek."}, 400)(scope, receive, send)
        limit = _body_limit(path, files)
        try:
            length = int(headers.get(b"content-length", b"0"))
            if length < 0:
                raise ValueError()
        except ValueError:
            return await JSONResponse({"detail": "Geçersiz istek boyutu."}, 400)(
                scope, receive, send
            )
        if length > limit:
            return await JSONResponse({"detail": "İstek boyutu sınırı aşıldı."}, 413)(
                scope, receive, send
            )
        try:
            slots = (
                self.file_slots
                if files
                else (self.public_slots if path in public_paths else self.body_slots)
            )
            await asyncio.wait_for(slots.acquire(), timeout=0.1)
        except TimeoutError:
            return await JSONResponse({"detail": "Sunucu meşgul; tekrar deneyin."}, 429)(
                scope, receive, send
            )
        return await self._dispatch_body(scope, receive, send, slots, files, limit)

    async def _dispatch_body(self, scope, receive, send, slots, files, limit):
        try:
            with tempfile.SpooledTemporaryFile(max_size=256 * 1024) as body:
                total = 0
                deadline = time.monotonic() + 60
                try:
                    while True:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError()
                        event = await asyncio.wait_for(receive(), remaining)
                        if event["type"] == "http.disconnect":
                            return None
                        chunk = event.get("body", b"")
                        total += len(chunk)
                        if total > limit:
                            return await JSONResponse(
                                {"detail": "İstek boyutu sınırı aşıldı."}, 413
                            )(scope, receive, send)
                        await run_in_threadpool(body.write, chunk)
                        if not event.get("more_body", False):
                            break
                except TimeoutError:
                    return await JSONResponse({"detail": "Yükleme süresi aşıldı."}, 408)(
                        scope, receive, send
                    )
                body.seek(0)
                if not files:
                    # Küçük form/JSON istekleri gövde okunduktan sonra ortak
                    # kapasiteyi bırakır. Yavaş bir uç diğer POST isteklerini bekletmez.
                    slots.release()
                    slots = None
                await self.app(scope, _body_replay(body, total, receive), send)
        finally:
            if slots is not None:
                slots.release()


def apply_security_headers(request, response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    if response.headers.get("content-type", "").split(";", 1)[0] == "text/html":
        # İlerleme çubukları satır içi stil, Bootstrap simgeleri data: görsel kullanır.
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; style-src-attr 'unsafe-inline'; "
            "img-src 'self' data:; object-src 'none'; base-uri 'none'; "
            "frame-ancestors 'none'; form-action 'self'"
        )
    if SETTINGS.https:
        response.headers["Strict-Transport-Security"] = "max-age=31536000"
    if request.url.path == "/login":
        response.headers["Cache-Control"] = "no-store, max-age=0"
        response.headers["Pragma"] = "no-cache"
    elif request.url.path != "/favicon.ico" and not request.url.path.startswith(
        ("/static/", "/resources/")
    ):
        response.headers["Cache-Control"] = "private, no-store"
    return response
