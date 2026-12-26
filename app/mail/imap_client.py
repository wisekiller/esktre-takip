import email
import hashlib
import imaplib
import json
import logging
import os
import re
import subprocess
import sys
import time
import uuid
from email.header import decode_header
from pathlib import Path

from sqlmodel import select

from app.core.account_scope import account_uploads_dir
from app.core.account_settings import integration_settings, mail_ready
from app.core.config import SETTINGS
from app.core.system_log import event
from app.integrations.pdf import _terminate, is_pdf_content
from app.jobs.queue import JobCancelledError
from app.persistence.database import Session, engine
from app.persistence.disk_usage import clear_archive_summary
from app.persistence.models import AppSetting, ProcessedMail, Statement
from app.persistence.statement_files import (
    delete_uploaded_file,
    missing_sources,
    relative_source,
    staging_path,
)
from app.statements.validation import safe_json_list

IMAP_SERVER = SETTINGS.imap_server
IMAP_PORT = SETTINGS.imap_port


def decode_mime_words(header_val):
    if not header_val:
        return ""

    decoded = decode_header(header_val)
    header_text = ""

    for content, encoding in decoded:
        if isinstance(content, bytes):
            header_text += content.decode(encoding or "utf-8", errors="ignore")
        else:
            header_text += content

    return header_text


def html_to_pdf(html_content, output_path, cancel_event=None, *, plain_text=False):
    if cancel_event and cancel_event.is_set():
        raise JobCancelledError()
    args = [sys.executable, "-I", "-B", str(Path(__file__).with_name("render.py"))]
    if plain_text:
        args.append("--plain")
    payload = html_content[:2_000_000].encode("utf-8")
    with Path(output_path).open("xb") as output:
        process = subprocess.Popen(
            args,
            stdin=subprocess.PIPE,
            stdout=output,
            stderr=subprocess.DEVNULL,
            start_new_session=os.name != "nt",
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    deadline = time.monotonic() + 60
    first = True
    try:
        while True:
            if cancel_event and cancel_event.is_set():
                raise JobCancelledError()
            if time.monotonic() > deadline:
                raise RuntimeError("HTML dönüştürme 60 saniye sınırını aştı.")
            try:
                process.communicate(input=payload if first else None, timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                first = False
        if process.returncode == 2:
            raise MailScanError("WeasyPrint başlatılamadı. Kurulum denetimini çalıştırın.")
        if process.returncode:
            raise MailScanError("E-posta içeriği PDF’ye dönüştürülemedi.")
    finally:
        _terminate(process)


def reopen_deleted_sources(session, sources):
    identities = {uid for uid, _ in sources if uid}
    hashes = {digest for _, digest in sources if digest}
    manual = any(not uid and digest for uid, digest in sources)
    reopened = 0
    for completed_mail in session.exec(select(ProcessedMail)).all():
        recorded_hashes = set(safe_json_list(completed_mail.file_hashes))
        legacy_manual_match = manual and completed_mail.file_hashes is None
        if (
            completed_mail.mail_identity in identities
            or hashes.intersection(recorded_hashes)
            or legacy_manual_match
        ):
            session.delete(completed_mail)
            reopened += 1
    return reopened


def mark_mail_completed(mail_identity, file_hashes=None):
    encoded_hashes = json.dumps(sorted(set(file_hashes or ())))
    with Session(engine) as session:
        record = session.get(ProcessedMail, mail_identity)
        if record is None:
            record = ProcessedMail(mail_identity=mail_identity, file_hashes=encoded_hashes)
        else:
            try:
                previous = set(json.loads(record.file_hashes or "[]"))
            except (json.JSONDecodeError, TypeError):
                previous = set()
            record.file_hashes = json.dumps(sorted(previous.union(file_hashes or ())))
        session.add(record)
        session.commit()


def get_payload_hash(payload):
    return hashlib.md5(payload).hexdigest()


def _scan_index(directory, automatic):
    with Session(engine) as db:
        rows = db.exec(
            select(Statement.mail_uid, Statement.file_hash, Statement.source, Statement.bank_name)
        ).all()
        completed = db.exec(select(ProcessedMail.mail_identity, ProcessedMail.file_hashes)).all()
        failed = dict(
            db.exec(
                select(AppSetting.key, AppSetting.value).where(
                    AppSetting.key.startswith("mail-failure:")
                )
            ).all()
        )
    missing = missing_sources(directory, (row.source for row in rows))
    hashes = {
        row.file_hash
        for row in rows
        if row.file_hash
        and row.source not in missing
        and (automatic or not row.bank_name.startswith("HATA -"))
    }
    absent = {
        row.mail_uid
        for row in rows
        if row.source in missing or (not automatic and row.bank_name.startswith("HATA -"))
    }
    done = {
        uid
        for uid, digests in completed
        if uid not in absent and set(safe_json_list(digests)) <= hashes
    }
    return hashes, done, failed


def _record_failure(key, fingerprint):
    with Session(engine) as db:
        if fingerprint:
            db.merge(AppSetting(key=key, value=fingerprint))
        elif record := db.get(AppSetting, key):
            db.delete(record)
        db.commit()


MAX_MAIL_SIZE = SETTINGS.max_mail_bytes
MAX_ATTACHMENT_SIZE = SETTINGS.max_attachment_bytes


class MailScanError(RuntimeError):
    pass


class PermanentMailError(MailScanError):
    retryable = False


class MailItemError(str):
    def __new__(cls, message, retryable=False):
        value = super().__new__(cls, message)
        value.retryable = retryable
        return value


def _list_messages(mail, email_user, email_pass, folder_name, report):
    report("authenticating", "Mail hesabında oturum açılıyor...")
    try:
        mail.login(email_user, email_pass)
        event("connected")
    except imaplib.IMAP4.error as exc:
        if "AUTHENTICATIONFAILED" in str(exc).upper():
            raise PermanentMailError("Mail giriş bilgileri doğrulanamadı.") from exc
        raise
    report("listing", "Ekstre klasörü ve e-posta listesi hazırlanıyor...")
    status, _ = mail.select(f'"{folder_name}"', readonly=True)
    if status != "OK":
        raise PermanentMailError("Mail klasörü açılamadı.")
    _, validity_values = mail.response("UIDVALIDITY")
    validity = validity_values[0] if validity_values else None
    if not validity or not validity.isdigit():
        raise MailScanError("Mail sunucusu geçerli UIDVALIDITY bilgisi döndürmedi.")
    uid_validity = validity.decode("ascii")
    status, messages = mail.uid("search", None, "ALL")
    if status != "OK":
        raise MailScanError("Mail listesi alınamadı.")
    return uid_validity, messages


def _fetch_message(mail, mail_id, check_cancel):
    status, metadata = mail.uid("fetch", mail_id, "(RFC822.SIZE)")
    size_data = b" ".join(part for part in (metadata or []) if isinstance(part, bytes))
    size = re.search(rb"RFC822.SIZE\s+(\d+)", size_data, re.IGNORECASE)
    if status != "OK" or not size:
        raise MailScanError("Mail boyutu doğrulanamadı.")
    if int(size.group(1)) > MAX_MAIL_SIZE:
        raise PermanentMailError(f"Mail {SETTINGS.max_mail_mb} MB sınırını aşıyor; indirilmedi.")
    check_cancel()
    status, data = mail.uid("fetch", mail_id, "(BODY.PEEK[])")
    if status != "OK":
        raise MailScanError("Mail içeriği alınamadı.")
    bodies = [part[1] for part in data if isinstance(part, tuple)]
    if not bodies or sum(len(body) for body in bodies) > MAX_MAIL_SIZE:
        raise PermanentMailError("Mail boyutu/içeriği geçersiz.")
    return email.message_from_bytes(bodies[0])


def _message_parts(msg, check_cancel):
    attachments, html_body, plain_body = [], None, None
    for part in msg.walk():
        check_cancel()
        name = decode_mime_words(part.get_filename()) if part.get_filename() else ""
        if name.lower().endswith(".pdf"):
            attachments.append((part, Path(name).name))
        elif not name and part.get_content_type() == "text/html":
            body = part.get_payload(decode=True) or b""
            html_body = body.decode(part.get_content_charset() or "utf-8", errors="replace")
        elif not name and part.get_content_type() == "text/plain":
            body = part.get_payload(decode=True) or b""
            plain_body = body.decode(part.get_content_charset() or "utf-8", errors="replace")
    return attachments, html_body, plain_body


class _MailScan:
    """Tek taramanın dosya, ilerleme ve mükerrer kayıt durumunu tutar."""

    def __init__(
        self, process_pdf_callback, uploads_dir, cancel_event, progress_callback, automatic
    ):
        self.process_pdf_callback = process_pdf_callback
        self.uploads_dir = uploads_dir
        self.cancel_event = cancel_event
        self.progress_callback = progress_callback
        self.automatic = automatic
        self.staging_dir = account_uploads_dir()
        Path(self.staging_dir).mkdir(parents=True, exist_ok=True)
        self.errors = []

    def check_cancel(self):
        if self.cancel_event and self.cancel_event.is_set():
            raise JobCancelledError()

    def report(self, stage, message, current=None, total=None):
        if self.progress_callback:
            try:
                self.progress_callback(stage, message, current=current, total=total)
            except Exception:
                logging.getLogger(__name__).exception("Mail tarama ilerlemesi kaydedilemedi.")

    def remove_staging_file(self, path):
        if not Path(path).is_file():
            return
        with Session(engine) as db:
            referenced = db.exec(
                select(Statement.id).where(
                    Statement.source.in_((path, relative_source(self.staging_dir, path)))
                )
            ).first()
        if referenced is None:
            delete_uploaded_file(self.uploads_dir, path)

    def record_result(self, uid, digest, result, fallback):
        if result and result.get("status") in ("added", "duplicate"):
            self.hashes.add(digest)
            return True
        self.errors.append(
            MailItemError(
                f"UID {uid}: {(result or {}).get('message') or fallback}",
                retryable=bool(result and result.get("retryable")),
            )
        )
        return False

    def process_file(self, path, identity, digest):
        try:
            self.check_cancel()
            return self.process_pdf_callback(path, identity, digest)
        finally:
            self.remove_staging_file(path)

    def process_attachments(self, attachments, identity, uid, mail_index):
        complete = True
        mail_hashes = set()
        for part, name in attachments:
            self.check_cancel()
            payload = part.get_payload(decode=True) or b""
            if not payload or len(payload) > MAX_ATTACHMENT_SIZE or not is_pdf_content(payload):
                self.errors.append(
                    MailItemError(
                        f"UID {uid}: PDF eki boş, geçersiz veya {SETTINGS.max_attachment_mb} MB sınırını aşıyor."
                    )
                )
                complete = False
                continue
            digest = get_payload_hash(payload)
            mail_hashes.add(digest)
            if digest in self.hashes:
                continue
            path = staging_path(self.staging_dir, name)
            try:
                with Path(path).open("xb") as output:
                    output.write(payload)
                clear_archive_summary()
            except OSError:
                self.remove_staging_file(path)
                raise
            self.report(
                "processing",
                f"PDF ekstresi işleniyor ({mail_index}/{self.total_mails})...",
                current=mail_index,
                total=self.total_mails,
            )
            result = self.process_file(path, identity, digest)
            success = self.record_result(uid, digest, result, "PDF işlenemedi.")
            complete = complete and success
        return mail_hashes if complete else None

    def process_body(self, mail_body, plain_text, identity, uid, mail_index):
        digest = get_payload_hash(mail_body.encode("utf-8"))
        if digest in self.hashes:
            return {digest}
        path = str(Path(self.staging_dir) / f"html_uid_{uid}_{uuid.uuid4().hex}.pdf")
        try:
            self.report(
                "converting",
                f"E-posta içeriği PDF’e dönüştürülüyor ({mail_index}/{self.total_mails})...",
                current=mail_index,
                total=self.total_mails,
            )
            html_to_pdf(mail_body, path, self.cancel_event, plain_text=plain_text)
            clear_archive_summary()
            if Path(path).stat().st_size > MAX_ATTACHMENT_SIZE:
                raise PermanentMailError(
                    f"Üretilen PDF {SETTINGS.max_attachment_mb} MB sınırını aşıyor."
                )
            self.report(
                "processing",
                f"Dönüştürülen ekstre işleniyor ({mail_index}/{self.total_mails})...",
                current=mail_index,
                total=self.total_mails,
            )
            self.check_cancel()
            result = self.process_pdf_callback(path, identity, digest, source_type="mail_body")
            return (
                {digest}
                if self.record_result(uid, digest, result, "HTML ekstresi işlenemedi.")
                else None
            )
        finally:
            self.remove_staging_file(path)

    def process_message(self, mail, mail_id, identity, uid, mail_index):
        msg = _fetch_message(mail, mail_id, self.check_cancel)
        attachments, html_body, plain_body = _message_parts(msg, self.check_cancel)
        if attachments:
            return self.process_attachments(attachments, identity, uid, mail_index)
        if html_body or plain_body:
            return self.process_body(
                html_body or plain_body, not html_body, identity, uid, mail_index
            )
        raise PermanentMailError("İşlenebilir mail içeriği bulunamadı.")

    def scan(self, mail, mail_ids, prefix):
        self.total_mails = len(mail_ids)
        self.report(
            "scanning",
            f"{self.total_mails} e-posta kontrol edilecek.",
            current=0,
            total=self.total_mails,
        )
        self.hashes, completed, failed = _scan_index(self.uploads_dir, self.automatic)
        fingerprint = hashlib.sha256(
            str(
                (
                    MAX_MAIL_SIZE,
                    MAX_ATTACHMENT_SIZE,
                    SETTINGS.pdf_max_pages,
                    SETTINGS.gemini_model,
                    SETTINGS.ocr_language,
                    "weasyprint",
                )
            ).encode()
        ).hexdigest()
        for mail_index, mail_id in enumerate(mail_ids, start=1):
            self.check_cancel()
            uid = mail_id.decode("ascii")
            identity = f"{prefix}|{uid}"
            self.report(
                "scanning",
                f"E-postalar kontrol ediliyor ({mail_index}/{self.total_mails})...",
                current=mail_index,
                total=self.total_mails,
            )
            if identity in completed:
                continue
            key = "mail-failure:" + hashlib.sha256(identity.encode()).hexdigest()
            if self.automatic and failed.get(key) == fingerprint:
                continue
            start = len(self.errors)
            try:
                mail_hashes = self.process_message(mail, mail_id, identity, uid, mail_index)
                if mail_hashes:
                    mark_mail_completed(identity, mail_hashes)
                    completed.add(identity)
            except JobCancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - Tek bozuk ileti sonraki UID’leri engellememeli.
                event("mail_item", logging.WARNING, operation="IMAP", exc=exc)
                message = str(exc) if isinstance(exc, MailScanError) else "Mail işlenemedi."
                self.errors.append(
                    MailItemError(
                        f"UID {uid}: {message[:200]}", retryable=getattr(exc, "retryable", True)
                    )
                )
            if len(self.errors) > start and not any(e.retryable for e in self.errors[start:]):
                _record_failure(key, fingerprint)
            elif key in failed:
                _record_failure(key, None)
        self.report(
            "complete",
            "Mail taraması tamamlanıyor...",
            current=self.total_mails,
            total=self.total_mails,
        )
        return self.errors


def fetch_and_process_emails(
    process_pdf_callback, uploads_dir, cancel_event=None, progress_callback=None, *, automatic=False
):
    settings = integration_settings()
    if not mail_ready(settings):
        raise PermanentMailError("Gmail entegrasyonu kapalı veya eksik.")
    email_user, email_pass = (
        settings["email_user"].strip(),
        settings["email_password"].replace(" ", "").strip(),
    )
    folder_name = settings["mail_folder"]
    scan = _MailScan(process_pdf_callback, uploads_dir, cancel_event, progress_callback, automatic)
    mail = None
    try:
        scan.report("connecting", "Mail sunucusuna bağlanılıyor...")
        mail = imaplib.IMAP4_SSL(IMAP_SERVER, IMAP_PORT, timeout=30)
        uid_validity, messages = _list_messages(
            mail, email_user, email_pass, folder_name, scan.report
        )
        if not messages or not messages[0]:
            scan.report("complete", "Taranacak e-posta bulunamadı.", current=0, total=0)
            return []
        return scan.scan(mail, messages[0].split(), f"{email_user}|{folder_name}|{uid_validity}")
    except (JobCancelledError, MailScanError):
        raise
    except Exception as exc:
        raise MailScanError(f"Mail bağlantısı/taraması başarısız: {type(exc).__name__}") from exc
    finally:
        if mail:
            try:
                mail.logout()
            except (OSError, imaplib.IMAP4.error):
                logging.getLogger(__name__).debug("IMAP oturumu zaten kapalı.")
