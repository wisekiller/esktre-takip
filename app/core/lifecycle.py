import asyncio
import json
import logging
import threading
import time
from contextlib import asynccontextmanager, suppress
from datetime import datetime
from pathlib import Path

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI
from sqlmodel import select

from app.core.account_scope import (
    AccountUnavailable,
    account_scope,
    account_uploads_dir,
    feature_allowed,
)
from app.core.account_settings import (
    account_clock,
    gemini_service_key,
    integration_settings,
    mail_ready,
    migrate_panel_name,
    save_integration_settings,
)
from app.core.auth import ensure_app_user as ensure_configured_user
from app.core.config import (
    APP_PASS,
    APP_USER,
    MIN_PASSWORD_LENGTH,
    PROJECT_ROOT,
    SETTINGS,
    TURKEY_TIMEZONE,
)
from app.core.locking import file_lock, release_file_lock, try_file_lock
from app.core.permissions import Feature
from app.core.system_log import event, logging_session
from app.integrations.gemini import GeminiPermanentError
from app.integrations.telegram import ensure_telegram_webhook, telegram_is_configured
from app.jobs.queue import (
    FeatureDeniedError,
    QueueFullError,
    RetryableJobError,
    create_job,
    start_worker,
    wake_workers,
)
from app.jobs.status import ACTIVE
from app.mail.scanner import recover_interrupted_mail_scans, run_mail_check_job
from app.notifications.delayed import query_delayed_mail_warnings
from app.notifications.outbox import flush_outbox
from app.notifications.reminders import (
    notify_mail_scan_error,
    run_delayed_mail_notifications,
    run_due_date_notifications,
)
from app.persistence.account_deletion import resume_deletions
from app.persistence.database import GlobalSession, account_session, engine, init_db
from app.persistence.log_maintenance import scheduled_cleanup
from app.persistence.models import (
    AccountIntegration,
    AppUser,
    BackgroundJob,
    ScheduledRun,
    Statement,
)
from app.persistence.statement_files import (
    prepare_archives,
    process_statement_file_operations,
    queue_statement_file_deletion,
    relative_source,
)
from app.statements.management import process_single_pdf_file
from app.statements.validation import card_label, safe_json_dict

WORKER_STOP = threading.Event()
WORKER_THREADS = []
scheduler = BackgroundScheduler(timezone=TURKEY_TIMEZONE)


@asynccontextmanager
async def lifespan(app: FastAPI):
    with logging_session():
        async with _running(app):
            yield


@asynccontextmanager
async def _running(app: FastAPI):
    marker = PROJECT_ROOT / ".ekstre-maintenance" / "validating"
    app.state.validating = marker.exists()
    app.state.scheduler_lock = None
    on_startup()
    task = None

    async def resume():
        while marker.exists():  # noqa: ASYNC110 - İşareti ayrı bir bakım süreci kaldırır.
            await asyncio.sleep(0.25)
        start_background(app)
        app.state.validating = False

    try:
        if app.state.validating:
            task = asyncio.create_task(resume())
        else:
            start_background(app)
        yield
    finally:
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        on_shutdown(app)


def ensure_app_user():
    created = ensure_configured_user(
        engine,
        APP_USER,
        APP_PASS,
        bootstrap=SETTINGS.app_bootstrap,
        min_password_length=MIN_PASSWORD_LENGTH,
    )
    if created:
        from app.core.config import clear_bootstrap_parameters

        clear_bootstrap_parameters()
    with file_lock("auth-users"), GlobalSession(engine) as db:
        legacy = db.exec(select(AppUser).where(AppUser.username == APP_USER)).one()
        with account_scope(legacy):
            settings = integration_settings()
            if db.get(AccountIntegration, legacy.id) is None:
                save_integration_settings(settings)
            migrate_panel_name(db, settings)


def cleanup_job(kind, payload):
    if kind != "upload":
        return  # İptal edilen taramada daha önce kaydedilen ekstreler kalır.
    file_path = payload.get("file_path")
    if not file_path:
        raise ValueError("Temizlenecek yükleme dosyası belirtilmemiş.")
    with account_session() as db:
        directory = account_uploads_dir()
        sources = (file_path, relative_source(directory, file_path))
        for statement in db.exec(select(Statement).where(Statement.source.in_(sources))).all():
            db.delete(statement)
        queue_statement_file_deletion(db, directory, file_path)
        db.commit()


def _process_upload(payload, token):
    def save_upload_result(session, statement, needs_review):
        job = session.get(BackgroundJob, token.job_id)
        if job:
            job.payload = json.dumps(
                {
                    **safe_json_dict(job.payload),
                    "saved_result": {
                        "status": "added",
                        "statement_id": statement.id,
                        "bank_name": card_label(statement.bank_name, statement.card_last_4),
                        "statement_date": statement.statement_date,
                        "total_debt": float(statement.total_debt)
                        if statement.total_debt is not None
                        else None,
                        "needs_review": needs_review,
                    },
                },
                ensure_ascii=False,
            )

    result = process_single_pdf_file(
        payload["file_path"], cancel_event=token, on_statement_saved=save_upload_result
    )
    if result and result.get("retryable"):
        raise RetryableJobError(result.get("message") or "Gemini geçici olarak kullanılamıyor.")
    return {"result_items": [result] if result else []}


def execute_job(kind, payload, token):
    if kind == "upload" and payload.get("saved_result"):
        return {"result_items": [payload["saved_result"]]}
    if kind in ("upload", "mail-scan") and not gemini_service_key():
        raise GeminiPermanentError(
            "Gemini API anahtarı kayıtlı değil. Yönetici ayarlarını kontrol edin."
        )
    if kind == "upload":
        return _process_upload(payload, token)
    if kind == "mail-scan":
        result = run_mail_check_job(
            payload.get("scan_type", "Manuel"),
            cancel_event=token,
            scan_id=payload.get("scan_id"),
        )
        if result.get("busy"):
            raise RuntimeError(result["message"])
        if result.get("retryable"):
            raise RetryableJobError("Geçici mail/ek hataları daha sonra yeniden denenecek.")
        if payload.get("schedule_key") and not token.is_set():
            with account_session() as db:
                if not db.get(ScheduledRun, payload["schedule_key"]):
                    db.add(ScheduledRun(key=payload["schedule_key"]))
                    db.commit()
        return result
    raise ValueError("Bilinmeyen iş türü.")


def _notify_terminal_automatic_scan_failure(payload, detail):
    scan_type = payload.get("scan_type", "Otomatik")
    notify_mail_scan_error(scan_type, detail)
    schedule_key = payload.get("schedule_key")
    if schedule_key:
        with account_session() as session:
            if not session.get(ScheduledRun, schedule_key):
                session.add(ScheduledRun(key=schedule_key))
                session.commit()


def _automatic_mail_schedule_key(now, configured_scan_time):
    if (now.hour, now.minute) < (configured_scan_time.hour, configured_scan_time.minute):
        return None
    return f"mail:{now.date().isoformat()}:{configured_scan_time.strftime('%H%M')}"


def maintenance_tick(app: FastAPI):
    with file_lock("maintenance", blocking=False) as acquired:
        if not acquired:
            return
        now = datetime.now(TURKEY_TIMEZONE)
        try:
            recover_interrupted_mail_scans()
        except Exception:
            logging.getLogger(__name__).exception("Kesilen mail taraması kurtarılamadı.")
        try:
            run_due_date_notifications()
        except Exception:
            logging.getLogger(__name__).exception("Ödeme bildirimi bakımı başarısız oldu.")
        try:
            with account_session() as db:
                delayed_warnings = query_delayed_mail_warnings(db)
            run_delayed_mail_notifications(delayed_warnings)
        except Exception:
            logging.getLogger(__name__).exception("Geciken ekstre bildirimi bakımı başarısız oldu.")
        configured_scan_time = account_clock("MAIL_SCAN_TIME")
        key = _automatic_mail_schedule_key(now, configured_scan_time)
        try:
            with account_session() as db:
                completed = db.get(ScheduledRun, key) if key else True
                recent_jobs = db.exec(
                    select(BackgroundJob)
                    .where(BackgroundJob.kind == "mail-scan")
                    .order_by(BackgroundJob.created.desc())
                    .limit(20)
                ).all()
                waiting = any(job.status in ACTIVE for job in recent_jobs)
                scheduled_recent = next(
                    (
                        job
                        for job in recent_jobs
                        if key and safe_json_dict(job.payload).get("schedule_key") == key
                    ),
                    None,
                )
                backoff = (
                    scheduled_recent
                    and scheduled_recent.finished
                    and time.time() - scheduled_recent.finished < 3600
                    and scheduled_recent.status in ("error", "cancelled")
                )
            mail_settings = integration_settings()
            if (
                feature_allowed(Feature.MAIL_PDF)
                and key
                and not completed
                and not waiting
                and not backoff
                and mail_ready(mail_settings)
                and gemini_service_key()
            ):
                create_job("mail-scan", {"scan_type": "Otomatik", "schedule_key": key})
                event("schedule")
        except (FeatureDeniedError, QueueFullError):
            pass
        except Exception:
            logging.getLogger(__name__).exception("Planlı mail taraması kontrolü başarısız oldu.")
        if app.state.scheduler_lock is not None and telegram_is_configured():
            try:
                ensure_telegram_webhook()
            except Exception:
                logging.getLogger(__name__).exception("Telegram webhook bakımı başarısız oldu.")


def run_for_accounts(operation, *, include_inactive=False):
    query = select(AppUser).where(AppUser.deletion_pending.is_(False)).order_by(AppUser.id)
    if not include_inactive:
        query = query.where(AppUser.active.is_(True))
    with GlobalSession(engine) as db:
        users = db.exec(query).all()
    worked = False
    for user in users:
        try:
            with account_scope(user):
                worked = bool(operation()) or worked
        except AccountUnavailable:
            continue
        except Exception:
            logging.getLogger(__name__).exception("Hesap işi başarısız: %s", user.id)
    return worked


def on_startup():
    init_db()
    event("database")
    ensure_app_user()
    Path(account_uploads_dir()).mkdir(parents=True, exist_ok=True)


def start_background(app: FastAPI):
    resume_deletions()
    prepare_archives(engine, strict=False)
    WORKER_STOP.clear()
    WORKER_THREADS[:] = [
        start_worker(
            execute_job,
            cleanup_job,
            WORKER_STOP,
            on_terminal_error=_notify_terminal_automatic_scan_failure,
            kind=kind,
            run_in_accounts=run_for_accounts,
        )
        for kind in ("upload", "mail-scan")
    ]
    scheduler.add_job(
        run_for_accounts,
        "interval",
        seconds=60,
        id="maintenance",
        args=(lambda: maintenance_tick(app),),
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        next_run_time=datetime.now(TURKEY_TIMEZONE),
    )
    scheduler.add_job(
        run_for_accounts,
        "interval",
        seconds=15,
        id="telegram-outbox",
        args=(flush_outbox,),
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        run_for_accounts,
        "interval",
        seconds=10,
        id="statement-files",
        args=(lambda: process_statement_file_operations(engine, account_uploads_dir()),),
        kwargs={"include_inactive": True},
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        scheduled_cleanup,
        "cron",
        minute="*/15",
        second=0,
        id="log-cleanup",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
        next_run_time=datetime.now(TURKEY_TIMEZONE),
    )
    scheduler.start()
    event("ready")
    # Aynı anda yalnızca bir işçi webhook kurulumunu üstlenir.
    app.state.scheduler_lock = try_file_lock("scheduler")
    if app.state.scheduler_lock is not None:
        threading.Thread(
            target=run_for_accounts,
            args=(lambda: ensure_telegram_webhook(True),),
            daemon=True,
            name="telegram-webhook-setup",
        ).start()


def on_shutdown(app: FastAPI):
    try:
        WORKER_STOP.set()
        wake_workers()
        if scheduler.running:
            scheduler.shutdown(wait=False)
        for worker in WORKER_THREADS:
            worker.join(timeout=1)
    finally:
        release_file_lock(app.state.scheduler_lock)
        app.state.scheduler_lock = None
