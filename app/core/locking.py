import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from app.core.account_scope import current_account
from app.core.config import PROJECT_ROOT, SETTINGS

_LOCAL_LOCKS = {}
_LOCAL_GUARD = threading.Lock()


@contextmanager
def file_lock(name, blocking=True):
    configured = Path(SETTINGS.locks_dir)
    locks_dir = configured if configured.is_absolute() else PROJECT_ROOT / configured
    account = current_account.get()
    if account and name not in {
        "auth-users",
        "login-rate",
        "scheduler",
        "schema",
        "log-files",
        "log-maintenance",
    }:
        directory = account.directory_name
        locks_dir /= "~global" if directory.casefold() == "global" else directory
    else:
        locks_dir /= "global"
    locks_dir.mkdir(parents=True, exist_ok=True)
    path = locks_dir / f"{name}.lock"
    with _LOCAL_GUARD:
        local = _LOCAL_LOCKS.setdefault(str(path), threading.Lock())
    if not local.acquire(blocking=blocking):
        yield False
        return
    try:
        with path.open("a+b") as handle:
            acquired = _acquire(handle, name, blocking)
            try:
                yield acquired
            finally:
                if acquired:
                    _release(handle)
    finally:
        local.release()


def _acquire(handle, name, blocking):
    if os.name != "nt":
        import fcntl

        try:
            fcntl.flock(handle, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
            return True
        except BlockingIOError:
            return False

    import msvcrt

    if handle.seek(0, 2) == 0:
        handle.write(b"0")
        handle.flush()
    handle.seek(0)
    deadline = time.monotonic() + 30
    while True:
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError as exc:
            if exc.errno not in (13, 36):
                raise
            if not blocking:
                return False
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Lock timed out: {name}") from exc
            time.sleep(0.05)


def _release(handle):
    if os.name == "nt":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle, fcntl.LOCK_UN)


def try_file_lock(name):
    context = file_lock(name, blocking=False)
    if context.__enter__():
        return context
    context.__exit__(None, None, None)
    return None


def release_file_lock(context):
    if context is not None:
        context.__exit__(None, None, None)


def account_lock_path(user_id):
    return PROJECT_ROOT / SETTINGS.locks_dir / "global" / f"account-{int(user_id)}.lock"


@contextmanager
def account_access(user_id, *, exclusive=False):
    """Normal işlemler birlikte çalışabilir. Silme için hesabın boş olması gerekir."""
    path = account_lock_path(user_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            # Okuyucular ayrı baytları, silme işlemi tüm aralığı kilitler.
            for offset in range(1, 1025):
                handle.seek(offset)
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1024 if exclusive else 1)
                    break
                except OSError as exc:
                    if exc.errno not in (13, 36):
                        raise
                    if exclusive:
                        raise BlockingIOError("Hesap kullanımda.") from exc
            else:
                raise BlockingIOError("Hesap kullanımda.")
        else:
            import fcntl

            mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
            fcntl.flock(handle, mode | fcntl.LOCK_NB)
        yield
