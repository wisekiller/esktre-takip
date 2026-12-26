import contextlib
import json
import logging
import threading
import time
import uuid
from pathlib import Path

from sqlalchemy import delete
from sqlmodel import func, select

from app.core.account_scope import current_account, feature_allowed
from app.core.account_settings import integration_settings, mail_ready
from app.core.config import SETTINGS
from app.core.locking import file_lock
from app.core.permissions import FEATURE_LABELS, Feature, disabled_features
from app.core.system_log import JOB, event
from app.jobs.status import ACTIVE
from app.persistence.database import GlobalSession, account_session, engine
from app.persistence.models import AppUser, BackgroundJob

log = logging.getLogger(__name__)
MAX_PENDING = SETTINGS.job_max_pending
FAILED_UPLOAD_RETENTION_DAYS = SETTINGS.failed_upload_retention_days
JOB_FEATURES = {"upload": Feature.MANUAL_PDF, "mail-scan": Feature.MAIL_PDF}
MAX_IDLE_SECONDS = 15
_WAKE = {kind: threading.Event() for kind in JOB_FEATURES}


def wake_workers():
    for signal in _WAKE.values():
        signal.set()


class JobCancelledError(Exception):
    pass


class RetryableJobError(Exception):
    pass


class JobQueueError(Exception):
    pass


class FeatureDeniedError(JobQueueError):
    pass


def ensure_job_permission(kind: str) -> None:
    feature = JOB_FEATURES.get(kind)
    if feature is not None and not feature_allowed(feature):
        raise FeatureDeniedError(f"{FEATURE_LABELS[feature]} izniniz kapalı.")


def _worker_can_start(kind: str) -> bool:
    feature = JOB_FEATURES.get(kind)
    account = current_account.get()
    if kind == "mail-scan" and not mail_ready(integration_settings()):
        return False
    if feature is None or account is None:
        return True
    with GlobalSession(engine) as db:
        user = db.get(AppUser, account.id)
        return bool(
            user and user.active and feature.value not in disabled_features(user.disabled_features)
        )


class QueueFullError(JobQueueError):
    pass


class JobNotFoundError(JobQueueError):
    pass


class JobNotRetryableError(JobQueueError):
    pass


class CancelToken:
    def __init__(self, job_id):
        self.job_id = job_id
        self.checked = self.reported = float("-inf")
        self.cancelled = False

    def is_set(self):
        if time.monotonic() - self.checked < 0.15:
            return self.cancelled
        self.checked = time.monotonic()
        with account_session() as db:
            job = db.get(BackgroundJob, self.job_id)
            self.cancelled = job is None or job.cancel_requested
            return self.cancelled

    def wait(self, seconds):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if self.is_set():
                return True
            time.sleep(min(0.2, max(0, deadline - time.monotonic())))
        return self.is_set()

    def report_progress(self, stage, message, current=None, total=None):
        if stage == "scanning" and current != total and time.monotonic() - self.reported < 0.4:
            return
        self.reported = time.monotonic()
        with account_session() as db:
            job = db.get(BackgroundJob, self.job_id)
            if not job or job.status not in ACTIVE:
                return
            previous = {}
            with contextlib.suppress(json.JSONDecodeError, TypeError, AttributeError):
                previous = json.loads(job.result or "{}").get("progress") or {}
            progress = {
                "stage": str(stage),
                "message": str(message),
                "stage_started_at": time.time(),
            }
            if current is None:
                current = previous.get("current")
            if total is None:
                total = previous.get("total")
            if current is not None:
                progress["current"] = max(0, int(current))
            if total is not None:
                progress["total"] = max(0, int(total))
            job.result = json.dumps({"progress": progress}, ensure_ascii=False)
            db.add(job)
            db.commit()


def _require_queue_capacity(db):
    count = db.exec(
        select(func.count()).select_from(BackgroundJob).where(BackgroundJob.status.in_(ACTIVE))
    ).one()
    if count >= MAX_PENDING:
        raise QueueFullError("İş kuyruğu dolu. İşlemlerin tamamlanmasını bekleyin.")


def create_job(kind, payload=None, *, reuse_existing=True):
    ensure_job_permission(kind)
    with file_lock("job-queue"), account_session() as db:
        if kind == "mail-scan":
            existing = db.exec(
                select(BackgroundJob).where(
                    BackgroundJob.kind == kind, BackgroundJob.status.in_(ACTIVE)
                )
            ).first()
            if existing:
                if reuse_existing:
                    return existing.id
                raise QueueFullError("Başka bir mail taraması zaten devam ediyor.")
        _require_queue_capacity(db)
        job = BackgroundJob(
            id=uuid.uuid4().hex,
            kind=kind,
            payload=json.dumps(payload or {}),
            created=time.time(),
            next_attempt=0,
        )
        db.add(job)
        db.commit()
        _WAKE[job.kind].set()
        return job.id


def read_job(job_id):
    with account_session() as db:
        job = db.get(BackgroundJob, job_id)
        if not job:
            raise JobNotFoundError("İş bulunamadı veya süresi doldu.")
        try:
            result = json.loads(job.result) if job.result else None
        except (json.JSONDecodeError, TypeError):
            result = None
        return {
            "kind": job.kind,
            "status": job.status,
            "result": result,
            "error": job.error,
            "attempts": job.attempts,
            "max_attempts": 8,
            "next_attempt": job.next_attempt or None,
            "can_retry": job.kind == "upload" and job.status == "error",
        }


def request_cancel(job_id):
    with file_lock("job-queue"), account_session() as db:
        job = db.get(BackgroundJob, job_id)
        if not job:
            raise JobNotFoundError("İş bulunamadı.")
        if job.status in ACTIVE:
            job.cancel_requested = True
            job.status = "cancelling"
            job.next_attempt = 0
            db.add(job)
            db.commit()
            _WAKE[job.kind].set()
        return job.status


def retry_job(job_id):
    with file_lock("job-queue"), account_session() as db:
        job = db.get(BackgroundJob, job_id)
        if not job:
            raise JobNotFoundError("İş bulunamadı veya süresi doldu.")
        ensure_job_permission(job.kind)
        if job.kind != "upload" or job.status != "error":
            raise JobNotRetryableError("Bu iş yeniden başlatılamaz.")
        try:
            payload = json.loads(job.payload)
        except (json.JSONDecodeError, TypeError) as exc:
            raise JobNotRetryableError("İş verisi bozuk olduğu için yeniden başlatılamaz.") from exc
        file_path = payload.get("file_path") if isinstance(payload, dict) else None
        if not file_path or not Path(file_path).is_file():
            raise JobNotRetryableError("Yeniden denenecek yükleme dosyası bulunamadı.")
        _require_queue_capacity(db)
        job.status = "queued"
        job.error = None
        job.result = None
        job.cancel_requested = False
        job.attempts = 0
        job.next_attempt = 0
        job.finished = None
        db.add(job)
        db.commit()
        _WAKE[job.kind].set()
        return job.id


def _job_payload(raw):
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise TypeError("payload object required")
    return payload


def _cleanup_expired_uploads(db, kind, cleanup, now):
    expired_uploads = db.exec(
        select(BackgroundJob).where(
            BackgroundJob.kind == kind,
            BackgroundJob.kind == "upload",
            BackgroundJob.status == "error",
            BackgroundJob.finished.is_not(None),
            BackgroundJob.finished < now - FAILED_UPLOAD_RETENTION_DAYS * 86400,
        )
    ).all()
    for expired in expired_uploads:
        try:
            expired_payload = _job_payload(expired.payload)
            cleanup(expired.kind, expired_payload)
        except Exception:
            log.exception("Expired failed-upload cleanup failed: %s", expired.id)
            continue
        db.delete(expired)


def _execute_claimed_job(worker, kind, payload, job_id):
    token = CancelToken(job_id)
    result, error, status = None, None, "done"
    failure = None
    try:
        if not payload.get("saved_result") and (token.is_set() or not _worker_can_start(kind)):
            raise JobCancelledError()
        result = worker(kind, payload, token)
    except JobCancelledError:
        status = "cancelled"
    except RetryableJobError as exc:
        failure = exc
        status, error = "deferred", str(exc)
    except Exception as exc:
        log.exception("Background job failed: %s", job_id)
        failure = exc
        error = str(exc)
        if (
            kind == "mail-scan"
            and payload.get("scan_type") == "Otomatik"
            and getattr(exc, "retryable", True)
        ):
            status = "deferred"
        else:
            status = "error"
    return result, error, status, failure


def _schedule_retry(job, kind, error):
    status = "deferred"
    job.attempts += 1
    if job.attempts >= 8:
        status = "error"
        error = (
            f"{error} Mail taraması 8 denemede tamamlanamadı."
            if kind == "mail-scan"
            else f"{error} Manuel dosya 8 denemede işlenemedi; dosya yeniden deneme için korundu."
        )
        job.finished = time.time()
    else:
        job.next_attempt = time.time() + (
            3600 if kind == "mail-scan" else min(3600, 60 * (2 ** min(job.attempts - 1, 6)))
        )
        job.finished = None
    return status, error


def run_one(worker, cleanup, on_terminal_error=None, *, kind):
    with file_lock(f"job-executor-{kind}", blocking=False) as acquired:
        if not acquired:
            return False
        with file_lock("job-queue"), account_session() as db:
            now = time.time()
            _cleanup_expired_uploads(db, kind, cleanup, now)
            job = db.exec(
                select(BackgroundJob)
                .where(
                    BackgroundJob.kind == kind,
                    BackgroundJob.status.in_(ACTIVE),
                    BackgroundJob.next_attempt <= now,
                )
                .order_by(BackgroundJob.created)
            ).first()
            db.exec(
                delete(BackgroundJob).where(
                    BackgroundJob.finished < time.time() - 7 * 86400,
                    BackgroundJob.status.notin_(ACTIVE),
                    ~((BackgroundJob.kind == "upload") & (BackgroundJob.status == "error")),
                )
            )
            if not job:
                db.commit()
                return False
            job.status = "cancelling" if job.cancel_requested else "running"
            try:
                payload = _job_payload(job.payload)
            except (json.JSONDecodeError, TypeError, ValueError):
                job.status = "error"
                job.error = "İş verisi bozuk veya geçersiz JSON içeriyor."
                job.finished = time.time()
                db.add(job)
                db.commit()
                log.error("Invalid background-job payload: %s", job.id)
                return True
            db.add(job)
            db.commit()
            job_id, kind = job.id, job.kind
            attempt = job.attempts + 1
        context = JOB.set(job_id)
        try:
            event("job_start", attempt=attempt, maximum=8, state="running")
            result, error, status, failure = _execute_claimed_job(worker, kind, payload, job_id)
        finally:
            JOB.reset(context)
        with file_lock("job-queue"):
            if status == "cancelled":
                try:
                    cleanup(kind, payload)
                    status, error = "cancelled", None
                except Exception as exc:
                    failure = exc
                    log.exception("Cancelled job cleanup failed: %s", job_id)
                    status, error = (
                        "error",
                        "İptal temizliği tamamlanamadı. Kayıtları kontrol edin.",
                    )
            with account_session() as db:
                job = db.get(BackgroundJob, job_id)
                if status == "deferred":
                    status, error = _schedule_retry(job, kind, error)
                else:
                    job.finished = time.time()
                delay = (
                    max(0, round(job.next_attempt - time.time())) if status == "deferred" else None
                )
                job.status, job.error = status, error
                job.result = json.dumps(result, ensure_ascii=False) if result is not None else None
                db.add(job)
                db.commit()
        level = {"error": logging.ERROR, "deferred": logging.WARNING}.get(status, logging.INFO)
        event(
            status,
            level,
            job=job_id,
            state=status,
            attempt=attempt,
            maximum=8,
            operation=kind,
            exc=failure,
            retry_after_seconds=delay,
        )
        if (
            status == "error"
            and kind == "mail-scan"
            and payload.get("scan_type") == "Otomatik"
            and on_terminal_error
        ):
            try:
                on_terminal_error(payload, error or "Mail taraması başarısız oldu.")
            except Exception:
                log.exception("Terminal mail-scan notification failed: %s", job_id)
        return True


def start_worker(worker, cleanup, stop, on_terminal_error=None, *, kind, run_in_accounts):
    wake = _WAKE[kind]

    def run():
        return run_one(worker, cleanup, on_terminal_error=on_terminal_error, kind=kind)

    def loop():
        delay = 1
        while True:
            wake.clear()
            if stop.is_set():
                break
            try:
                worked = run_in_accounts(run)
            except Exception:
                log.exception("Job dispatcher failed")
                worked = False
            if stop.is_set():
                break
            delay = 1 if worked or wake.wait(delay) else min(delay * 2, MAX_IDLE_SECONDS)

    thread = threading.Thread(target=loop, daemon=True, name=f"durable-job-{kind}")
    thread.start()
    return thread
