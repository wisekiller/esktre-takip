from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from app.core.account_settings import integration_settings, mail_ready
from app.jobs.queue import (
    QueueFullError,
    create_job,
    ensure_job_permission,
    read_job,
    request_cancel,
    retry_job,
)
from app.persistence.activity import log_application_activity as write_activity_log
from app.web.dependencies import CsrfCheck, PageLogin, require_gemini

router = APIRouter()


@router.get("/jobs/{job_id}")
def job_status(job_id: str, _: PageLogin):
    return read_job(job_id)


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str, _: PageLogin, csrf: CsrfCheck):
    status = request_cancel(job_id)
    return {"ok": True, "status": status}


@router.post("/jobs/{job_id}/retry")
def retry_failed_job(
    job_id: str,
    request: Request,
    _: PageLogin,
    csrf: CsrfCheck,
):
    require_gemini()
    retry_job(job_id)
    write_activity_log("pdf.retry", "Manuel yükleme", request)
    return {"ok": True, "job_id": job_id}


@router.post("/fetch-mails-now")
def fetch_mails_now(request: Request, _: PageLogin, csrf: CsrfCheck):
    ensure_job_permission("mail-scan")
    if not mail_ready(integration_settings()):
        raise HTTPException(409, "Ayarlar → Entegrasyonlar bölümünden Gmail’i etkinleştirin.")
    require_gemini()
    try:
        job_id = create_job("mail-scan", {"scan_type": "Manuel"}, reuse_existing=False)
    except QueueFullError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    write_activity_log("mail.queued", "Manuel tarama", request)
    return JSONResponse({"ok": True, "job_id": job_id}, status_code=202)
