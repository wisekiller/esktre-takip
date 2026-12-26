import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from cryptography.fernet import InvalidToken
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import load_only
from sqlmodel import select

from app.core import account_scope as account_scope_module
from app.core.account_scope import (
    AccountUnavailable,
    account_scope,
    account_uploads_dir,
    current_account,
    legacy_account_uploads_dir,
    migrate_account_directory,
)
from app.core.locking import file_lock
from app.jobs.status import ACTIVE, JobStatus
from app.persistence.archive_naming import alternatives, archive_names, name_key, upload_name
from app.persistence.card_owners import active_card_owners
from app.persistence.database import GlobalSession, Session
from app.persistence.disk_usage import clear_archive_summary
from app.persistence.models import AppUser, BackgroundJob, Statement, StatementFileOperation


@dataclass(frozen=True)
class DeleteResult:
    status: str
    path: str = ""
    error: str = ""


def calculate_file_hash(file_path: str) -> str:
    digest = hashlib.md5()
    with Path(file_path).open("rb") as file_handle:
        for chunk in iter(lambda: file_handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def staging_path(directory, original_name):
    # Aynı adlı iki ek birbirini değiştiremez. Kalıcı adı henüz bilinmiyor.
    bucket = Path(directory) / ".incoming" / uuid.uuid4().hex
    if bucket.resolve().parent.parent != Path(directory).resolve():
        raise ValueError("Geçersiz geçici dizin.")
    bucket.mkdir(parents=True)
    return str(bucket / upload_name(original_name))


def persist_uploaded_pdf(uploads_dir: str, content: bytes, original_name: str) -> str:
    path = staging_path(uploads_dir, original_name)
    with Path(path).open("xb") as output:
        output.write(content)
    clear_archive_summary()
    return path


def archive_digest(path):
    with Path(path).open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _legacy_root_file(path):
    # Eski kurulum sahibinin arşivi yalnız kök, tarihsiz ve YYYY/MM dizinleriydi.
    scope = current_account.get()
    if not scope or not scope.legacy:
        return False
    try:
        parent = path.relative_to(Path(account_scope_module.UPLOADS_DIR).resolve()).parent
    except ValueError:
        return False
    return parent.as_posix() in (".", "tarihsiz") or bool(
        re.fullmatch(r"\d{4}/\d{2}", parent.as_posix())
    )


def _statement_path(directory, path):
    root = Path(directory).resolve()
    candidate = root / path
    if ".." in candidate.parts or candidate.suffix.lower() != ".pdf" or candidate.is_symlink():
        raise ValueError("Geçersiz PDF yolu.")
    resolved = candidate.resolve()
    legacy = legacy_account_uploads_dir()
    if resolved != candidate.absolute():
        raise ValueError("Bağlantılı dizin kullanılamaz.")
    if resolved.is_relative_to(root) or _legacy_root_file(resolved):
        return resolved
    if legacy and legacy.resolve() == legacy and resolved.is_relative_to(legacy):
        return resolved
    raise ValueError("Dosya bu hesabın arşivinde değil.")


def _legacy_period_pdfs(directory):
    """Linux'ta glob uzantı harflerini ayırır. Dosya adının geri kalanını koru."""
    for entry in Path(directory).glob("*/*/*"):
        if (
            entry.parent.parent.name.isdigit()
            and entry.suffix.casefold() == ".pdf"
            and not entry.is_symlink()
            and entry.is_file()
        ):
            yield entry


def _absolute_source(path):
    return path.startswith("/") or re.match(r"^[A-Za-z]:[/\\]", path)


def _matching_legacy_pdfs(directory, filename, legacy_index):
    if re.match(r"(?:(?:mail|html)_uid_\d+_|[0-9a-fA-F]{32}_)", filename):
        file = Path(filename)
        if file.suffix.casefold() != ".pdf":
            return
        if legacy_index is not None:
            yield from legacy_index.get(file.stem, ())
            return
        for entry in _legacy_period_pdfs(directory):
            if entry.stem == file.stem:
                yield entry


def _old_candidates(directory, path, legacy_index=None):
    """Yalnız eski mutlak adresleri çöz. Yeni göreli yollarda ad araması yapılmaz."""
    raw = str(path).replace("\\", "/")
    scope = current_account.get()
    if not scope or not _absolute_source(raw):
        return
    if "/uploads/" not in raw:
        return
    tail = raw.rsplit("/uploads/", 1)[1]
    for prefix in (
        f"users/{scope.previous_directory_name}/pdf/",
        f"{scope.directory_name}/pdf/",
        f"accounts/{scope.id}/pdf/",
    ):
        if tail.startswith(prefix):
            if prefix.startswith("accounts/"):
                yield legacy_account_uploads_dir() / tail[len(prefix) :]
            yield Path(directory) / tail[len(prefix) :]
            return
    if scope.legacy and re.fullmatch(r"(?:(?:\d{4}/\d{2}|tarihsiz)/)?[^/]+", tail):
        # Eski arşivdeki benzersiz teknik adlar için tekil eşleşme şart.
        yield Path(account_scope_module.UPLOADS_DIR) / tail
        yield Path(directory) / tail
        filename = tail.split("/")[-1]
        yield from _matching_legacy_pdfs(directory, filename, legacy_index)


def get_valid_file_path(uploads_dir, source_path, legacy_index=None):
    if not source_path:
        return ""
    try:
        exact = _statement_path(uploads_dir, source_path)
        if exact.is_file():
            return str(exact)
    except (OSError, ValueError):
        pass
    matches = set()
    for candidate in _old_candidates(uploads_dir, source_path, legacy_index):
        try:
            resolved = _statement_path(uploads_dir, candidate)
            if resolved.is_file():
                matches.add(resolved)
        except (OSError, ValueError):
            continue
    return str(matches.pop()) if len(matches) == 1 else ""


_YEAR = re.compile(r"[0-9]{4}")
_MONTH = re.compile(r"0[1-9]|1[0-2]")


def _period_directories(directory, pattern):
    with contextlib.suppress(OSError), os.scandir(directory) as entries:
        for entry in entries:
            if not pattern.fullmatch(entry.name):
                continue
            with contextlib.suppress(OSError):
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode) and not (
                    getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                ):
                    yield Path(entry.path)


def _remove_empty_periods(directory):
    # Arşiv kökünde yalnızca YYYY ve YYYY/AA düzeylerini dene.
    for year in _period_directories(directory, _YEAR):
        for month in _period_directories(year, _MONTH):
            with contextlib.suppress(OSError):
                month.rmdir()
        with contextlib.suppress(OSError):
            year.rmdir()


def _remove_path(directory, path):
    parent = path.parent
    year = parent.parent
    is_period = (
        year.parent == Path(directory).resolve()
        and _YEAR.fullmatch(year.name)
        and _MONTH.fullmatch(parent.name)
    )
    path.unlink()
    clear_archive_summary()
    if is_period or year.name == ".incoming":
        # rmdir yalnızca boş dizinleri kaldırır. Arşiv köküne kadar çıkma.
        with contextlib.suppress(OSError):
            parent.rmdir()
            if is_period:
                year.rmdir()


def delete_uploaded_file(uploads_dir: str, source_path: str) -> DeleteResult:
    try:
        path = _statement_path(uploads_dir, source_path)
        _remove_path(uploads_dir, path)
        return DeleteResult("deleted", path=str(path))
    except (FileNotFoundError, ValueError):
        return DeleteResult("not_found")
    except OSError as exc:
        return DeleteResult("failed", path=source_path, error=str(exc))


def relative_source(directory, source):
    path = Path(source).resolve()
    root = Path(directory).resolve()
    return path.relative_to(root).as_posix() if path.is_relative_to(root) else str(path)


def queue_archive_refresh(session):
    # Aynı hesapta art arda gelen düzenlemeler için tek bir kalıcı istek yeterli.
    session.exec(
        sqlite_insert(StatementFileOperation)
        .values(id="refresh", source="")
        .on_conflict_do_update(index_elements=["id"], set_={"next_attempt": 0})
    )


def queue_statement_archive(session, uploads_dir, statement):
    from app.persistence.card_migration import resolve_pending_owner
    from app.statements.validation import statement_needs_review

    if statement.card_last_4 and not statement_needs_review(statement):
        resolve_pending_owner(session, statement.card_last_4)
    if statement.source:
        source = get_valid_file_path(uploads_dir, statement.source)
        if source:
            statement.source = relative_source(uploads_dir, source)
            if not statement.archive_hash:
                statement.archive_hash = archive_digest(source)
    queue_archive_refresh(session)


def queue_statement_file_deletion(session, uploads_dir, path, digest=None):
    source = get_valid_file_path(uploads_dir, path)
    if not source:
        return
    session.add(
        StatementFileOperation(
            source=relative_source(uploads_dir, source),
            archive_hash=digest or archive_digest(source),
        )
    )


def _referenced_sources(session, directory):
    referenced = set()
    for source in session.exec(select(Statement.source)):
        if source:
            referenced.add(name_key(source))
            # Geçişte hem kayıt hem de kuyruk eski mutlak yolu taşıyabilir.
            if _absolute_source(source):
                actual = get_valid_file_path(directory, source)
                if actual:
                    referenced.add(name_key(actual))
    return referenced


def _unlink_queued(session, directory):
    operations = session.exec(
        select(StatementFileOperation).where(
            StatementFileOperation.id != "refresh",
            StatementFileOperation.next_attempt <= time.time(),
        )
    ).all()
    if not operations:
        return
    referenced = _referenced_sources(session, directory)
    for op in operations:
        # Eski sürümün taşıma hedefini kullanma. Güncel kayda göre yeniden planla.
        if op.destination:
            queue_archive_refresh(session)
            session.delete(op)
            continue
        try:
            # Silmede yalnız tam yol eşleşmesine izin ver, dosya adıyla arama yapma.
            actual = get_valid_file_path(directory, op.source, legacy_index={})
            path = _statement_path(directory, actual or op.source)
            if path.is_file():
                if not op.archive_hash or archive_digest(path) != op.archive_hash:
                    raise ValueError("Korunan dosya")
                candidates = (op.source, str(path), relative_source(directory, path))
                if referenced.isdisjoint(name_key(candidate) for candidate in candidates):
                    _remove_path(directory, path)
            session.delete(op)
        except (ValueError, OSError) as exc:
            logging.getLogger(__name__).warning(
                "Dosya silinemedi, işlem korunuyor: %s",
                op.id,
                extra={
                    "diagnostic_exception": exc,
                    "safe_fields": {"state": "deferred", "retry_after_seconds": 300},
                },
            )
            op.next_attempt = time.time() + 300
    session.commit()


def _copy_verified(source, destination, digest):
    """Yarım dosyayı yayımlama. Aynı kopyadan sonra kesinti olmuşsa devam et."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    if not destination.exists():
        temporary = destination.with_name(f".{uuid.uuid4().hex}.tmp")
        try:
            with temporary.open("xb") as output, source.open("rb") as original:
                shutil.copyfileobj(original, output, 1024 * 1024)
                output.flush()
                os.fsync(output.fileno())
            if archive_digest(temporary) != digest:
                raise ValueError("Kopya doğrulanamadı.")
            if os.name == "nt":
                temporary.rename(destination)  # Windows, mevcut hedefi değiştirmez.
            else:
                os.link(temporary, destination)  # POSIX rename mevcut dosyayı ezebilir.
            clear_archive_summary()
        finally:
            temporary.unlink(missing_ok=True)
    if archive_digest(destination) != digest:
        raise ValueError("Arşiv hedefi doğrulanamadı.")


def _archive_sources(directory, rows, names):
    paths = {}
    reserved = set()
    legacy_index = {}
    if any(row.source and _absolute_source(row.source) for row in rows):
        for entry in _legacy_period_pdfs(directory):
            legacy_index.setdefault(entry.stem, []).append(entry)
    for row in rows:
        if not row.source:
            continue
        actual = get_valid_file_path(directory, row.source, legacy_index)
        if not actual:
            reserved.add(name_key(row.source))
            continue
        path = Path(actual)
        if row.id not in names:
            reserved.add(name_key(relative_source(directory, path)))
        if path in paths:
            raise ValueError("Aynı dosyaya birden fazla ekstre bağlı.")
        paths[path] = row
    return paths, reserved


def _verify_archive_source(row, path):
    digest = archive_digest(path)
    if row.archive_hash and row.archive_hash != digest:
        raise ValueError(f"Ekstre #{row.id} arşiv özeti değişmiş.")
    if (not row.archive_hash and row.file_hash and row.source_type != "mail_body") and (
        calculate_file_hash(str(path)) != row.file_hash
    ):
        raise ValueError(f"Ekstre #{row.id} eski dosya özeti farklı.")
    row.archive_hash = digest


def _archive_destination(directory, target, row, path, relative, paths, reserved):
    for candidate in alternatives(target, row):
        destination = _statement_path(directory, candidate)
        if name_key(candidate) in reserved:
            continue
        if destination == path and candidate == relative:
            return candidate, destination
        if (
            destination not in paths
            and destination.exists()
            and (not destination.is_file() or archive_digest(destination) != row.archive_hash)
        ):
            continue
        return candidate, destination
    raise ValueError(f"Ekstre #{row.id} için boş dosya adı bulunamadı.")


def _reconcile(session, directory, owners):
    rows = session.exec(
        select(Statement)
        .options(
            load_only(
                Statement.source,
                Statement.source_type,
                Statement.archive_hash,
                Statement.file_hash,
                Statement.bank_name,
                Statement.card_last_4,
                Statement.notification_id,
                Statement.statement_date,
                Statement.due_date,
                Statement.next_statement_date,
                Statement.extraction_warnings,
                Statement.total_debt_kurus,
                Statement.manually_reviewed,
            )
        )
        .order_by(Statement.id)
    ).all()
    names = archive_names(rows, owners)
    paths, reserved = _archive_sources(directory, rows, names)
    staged = False
    for path, row in paths.items():
        relative = relative_source(directory, path)
        target = names.get(row.id, relative if not Path(relative).is_absolute() else path.name)
        if not row.archive_hash or relative != target:
            _verify_archive_source(row, path)
        row.source = relative
        if relative == target:
            reserved.add(name_key(target))
            continue
        target, destination = _archive_destination(
            directory, target, row, path, relative, paths, reserved
        )
        reserved.add(name_key(target))
        if target == relative:
            continue
        if destination in paths:
            # İki kart sahibinin yer değiştirmesi dahil ad döngülerini iki turda çöz.
            target = f".moving/{row.notification_id}.pdf"
            destination = _statement_path(directory, target)
            staged = True
        _copy_verified(path, destination, row.archive_hash)
        row.source = target
        session.add(StatementFileOperation(source=relative, archive_hash=row.archive_hash))
    return staged


def process_statement_file_operations(engine, uploads_dir, *, strict=False, startup=False):
    with file_lock("pdf-processing", blocking=strict) as acquired:
        if not acquired:
            return
        if startup:
            _remove_empty_periods(uploads_dir)
        with Session(engine) as session:
            _unlink_queued(session, uploads_dir)
            refresh = session.get(StatementFileOperation, "refresh")
            if not refresh or (not strict and refresh.next_attempt > time.time()):
                return
            try:
                owners = active_card_owners()
                for _ in range(2):
                    staged = _reconcile(session, uploads_dir, owners)
                    if not staged:
                        session.delete(refresh)
                    session.commit()
                    _unlink_queued(session, uploads_dir)
                    if not staged:
                        return
                raise ValueError("Arşiv çakışması giderilemedi.")
            except (ValueError, OSError) as exc:
                session.rollback()
                if strict:
                    raise
                refresh.next_attempt = time.time() + 300
                session.commit()
                logging.getLogger(__name__).warning(
                    "Arşiv doğrulanamadı. İşlem ertelendi.",
                    extra={
                        "diagnostic_exception": exc,
                        "safe_fields": {"state": "deferred", "retry_after_seconds": 300},
                    },
                )


def prepare_account_archive(engine, *, strict=True):
    with file_lock("schema"):
        migrate_account_directory()
    try:
        _prepare_account_data(engine, strict=strict)
    except (InvalidToken, ValueError, TypeError, SQLAlchemyError, OSError):
        if strict:
            raise
        logging.getLogger(__name__).exception(
            "Hesap verileri hazırlanamadı.",
            extra={
                "event_code": "account_prepare_failed",
                "safe_fields": {"account_id": current_account.get().id},
            },
        )


def _prepare_account_data(engine, *, strict):
    from app.persistence.card_migration import migrate_card_data

    migrate_card_data()
    directory = account_uploads_dir()
    with Session(engine) as session:
        for job in session.exec(
            select(BackgroundJob).where(
                BackgroundJob.kind == "upload",
                BackgroundJob.status.in_((*ACTIVE, JobStatus.ERROR)),
            )
        ):
            try:
                payload = json.loads(job.payload)
            except (TypeError, ValueError):
                continue
            if not isinstance(payload, dict) or not isinstance(payload.get("file_path"), str):
                continue
            path = get_valid_file_path(directory, payload.get("file_path"))
            if path and path != payload["file_path"]:
                payload["file_path"] = path
                job.payload = json.dumps(payload, ensure_ascii=False)
        queue_archive_refresh(session)
        session.commit()
    process_statement_file_operations(engine, directory, strict=strict, startup=True)


def missing_sources(uploads_dir, sources):
    return {path for path in set(sources) if not get_valid_file_path(uploads_dir, path)}


def prepare_archives(engine, *, strict=True):
    """Ayrı hesaplar boş veritabanıyla açılmadan önce bütün eski dizinleri taşı."""
    with GlobalSession(engine) as db:
        users = db.exec(select(AppUser).order_by(AppUser.id)).all()
    for user in users:
        with contextlib.suppress(AccountUnavailable), account_scope(user):
            prepare_account_archive(engine, strict=strict)
