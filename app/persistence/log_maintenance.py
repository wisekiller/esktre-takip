import logging
from contextlib import suppress
from datetime import datetime, timedelta

from sqlmodel import select

from app.core.account_scope import AccountUnavailable, account_scope
from app.core.config import TURKEY_TIMEZONE
from app.core.locking import file_lock
from app.core.log_store import maintain
from app.core.system_log import event
from app.persistence.activity import purge_activity
from app.persistence.database import GlobalSession, engine
from app.persistence.models import AppSetting, AppUser

KEY = "log_maintenance_at"


def last_run():
    with GlobalSession(engine) as db:
        stamp = db.get(AppSetting, KEY)
        return datetime.fromisoformat(stamp.value) if stamp else None


def _run(now):
    due = now.replace(hour=3, minute=0, second=0, microsecond=0)
    if now < due:
        due -= timedelta(days=1)
    previous = last_run()
    if previous and previous >= due:
        return
    archived = maintain(now)
    if archived:
        event("archive", count=archived)
    with GlobalSession(engine) as db:
        users = db.exec(select(AppUser)).all()
    count = 0
    for user in users:
        with suppress(AccountUnavailable), account_scope(user):
            count += purge_activity(now)
    with GlobalSession(engine) as db:
        db.merge(AppSetting(key=KEY, value=now.isoformat()))
        db.commit()
    event("maintenance", count=count)


def scheduled_cleanup():
    try:
        with file_lock("log-maintenance", blocking=False) as acquired:
            if acquired:
                _run(datetime.now(TURKEY_TIMEZONE))
    except Exception:
        logging.getLogger(__name__).exception(
            "Log bakımı tamamlanamadı.", extra={"event_code": "maintenance_error"}
        )
