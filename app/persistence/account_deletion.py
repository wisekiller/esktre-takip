"""Silme niyetini dosya işlemlerinden önce kaydet ve kesintiden sonra devam et."""

import logging
from contextlib import suppress

from sqlalchemy import delete
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, select

from app.core.account_scope import AccountScope
from app.core.config import APP_USER, UPLOADS_DIR
from app.core.locking import account_access, account_lock_path, file_lock
from app.persistence.database import engine, main_database_path
from app.persistence.database_layout import account_removal_paths, remove_account_files
from app.persistence.disk_usage import clear_archive_summary
from app.persistence.models import AccountIntegration, AppSetting, AppUser, AuthSession

LAST_DELETED_ID = "last_deleted_user_id"
log = logging.getLogger(__name__)


def delete_account(db, user):
    """Çağıran auth-users kilidini tutar. Aynı silme yeniden çalıştırılabilir."""
    user_id = user.id
    if user.username == APP_USER:
        raise ValueError("Ana hesap silinemez.")
    scope = AccountScope(user_id, user.username, user.role, frozenset())
    with account_access(user_id, exclusive=True):
        paths = account_removal_paths(main_database_path(engine), UPLOADS_DIR, scope)
        if not user.deletion_pending:
            user.active = False
            user.deletion_pending = True
            user.session_version += 1
            db.exec(delete(AuthSession).where(AuthSession.user_id == user_id))
            db.commit()
        try:
            remove_account_files(*paths)
        finally:
            clear_archive_summary()
        db.exec(delete(AccountIntegration).where(AccountIntegration.user_id == user_id))
        previous = db.get(AppSetting, LAST_DELETED_ID)
        if not previous or int(previous.value) < user_id:
            db.merge(AppSetting(key=LAST_DELETED_ID, value=str(user_id)))
        db.delete(user)
        db.commit()
    with suppress(OSError):
        account_lock_path(user_id).unlink(missing_ok=True)


def resume_deletions():
    with file_lock("auth-users"), Session(engine) as db:
        ids = db.exec(select(AppUser.id).where(AppUser.deletion_pending.is_(True))).all()
        for user_id in ids:
            try:
                delete_account(db, db.get(AppUser, user_id))
            except (OSError, ValueError, RuntimeError, SQLAlchemyError):
                db.rollback()
                log.exception("Hesap silme tamamlanamadı: %s", user_id)
        # Önceki sürümden kalan kilitleri de temizle. Mevcut hesapların kilitlerine dokunma.
        registered = set(db.exec(select(AppUser.id)).all())
        for path in account_lock_path(0).parent.glob("account-*.lock"):
            number = path.stem.removeprefix("account-")
            if number.isdecimal() and int(number) not in registered:
                with suppress(OSError):
                    path.unlink()
