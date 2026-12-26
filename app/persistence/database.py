from functools import lru_cache
from pathlib import Path

from sqlalchemy import event
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool
from sqlmodel import Session as GlobalSession
from sqlmodel import create_engine, select

from app.core.account_scope import account_uploads_dir, current_account, legacy_account_uploads_dir
from app.core.config import PROJECT_ROOT, SETTINGS
from app.core.locking import file_lock
from app.persistence import models as _models  # Bütün tabloları SQLModel üstverisine kaydeder.
from app.persistence.database_layout import (
    account_database_path,
    prepare_account_database,
    prepare_layout,
)
from app.persistence.migrations import initialize_schema

DATABASE_URL = SETTINGS.database_url
db_url = make_url(DATABASE_URL)
if db_url.drivername.startswith("sqlite") and db_url.database not in (None, "", ":memory:"):
    db_path = Path(db_url.database)
    if not db_path.is_absolute():
        db_path = PROJECT_ROOT / db_path
    db_url = db_url.set(database=str(db_path.absolute()))
connect_args = (
    {"timeout": 30, "check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
)


def _enable_sqlite_foreign_keys(dbapi_connection, _):
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


engine = create_engine(db_url, echo=False, hide_parameters=True, connect_args=connect_args)
if engine.url.drivername.startswith("sqlite"):
    event.listen(engine, "connect", _enable_sqlite_foreign_keys)


@lru_cache(maxsize=32)
def _account_engine(database_path):
    account_engine = create_engine(
        make_url("sqlite:///unused").set(database=str(database_path)),
        poolclass=NullPool,  # Windows üzerinde kapalı hesapların dosyalarını açık tutma.
        hide_parameters=True,
        connect_args={"timeout": 30, "check_same_thread": False},
    )
    event.listen(account_engine, "connect", _enable_sqlite_foreign_keys)
    with file_lock("schema"):
        prepare_account_database(
            database_path,
            Path(account_uploads_dir()).parent,
            legacy_account_uploads_dir().parent,
        )
        initialize_schema(account_engine)
    return account_engine


def data_engine(bind=engine):
    scope = current_account.get()
    if not scope or scope.legacy or bind is not engine:
        return bind
    return _account_engine(account_database_path(main_database_path(bind), scope.id))


def account_exists(user_id):
    user = _models.AppUser
    with GlobalSession(engine) as db:
        return (
            db.exec(
                select(user.id).where(user.id == user_id, user.deletion_pending.is_(False))
            ).first()
            is not None
        )


def main_database_path(bind):
    if bind.url.get_backend_name() == "sqlite" and bind.url.database not in (None, "", ":memory:"):
        return Path(bind.url.database)
    return PROJECT_ROOT / "data/database/kredi_ekstre.db"


class Session(GlobalSession):
    def __init__(self, bind=engine, **kwargs):
        super().__init__(data_engine(bind), **kwargs)


def account_session() -> GlobalSession:
    if current_account.get() is None:
        raise RuntimeError("Hesap bağlamı gerekli.")
    return GlobalSession(data_engine(engine))


def init_db():
    with file_lock("schema"):
        if engine.url.get_backend_name() == "sqlite" and engine.url.database not in (
            None,
            "",
            ":memory:",
        ):
            prepare_layout(
                PROJECT_ROOT,
                main_database_path(engine),
                PROJECT_ROOT / SETTINGS.uploads_dir,
                PROJECT_ROOT / SETTINGS.locks_dir,
            )
        initialize_schema(engine)


def get_session():
    with Session(engine) as session:
        yield session


def dashboard_revision(session):
    from sqlalchemy import text

    revision = session.exec(
        text("SELECT revision FROM dashboard_revision WHERE id = 1")
    ).scalar_one()
    account = current_account.get()
    permissions = ",".join(sorted(account.disabled_features)) if account else ""
    return f"{revision}:{permissions}"
