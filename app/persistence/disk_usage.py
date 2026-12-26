import os
import re
import shutil
import stat
import time
from contextlib import suppress
from pathlib import Path
from threading import Lock

from sqlmodel import select

from app.core.account_scope import (
    AccountUnavailable,
    account_scope,
    account_uploads_dir,
    current_account,
    legacy_account_uploads_dir,
)
from app.persistence.database import GlobalSession, main_database_path
from app.persistence.database_layout import account_database_path
from app.persistence.models import AppUser

_ARCHIVE_SUMMARY = {}
_ARCHIVE_SUMMARY_LOCK = Lock()


def clear_archive_summary():
    with _ARCHIVE_SUMMARY_LOCK:
        _ARCHIVE_SUMMARY.clear()


def _archive_summary(uploads_dir, *, exclude_account_dirs=False):
    cache_key = (os.path.realpath(uploads_dir), exclude_account_dirs)
    with _ARCHIVE_SUMMARY_LOCK:
        cached = _ARCHIVE_SUMMARY.get(cache_key)
        if cached and time.monotonic() < cached[0]:
            return cached[1]
        size, pdf_count = 0, 0
        for root, dirs, files in os.walk(cache_key[0]):
            if exclude_account_dirs and root == cache_key[0]:
                dirs[:] = [
                    folder
                    for folder in dirs
                    if folder == "tarihsiz" or re.fullmatch(r"\d{4}", folder)
                ]
            for file_name in files:
                path = Path(root) / file_name
                if path.suffix.lower() != ".pdf" or path.is_symlink():
                    continue
                try:
                    size += path.stat().st_size
                    pdf_count += 1
                except OSError:
                    continue
        result = size, pdf_count
        _ARCHIVE_SUMMARY[cache_key] = time.monotonic() + 30, result
        return result


def _directory_size(directory: str) -> int | None:
    """İzlenen dizindeki dosyaların toplam boyutu. Bağlantı hedeflerine girme."""
    total = 0
    pending = [directory]
    try:
        while pending:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except FileNotFoundError:
                        continue  # Tarama sırasında silinen geçici dosya.
                    if stat.S_ISREG(info.st_mode):
                        total += info.st_size
                    elif stat.S_ISDIR(info.st_mode) and not (
                        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                    ):
                        pending.append(entry.path)
    except OSError:
        return None
    return total


def _database_size(path):
    size = 0
    for suffix in ("", "-wal", "-shm"):
        try:
            size += Path(str(path) + suffix).stat().st_size
        except OSError:
            continue
    return size


def _logo_size(directory):
    size = 0
    try:
        if directory.resolve() != directory.parent.resolve() / "images":
            return 0
        for path in directory.glob("*.png"):
            if not path.is_symlink() and path.is_file():
                size += path.stat().st_size
    except OSError:
        pass
    return size


def _account_disk_usage(engine, uploads_dir):
    with GlobalSession(engine) as db:
        users = db.exec(select(AppUser).order_by(AppUser.username)).all()
    root_database = engine.url.database if engine.url.drivername.startswith("sqlite") else None
    accounts = []
    for user in users:
        with suppress(AccountUnavailable), account_scope(user):
            current_dir = Path(account_uploads_dir())
            legacy_dir = legacy_account_uploads_dir()
            size, count = _archive_summary(current_dir)
            legacy_size, legacy_count = _archive_summary(legacy_dir)
            size += legacy_size
            count += legacy_count
            if current_account.get().legacy:
                old_size, old_count = _archive_summary(uploads_dir, exclude_account_dirs=True)
                size += old_size
                count += old_count
                database_size = _database_size(root_database) if root_database else 0
            else:
                database_size = _database_size(
                    account_database_path(main_database_path(engine), user.id)
                )
            accounts.append(
                {
                    "username": user.username,
                    "uploads_size": size,
                    "logo_size": _logo_size(current_dir.parent / "images"),
                    "uploads_pdf_count": count,
                    "database_size": database_size,
                }
            )
    return accounts


def disk_usage_summary(engine, project_root: str, uploads_dir: str):
    database = engine.url.database
    candidates = [
        project_root,
        uploads_dir,
        Path(database).parent if database else None,
        Path.cwd(),
    ]
    usage = None
    disk_path = None
    for candidate in candidates:
        if not candidate or not Path(candidate).exists():
            continue
        try:
            usage = shutil.disk_usage(candidate)
            disk_path = os.path.realpath(candidate)
            break
        except OSError:
            continue
    if usage is None:
        return None

    uploads_size, uploads_pdf_count = _archive_summary(uploads_dir)
    accounts = _account_disk_usage(engine, uploads_dir)

    database_size = None
    if engine.url.drivername.startswith("sqlite") and engine.url.database not in (
        None,
        "",
        ":memory:",
    ):
        database_size = sum(account["database_size"] for account in accounts)
    return {
        "total": usage.total,
        "used": usage.used,
        "free": usage.free,
        "used_percent": round((usage.used / usage.total) * 100, 1) if usage.total else 0,
        "path": disk_path,
        "application_size": _directory_size(disk_path),
        "database_size": database_size,
        "uploads_size": uploads_size,
        "uploads_pdf_count": uploads_pdf_count,
        "accounts": accounts,
    }
