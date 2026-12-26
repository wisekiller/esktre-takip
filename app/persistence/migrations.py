import hashlib
import json
import uuid
from functools import lru_cache

from sqlmodel import SQLModel


def initialize_schema(engine):
    SQLModel.metadata.create_all(engine)
    if not engine.url.drivername.startswith("sqlite"):
        return
    with engine.connect() as connection:
        try:
            _upgrade(connection)
        finally:
            connection.rollback()
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")


def _upgrade(connection):
    connection.exec_driver_sql("PRAGMA journal_mode=WAL")
    connection.exec_driver_sql("PRAGMA busy_timeout=30000")
    connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
    connection.exec_driver_sql(
        "CREATE TABLE IF NOT EXISTS schema_migration (version INTEGER PRIMARY KEY, applied_at VARCHAR NOT NULL)"
    )
    connection.exec_driver_sql("BEGIN IMMEDIATE")
    applied = {row[0] for row in connection.exec_driver_sql("SELECT version FROM schema_migration")}

    migrations = (
        (1, _migrate_1),
        (2, _migrate_2),
        (3, _migrate_3),
        (4, _migrate_4),
        (5, _migrate_5),
        (6, _migrate_6),
        (7, _migrate_7),
        (8, _migrate_8),
        (9, _migrate_9),
        (10, _migrate_10),
        (11, _migrate_11),
        (12, _migrate_12),
        (13, _migrate_13),
        (14, _migrate_14),
        (15, _migrate_15),
        (16, _migrate_16),
        (17, _migrate_17),
        (18, _migrate_18),
        (19, _migrate_19),
        (20, _migrate_20),
        (21, _migrate_21),
        (22, _migrate_22),
        (23, _migrate_23),
    )
    for version, migrate in migrations:
        if version not in applied:
            migrate(connection)
    _upgrade_legacy_catalog(connection, applied)
    for version, migrate in ((26, _migrate_26), (27, _migrate_27)):
        if version not in applied:
            migrate(connection)
    _upgrade_bank_catalog(connection, applied)
    for version, migrate in (
        (32, _migrate_32),
        (33, _migrate_33),
        (34, _migrate_34),
        (35, _migrate_35),
    ):
        if version not in applied:
            migrate(connection)
    if connection.exec_driver_sql("PRAGMA foreign_key_check").first():
        raise RuntimeError("Veritabanı ilişkileri doğrulanamadı.")
    connection.commit()
    connection.exec_driver_sql("PRAGMA foreign_keys=ON")


def _upgrade_legacy_catalog(connection, applied):
    if 24 not in applied or 25 not in applied:
        from app.statements.banks import migration_bank_catalog

        with migration_bank_catalog():
            if 24 not in applied:
                _migrate_24(connection)
            if 25 not in applied:
                _migrate_25(connection)


def _migrate_1(connection):
    columns = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(statement)")}
    if "next_statement_date" not in columns:
        connection.exec_driver_sql("ALTER TABLE statement ADD COLUMN next_statement_date VARCHAR")
    if "mail_uid" not in columns:
        connection.exec_driver_sql("ALTER TABLE statement ADD COLUMN mail_uid VARCHAR")
    if "extraction_warnings" not in columns:
        connection.exec_driver_sql("ALTER TABLE statement ADD COLUMN extraction_warnings VARCHAR")
    if "manually_reviewed" not in columns:
        connection.exec_driver_sql(
            "ALTER TABLE statement ADD COLUMN manually_reviewed BOOLEAN NOT NULL DEFAULT 0"
        )
    for table, column, definition in (
        ("appuser", "session_version", "INTEGER NOT NULL DEFAULT 0"),
        ("loginattempt", "account_key", "VARCHAR"),
        ("scanhistory", "status", "VARCHAR NOT NULL DEFAULT 'success'"),
        ("scanhistory", "error", "VARCHAR"),
    ):
        existing = {row[1] for row in connection.exec_driver_sql(f"PRAGMA table_info({table})")}
        if column not in existing:
            connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
    connection.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_loginattempt_account_key ON loginattempt(account_key)"
    )
    connection.exec_driver_sql(
        "INSERT INTO schema_migration(version, applied_at) VALUES (1, CURRENT_TIMESTAMP)"
    )


def _migrate_2(connection):
    columns = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(statement)")}
    if "deduplication_key" not in columns:
        connection.exec_driver_sql("ALTER TABLE statement ADD COLUMN deduplication_key VARCHAR")
    if "notification_id" not in columns:
        connection.exec_driver_sql("ALTER TABLE statement ADD COLUMN notification_id VARCHAR")
    outbox_columns = {
        row[1] for row in connection.exec_driver_sql("PRAGMA table_info(notificationoutbox)")
    }
    for column, definition in (
        ("status", "VARCHAR NOT NULL DEFAULT 'pending'"),
        ("locked_until", "FLOAT NOT NULL DEFAULT 0"),
        ("last_error", "VARCHAR"),
    ):
        if column not in outbox_columns:
            connection.exec_driver_sql(
                f"ALTER TABLE notificationoutbox ADD COLUMN {column} {definition}"
            )
    connection.exec_driver_sql(
        "CREATE TABLE IF NOT EXISTS schema_migration (version INTEGER PRIMARY KEY, applied_at VARCHAR NOT NULL)"
    )
    rows = connection.exec_driver_sql(
        "SELECT id, card_last_4, statement_date, "
        + ("total_debt" if "total_debt" in columns else "total_debt_kurus / 100.0")
        + ", bank_name, notification_id, deduplication_key FROM statement ORDER BY id"
    ).fetchall()
    seen = set()
    for row in rows:
        notification_id = row[5] or uuid.uuid4().hex
        dedupe_key = row[6]
        if dedupe_key:
            seen.add(dedupe_key)
        if not dedupe_key and row[2] and not str(row[4] or "").startswith("HATA -"):
            identity = row[1] or str(row[4] or "").split(" (*", 1)[0].strip().casefold()
            amount = f"{float(row[3]):.2f}" if row[3] is not None else "-"
            candidate = hashlib.sha256(f"{identity}|{row[2]}|{amount}".encode()).hexdigest()
            if candidate not in seen:
                dedupe_key = candidate
                seen.add(candidate)
        connection.exec_driver_sql(
            "UPDATE statement SET notification_id=?, deduplication_key=? WHERE id=?",
            (notification_id, dedupe_key, row[0]),
        )
    connection.exec_driver_sql(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_statement_notification_id ON statement(notification_id)"
    )
    connection.exec_driver_sql(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_statement_deduplication_key ON statement(deduplication_key) WHERE deduplication_key IS NOT NULL"
    )
    connection.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_notificationoutbox_status ON notificationoutbox(status)"
    )
    connection.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_notificationoutbox_locked_until ON notificationoutbox(locked_until)"
    )
    connection.exec_driver_sql(
        "INSERT INTO schema_migration(version, applied_at) VALUES (2, CURRENT_TIMESTAMP)"
    )


def _migrate_3(connection):
    if not connection.exec_driver_sql("PRAGMA foreign_key_list(authsession)").fetchall():
        connection.exec_driver_sql("ALTER TABLE authsession RENAME TO authsession_legacy")
        connection.exec_driver_sql(
            "CREATE TABLE authsession (token_hash VARCHAR NOT NULL PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES appuser(id) ON DELETE CASCADE, session_version INTEGER NOT NULL, last_activity FLOAT NOT NULL, expires_at FLOAT NOT NULL, remember BOOLEAN NOT NULL DEFAULT 0)"
        )
        connection.exec_driver_sql(
            "INSERT INTO authsession SELECT a.token_hash,a.user_id,a.session_version,a.last_activity,a.expires_at,a.remember FROM authsession_legacy a JOIN appuser u ON u.id=a.user_id"
        )
        connection.exec_driver_sql("DROP TABLE authsession_legacy")
        connection.exec_driver_sql("CREATE INDEX ix_authsession_user_id ON authsession(user_id)")
        connection.exec_driver_sql(
            "CREATE INDEX ix_authsession_expires_at ON authsession(expires_at)"
        )
    if not connection.exec_driver_sql("PRAGMA foreign_key_list(notificationoutbox)").fetchall():
        connection.exec_driver_sql(
            "ALTER TABLE notificationoutbox RENAME TO notificationoutbox_legacy"
        )
        connection.exec_driver_sql(
            "CREATE TABLE notificationoutbox (notification_key VARCHAR NOT NULL PRIMARY KEY, statement_id INTEGER REFERENCES statement(id) ON DELETE CASCADE, message VARCHAR NOT NULL, next_attempt FLOAT NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0, status VARCHAR NOT NULL DEFAULT 'pending', locked_until FLOAT NOT NULL DEFAULT 0, last_error VARCHAR)"
        )
        connection.exec_driver_sql(
            "INSERT INTO notificationoutbox SELECT o.notification_key,o.statement_id,o.message,o.next_attempt,o.attempts,o.status,o.locked_until,o.last_error FROM notificationoutbox_legacy o LEFT JOIN statement s ON s.id=o.statement_id WHERE o.statement_id IS NULL OR s.id IS NOT NULL"
        )
        connection.exec_driver_sql("DROP TABLE notificationoutbox_legacy")
        connection.exec_driver_sql(
            "CREATE INDEX ix_notificationoutbox_statement_id ON notificationoutbox(statement_id)"
        )
        connection.exec_driver_sql(
            "CREATE INDEX ix_notificationoutbox_next_attempt ON notificationoutbox(next_attempt)"
        )
        connection.exec_driver_sql(
            "CREATE INDEX ix_notificationoutbox_status ON notificationoutbox(status)"
        )
        connection.exec_driver_sql(
            "CREATE INDEX ix_notificationoutbox_locked_until ON notificationoutbox(locked_until)"
        )
    if not connection.exec_driver_sql("PRAGMA foreign_key_list(telegramnotification)").fetchall():
        connection.exec_driver_sql(
            "ALTER TABLE telegramnotification RENAME TO telegramnotification_legacy"
        )
        connection.exec_driver_sql(
            "CREATE TABLE telegramnotification (notification_key VARCHAR NOT NULL PRIMARY KEY, statement_id INTEGER REFERENCES statement(id) ON DELETE CASCADE, sent_at DATETIME NOT NULL)"
        )
        connection.exec_driver_sql(
            "INSERT INTO telegramnotification SELECT t.notification_key,t.statement_id,t.sent_at FROM telegramnotification_legacy t LEFT JOIN statement s ON s.id=t.statement_id WHERE t.statement_id IS NULL OR s.id IS NOT NULL"
        )
        connection.exec_driver_sql("DROP TABLE telegramnotification_legacy")
        connection.exec_driver_sql(
            "CREATE INDEX ix_telegramnotification_statement_id ON telegramnotification(statement_id)"
        )
        connection.exec_driver_sql(
            "CREATE INDEX ix_telegramnotification_sent_at ON telegramnotification(sent_at)"
        )
    connection.exec_driver_sql(
        "INSERT INTO schema_migration(version, applied_at) VALUES (3, CURRENT_TIMESTAMP)"
    )


def _migrate_4(connection):
    connection.exec_driver_sql(
        "DELETE FROM telegrammessage WHERE telegram_message_id IS NOT NULL AND id NOT IN (SELECT MIN(id) FROM telegrammessage WHERE telegram_message_id IS NOT NULL GROUP BY direction, telegram_message_id)"
    )
    connection.exec_driver_sql(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_telegrammessage_direction_message ON telegrammessage(direction, telegram_message_id) WHERE telegram_message_id IS NOT NULL"
    )
    connection.exec_driver_sql(
        "INSERT INTO schema_migration(version, applied_at) VALUES (4, CURRENT_TIMESTAMP)"
    )


def _migrate_5(connection):
    connection.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_statement_file_hash ON statement(file_hash)"
    )
    connection.exec_driver_sql(
        "INSERT INTO schema_migration(version, applied_at) VALUES (5, CURRENT_TIMESTAMP)"
    )


def _migrate_6(connection):
    columns = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(backgroundjob)")}
    if "next_attempt" not in columns:
        connection.exec_driver_sql(
            "ALTER TABLE backgroundjob ADD COLUMN next_attempt FLOAT NOT NULL DEFAULT 0"
        )
    if "attempts" not in columns:
        connection.exec_driver_sql(
            "ALTER TABLE backgroundjob ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0"
        )
    connection.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_backgroundjob_next_attempt ON backgroundjob(next_attempt)"
    )
    # Önceki sürüm tek başarılı ekten bütün maili tamamlanmış saymış
    # olabilir. Bir defalık doğrulama taraması için bu kaba işaretleri
    # temizle; dosya hash'leri başarılı ekleri hızlıca atlayacaktır.
    connection.exec_driver_sql("DELETE FROM processedmail")
    connection.exec_driver_sql(
        "INSERT INTO schema_migration(version, applied_at) VALUES (6, CURRENT_TIMESTAMP)"
    )


def _migrate_7(connection):
    columns = {
        row[1] for row in connection.exec_driver_sql("PRAGMA table_info(notificationoutbox)")
    }
    if "intended_at" not in columns:
        connection.exec_driver_sql(
            "ALTER TABLE notificationoutbox ADD COLUMN intended_at FLOAT NOT NULL DEFAULT 0"
        )
    connection.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_notificationoutbox_intended_at ON notificationoutbox(intended_at)"
    )
    connection.exec_driver_sql(
        "INSERT INTO schema_migration(version, applied_at) VALUES (7, CURRENT_TIMESTAMP)"
    )


def _migrate_8(connection):
    columns = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(cardbankname)")}
    if "id" not in columns:
        connection.exec_driver_sql("ALTER TABLE cardbankname RENAME TO cardbankname_legacy")
        connection.exec_driver_sql(
            "CREATE TABLE cardbankname (id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT, card_last_4 VARCHAR NOT NULL UNIQUE, bank_name VARCHAR NOT NULL, created_at DATETIME NOT NULL)"
        )
        connection.exec_driver_sql(
            "INSERT INTO cardbankname(card_last_4,bank_name,created_at) SELECT card_last_4,bank_name,created_at FROM cardbankname_legacy ORDER BY rowid"
        )
        connection.exec_driver_sql("DROP TABLE cardbankname_legacy")
        connection.exec_driver_sql(
            "CREATE UNIQUE INDEX IF NOT EXISTS ix_cardbankname_card_last_4 ON cardbankname(card_last_4)"
        )
    connection.exec_driver_sql(
        "INSERT INTO schema_migration(version, applied_at) VALUES (8, CURRENT_TIMESTAMP)"
    )


def _migrate_9(connection):
    connection.exec_driver_sql(
        "DELETE FROM notificationoutbox WHERE notification_key LIKE 'dashboard-chat:%'"
    )
    connection.exec_driver_sql(
        "INSERT INTO schema_migration(version, applied_at) VALUES (9, CURRENT_TIMESTAMP)"
    )


def _migrate_10(connection):
    connection.exec_driver_sql(
        "DELETE FROM notificationoutbox WHERE notification_key LIKE 'delayed-mail-daily:%'"
    )
    connection.exec_driver_sql(
        "INSERT INTO schema_migration(version, applied_at) VALUES (10, CURRENT_TIMESTAMP)"
    )


def _migrate_11(connection):
    connection.exec_driver_sql(
        "DELETE FROM notificationoutbox WHERE notification_key LIKE 'delayed-mail-daily:1230-v1:%'"
    )
    connection.exec_driver_sql(
        "INSERT INTO schema_migration(version, applied_at) VALUES (11, CURRENT_TIMESTAMP)"
    )


def _migrate_12(connection):
    read_rows = {
        row[0]: row[1]
        for row in connection.exec_driver_sql(
            "SELECT notification_key, read_at FROM notificationread"
        ).fetchall()
    }
    scans = connection.exec_driver_sql(
        "SELECT id, scanned_at, added_items FROM scanhistory WHERE added_items IS NOT NULL"
    ).fetchall()
    for scan_id, scanned_at, raw_items in scans:
        try:
            items = json.loads(raw_items or "[]")
        except (json.JSONDecodeError, TypeError):
            items = []
        if not isinstance(items, list):
            continue
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            key = f"{scan_id}:{index}"
            connection.exec_driver_sql(
                "INSERT OR IGNORE INTO dashboardnotification(notification_key,scan_id,payload,created_at,read_at) VALUES (?,?,?,?,?)",
                (
                    key,
                    scan_id,
                    json.dumps(item, ensure_ascii=False),
                    scanned_at,
                    read_rows.get(key),
                ),
            )
    connection.exec_driver_sql(
        "INSERT INTO schema_migration(version, applied_at) VALUES (12, CURRENT_TIMESTAMP)"
    )


def _migrate_13(connection):
    columns = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(processedmail)")}
    if "file_hashes" not in columns:
        connection.exec_driver_sql("ALTER TABLE processedmail ADD COLUMN file_hashes VARCHAR")
    connection.exec_driver_sql("DELETE FROM processedmail WHERE file_hashes IS NULL")
    connection.exec_driver_sql(
        "INSERT INTO schema_migration(version, applied_at) VALUES (13, CURRENT_TIMESTAMP)"
    )


def _migrate_14(connection):
    columns = {
        row[1] for row in connection.exec_driver_sql("PRAGMA table_info(notificationoutbox)")
    }
    if "failed_at" not in columns:
        connection.exec_driver_sql("ALTER TABLE notificationoutbox ADD COLUMN failed_at FLOAT")
    connection.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_notificationoutbox_failed_at ON notificationoutbox(failed_at)"
    )
    connection.exec_driver_sql(
        "INSERT INTO schema_migration(version, applied_at) VALUES (14, CURRENT_TIMESTAMP)"
    )


def _migrate_15(connection):
    columns = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(statement)")}
    if "manual_review_changes" not in columns:
        connection.exec_driver_sql("ALTER TABLE statement ADD COLUMN manual_review_changes VARCHAR")
    connection.exec_driver_sql(
        "INSERT INTO schema_migration(version, applied_at) VALUES (15, CURRENT_TIMESTAMP)"
    )


def _migrate_16(connection):
    connection.exec_driver_sql(
        "CREATE TABLE IF NOT EXISTS dashboard_revision "
        "(id INTEGER PRIMARY KEY CHECK (id = 1), revision INTEGER NOT NULL)"
    )
    connection.exec_driver_sql("INSERT OR IGNORE INTO dashboard_revision VALUES (1, 0)")
    for table in ("statement", "monthpanel"):
        for action in ("INSERT", "UPDATE", "DELETE"):
            connection.exec_driver_sql(
                f"CREATE TRIGGER IF NOT EXISTS dashboard_{table}_{action.lower()} "
                f"AFTER {action} ON {table} BEGIN "
                "UPDATE dashboard_revision SET revision = revision + 1 WHERE id = 1; END"
            )
    connection.exec_driver_sql(
        "INSERT INTO schema_migration(version, applied_at) VALUES (16, CURRENT_TIMESTAMP)"
    )


def _migrate_17(connection):
    columns = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(appuser)")}
    if "role" not in columns:
        connection.exec_driver_sql(
            "ALTER TABLE appuser ADD COLUMN role VARCHAR NOT NULL DEFAULT 'user'"
        )
    if "active" not in columns:
        connection.exec_driver_sql(
            "ALTER TABLE appuser ADD COLUMN active BOOLEAN NOT NULL DEFAULT 1"
        )
    connection.exec_driver_sql(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_appuser_username ON appuser(username COLLATE NOCASE)"
    )
    connection.exec_driver_sql(
        "INSERT INTO schema_migration(version, applied_at) VALUES (17, CURRENT_TIMESTAMP)"
    )


def _migrate_18(connection):
    columns = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(statement)")}
    if "payment_transactions" not in columns:
        connection.exec_driver_sql("ALTER TABLE statement ADD COLUMN payment_transactions VARCHAR")
    connection.exec_driver_sql(
        "INSERT INTO schema_migration(version, applied_at) VALUES (18, CURRENT_TIMESTAMP)"
    )


def _migrate_19(connection):
    for action in ("INSERT", "DELETE"):
        connection.exec_driver_sql(
            f"CREATE TRIGGER IF NOT EXISTS dashboard_delayedmailignore_{action.lower()} "
            f"AFTER {action} ON delayedmailignore BEGIN "
            "UPDATE dashboard_revision SET revision = revision + 1 WHERE id = 1; END"
        )
    connection.exec_driver_sql(
        "INSERT INTO schema_migration(version, applied_at) VALUES (19, CURRENT_TIMESTAMP)"
    )


def _migrate_20(connection):
    columns = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(appuser)")}
    if "disabled_features" not in columns:
        connection.exec_driver_sql(
            "ALTER TABLE appuser ADD COLUMN disabled_features VARCHAR NOT NULL DEFAULT '[]'"
        )
    connection.exec_driver_sql(
        "INSERT INTO schema_migration(version, applied_at) VALUES (20, CURRENT_TIMESTAMP)"
    )


def _migrate_21_triggers(connection):
    for action in ("INSERT", "DELETE"):
        connection.exec_driver_sql(
            f"CREATE TRIGGER IF NOT EXISTS dashboard_cardclosure_{action.lower()} "
            f"AFTER {action} ON cardclosure BEGIN "
            "UPDATE dashboard_revision SET revision = revision + 1 WHERE id = 1; END"
        )


def _migrate_21(connection):
    _migrate_21_triggers(connection)
    connection.exec_driver_sql(
        "INSERT INTO schema_migration(version, applied_at) VALUES (21, CURRENT_TIMESTAMP)"
    )


def _migrate_22(connection):
    columns = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(cardclosure)")}
    if "closed_at" not in columns:
        connection.exec_driver_sql("ALTER TABLE cardclosure ADD COLUMN closed_at DATETIME")
    connection.exec_driver_sql(
        "INSERT INTO schema_migration(version, applied_at) VALUES (22, CURRENT_TIMESTAMP)"
    )


def _migrate_23(connection):
    columns = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(cardclosure)")}
    for column in ("replacement_card_last_4", "replacement_bank_key"):
        if column not in columns:
            connection.exec_driver_sql(f"ALTER TABLE cardclosure ADD COLUMN {column} VARCHAR")
    connection.exec_driver_sql(
        "INSERT INTO schema_migration(version, applied_at) VALUES (23, CURRENT_TIMESTAMP)"
    )


def _migrate_24(connection):
    from app.statements.validation import statement_needs_review

    closures = connection.exec_driver_sql(
        "SELECT card_last_4, closed_at, statement_date_at_close FROM cardclosure "
        "WHERE final_statement_expected = 0 AND replacement_card_last_4 IS NULL"
    ).all()
    for card, closed_at, saved_cutoff in closures:
        cutoff = saved_cutoff
        if not cutoff:
            # Tarihsiz eski kapanışlarda eldeki son doğrulanmış dönemden başla.
            candidates = connection.exec_driver_sql(
                "SELECT card_last_4, bank_name, statement_date, due_date, next_statement_date, "
                + (
                    "total_debt"
                    if "total_debt" in _columns(connection, "statement")
                    else "total_debt_kurus"
                )
                + ", extraction_warnings FROM statement WHERE card_last_4 = ? "
                "AND (? IS NULL OR created_at <= ?) ORDER BY statement_date DESC",
                (card, closed_at, closed_at),
            )
            cutoff = next(
                (row.statement_date for row in candidates if not statement_needs_review(row)), None
            )
            candidates.close()
        connection.exec_driver_sql(
            "UPDATE cardclosure SET final_statement_expected = 1, statement_date_at_close = ? "
            "WHERE card_last_4 = ?",
            (cutoff, card),
        )
    connection.exec_driver_sql(
        "INSERT INTO schema_migration(version, applied_at) VALUES (24, CURRENT_TIMESTAMP)"
    )


def _columns(connection, table):
    return {row[1] for row in connection.exec_driver_sql(f"PRAGMA table_info({table})")}


def _convert_statement_debts(sql, cards, defaults):
    from app.statements.banks import bank_key
    from app.statements.money import as_tl, to_kurus
    from app.statements.validation import safe_json_list, statement_deduplication_key

    sql("ALTER TABLE statement ADD COLUMN total_debt_kurus INTEGER")
    rows = sql(
        "SELECT id, bank_name, card_last_4, statement_date, total_debt, extraction_warnings FROM statement ORDER BY id"
    ).all()
    sql("UPDATE statement SET deduplication_key=NULL")
    seen = set()
    for row in rows:
        key = bank_key(row.bank_name)
        warnings = safe_json_list(row.extraction_warnings)
        if key in defaults and row.card_last_4:
            cards[row.card_last_4].add(key)
        elif key not in defaults and not row.bank_name.startswith("HATA -"):
            warnings.append("Banka adı")
        # Kayıpsız dönüştürülemeyen eski tutarda tüm geçişi durdur.
        cents = to_kurus(row.total_debt)
        digest = statement_deduplication_key(
            row.card_last_4, row.bank_name, row.statement_date, as_tl(cents)
        )
        period = (key, row.card_last_4, row.statement_date)
        if digest and period in seen:
            warnings.append("Aynı dönem için birden fazla belge")
            digest = None
        if digest and not warnings:
            seen.add(period)
        if warnings:
            digest = None
        sql(
            "UPDATE statement SET total_debt_kurus=?, deduplication_key=?, extraction_warnings=? WHERE id=?",
            (
                cents,
                digest,
                json.dumps(list(dict.fromkeys(warnings)), ensure_ascii=False) if warnings else None,
                row.id,
            ),
        )
    sql("ALTER TABLE statement DROP COLUMN total_debt")


def _migrate_25(connection):
    from collections import defaultdict

    from app.persistence.bank_catalog import installation_data

    defaults, _ = installation_data()
    from app.statements.banks import bank_key

    sql = connection.exec_driver_sql
    cards = defaultdict(set)
    if "total_debt" in _columns(connection, "statement"):
        _convert_statement_debts(sql, cards, defaults)
    if "bank_key" not in _columns(connection, "cardbankname"):
        sql("ALTER TABLE cardbankname RENAME TO old_cardbankname")
        sql(
            "CREATE TABLE cardbankname (id INTEGER PRIMARY KEY AUTOINCREMENT, bank_key VARCHAR NOT NULL, card_last_4 VARCHAR NOT NULL, bank_name VARCHAR NOT NULL, created_at DATETIME NOT NULL, UNIQUE(bank_key,card_last_4))"
        )
        for row in sql("SELECT * FROM old_cardbankname").all():
            key = bank_key(row.bank_name)
            if key:
                cards[row.card_last_4].add(key)
            sql(
                "INSERT INTO cardbankname VALUES(?,?,?,?,?)",
                (row.id, key, row.card_last_4, row.bank_name, row.created_at),
            )
        sql("DROP TABLE old_cardbankname")
        sql("CREATE INDEX ix_cardbankname_card_last_4 ON cardbankname(card_last_4)")
    if "bank_key" not in _columns(connection, "cardclosure"):
        sql("ALTER TABLE cardclosure RENAME TO old_cardclosure")
        sql(
            "CREATE TABLE cardclosure (bank_key VARCHAR NOT NULL, card_last_4 VARCHAR NOT NULL, final_statement_expected BOOLEAN NOT NULL, statement_date_at_close VARCHAR, closed_at DATETIME, replacement_card_last_4 VARCHAR, replacement_bank_key VARCHAR, PRIMARY KEY(bank_key,card_last_4))"
        )
        for row in sql("SELECT * FROM old_cardclosure").all():
            candidates = cards[row.card_last_4]
            key = (
                bank_key(row.replacement_bank_key)
                if row.replacement_bank_key
                else next(iter(candidates))
                if len(candidates) == 1
                else ""
            )
            if not key:
                import logging

                logging.getLogger(__name__).warning(
                    "Banka kimliği belirsiz kapanış korunarak eşleme dışında bırakıldı."
                )
            sql(
                "INSERT INTO cardclosure VALUES(?,?,?,?,?,?,?)",
                (
                    key,
                    row.card_last_4,
                    row.final_statement_expected,
                    row.statement_date_at_close,
                    row.closed_at,
                    row.replacement_card_last_4,
                    key if row.replacement_card_last_4 else None,
                ),
            )
        sql("DROP TABLE old_cardclosure")
        _migrate_21_triggers(connection)
    sql("INSERT INTO schema_migration(version, applied_at) VALUES (25, CURRENT_TIMESTAMP)")


def _migrate_26(connection):
    sql = connection.exec_driver_sql
    for table, field in (
        ("statement", "source_type"),
        ("statement", "archive_hash"),
        ("statementfileoperation", "archive_hash"),
    ):
        if field not in _columns(connection, table):
            sql(f"ALTER TABLE {table} ADD COLUMN {field} VARCHAR")
    # Sadece eski kayıtlarda dosya adı kaynağı belirler.
    rows = sql("SELECT id, source, mail_uid FROM statement WHERE source_type IS NULL").all()
    for row in rows:
        name = (row.source or "").replace(chr(92), "/").split("/")[-1]
        kind = (
            "manual_pdf"
            if not row.mail_uid
            else ("mail_body" if name.startswith("html_uid_") else "mail_pdf")
        )
        sql("UPDATE statement SET source_type=? WHERE id=?", (kind, row.id))
    sql("INSERT INTO schema_migration(version, applied_at) VALUES (26, CURRENT_TIMESTAMP)")


def _migrate_27(connection):
    from app.statements.validation import safe_json_list

    sql = connection.exec_driver_sql
    if "manual_payment_total_kurus" not in _columns(connection, "statement"):
        sql("ALTER TABLE statement ADD COLUMN manual_payment_total_kurus INTEGER")
    # Önceki şema yalnız son düzeltmeyi tutuyordu. Tarih bilgisi yoktu.
    for row in sql(
        "SELECT id, manual_review_changes FROM statement WHERE manual_review_changes IS NOT NULL"
    ):
        changes = []
        for entry in safe_json_list(row.manual_review_changes):
            if isinstance(entry, str) and ": " in entry and " → " in entry:
                label, _, pair = entry.partition(": ")
                old, _, new = pair.partition(" → ")
                changes.append({"field": label, "old": old, "new": new})
        if changes:
            sql(
                "INSERT INTO statementchange(statement_id, changes) VALUES (?,?)",
                (row.id, json.dumps(changes, ensure_ascii=False)),
            )
    sql("INSERT INTO schema_migration(version, applied_at) VALUES (27, CURRENT_TIMESTAMP)")


@lru_cache(maxsize=1)
def standalone_bank_catalog():
    """Hesapsız PDF denetimi için yalıtılmış, boş bir SQLite kurulumu."""
    from sqlalchemy import create_engine

    from app.persistence.bank_catalog import read_catalog

    engine = create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            sql = connection.exec_driver_sql
            sql("CREATE TABLE schema_migration(version INTEGER PRIMARY KEY, applied_at TEXT)")
            sql("CREATE TABLE appsetting(key TEXT, value TEXT)")
            _upgrade_bank_catalog(connection, set(), fresh=True)
            return read_catalog(connection)
    finally:
        engine.dispose()


def _upgrade_bank_catalog(connection, applied, *, fresh=False):
    if 28 not in applied:
        _migrate_28(connection)
    if 29 not in applied:
        _migrate_29(connection)
    if 30 not in applied:
        _migrate_30(connection, fresh=fresh)
    if 31 not in applied:
        _migrate_31(connection)


def _migrate_28(connection):
    from app.persistence.bank_catalog import import_legacy_catalog

    sql = connection.exec_driver_sql
    sql("""CREATE TABLE banks (
        id INTEGER PRIMARY KEY, bank_key TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
        original_name TEXT NOT NULL, domain TEXT NOT NULL, logo TEXT NOT NULL,
        is_default BOOLEAN NOT NULL, is_active BOOLEAN NOT NULL
    )""")
    sql("""CREATE TABLE bank_identifiers (
        id INTEGER PRIMARY KEY, bank_id INTEGER NOT NULL REFERENCES banks(id) ON DELETE CASCADE,
        kind TEXT NOT NULL CHECK(kind IN ('alias','brand','previous')), value TEXT NOT NULL,
        UNIQUE(bank_id, kind, value)
    )""")
    import_legacy_catalog(connection)
    sql("INSERT INTO schema_migration(version, applied_at) VALUES (28, CURRENT_TIMESTAMP)")


def _migrate_29(connection):
    from app.persistence.bank_catalog import installation_data

    defaults, _ = installation_data()

    sql = connection.exec_driver_sql
    sql("ALTER TABLE bank_identifiers ADD COLUMN is_default BOOLEAN NOT NULL DEFAULT 0")
    # Sadece mevcut satırları işaretle. Elle silinmiş tanımları yeniden oluşturma.
    sql(
        """UPDATE bank_identifiers SET is_default=1
           WHERE bank_id=(SELECT id FROM banks WHERE bank_key=? AND is_default=1)
             AND kind=? AND value=?""",
        [
            (key, kind, value)
            for key, bank in defaults.items()
            for kind, field in (("alias", "aliases"), ("brand", "brands"))
            for value in bank[field]
        ],
    )
    sql("INSERT INTO schema_migration(version, applied_at) VALUES (29, CURRENT_TIMESTAMP)")


def _migrate_30(connection, *, fresh=False):
    import sqlite3

    from app.persistence.bank_catalog import SEEDS, installation_data
    from app.statements.banks import base_key

    sql = connection.exec_driver_sql
    sql("""CREATE TABLE shared_card_brands (name TEXT PRIMARY KEY NOT NULL)""")
    sql("""CREATE TABLE shared_card_brand_aliases (
        brand TEXT NOT NULL REFERENCES shared_card_brands(name) ON DELETE CASCADE,
        value TEXT PRIMARY KEY NOT NULL)""")
    sql("""CREATE TABLE shared_card_history (
        brand TEXT NOT NULL REFERENCES shared_card_brands(name) ON DELETE CASCADE,
        bank_key TEXT NOT NULL REFERENCES banks(bank_key) ON DELETE CASCADE,
        PRIMARY KEY(brand, bank_key))""")
    # executescript önce COMMIT yapar. Her komutu mevcut işlemde ayrı çalıştır.
    pending = ""
    for line in (SEEDS / "shared_card_brands.sql").read_text(encoding="utf8").splitlines(True):
        pending += line
        if sqlite3.complete_statement(pending):
            sql(pending)
            pending = ""
    if pending.strip() or not sql("SELECT 1 FROM shared_card_brands").first():
        raise ValueError("Ortak kart markaları yüklenemedi.")

    sql("""CREATE TABLE bank_identity_history (
        token TEXT PRIMARY KEY NOT NULL, bank_key TEXT NOT NULL)""")
    # Tarihi kimlikler yalnız eski kayıtlar içindir. Yeni belge sözlüğüne ekleme.
    names = (
        []
        if fresh
        else sql("""
        SELECT bank_name FROM statement UNION SELECT bank_name FROM cardbankname
        UNION SELECT bank_key FROM cardbankname UNION SELECT bank_key FROM cardclosure
        UNION SELECT replacement_bank_key FROM cardclosure WHERE replacement_bank_key IS NOT NULL
    """).all()
    )
    if names:
        defaults, old = installation_data()
        prior = {
            base_key(v): key
            for key, row in defaults.items()
            for v in (key, row["name"], *row["aliases"], *row["brands"])
        }
        prior.update(old)
        tokens = {base_key(name) for (name,) in names}
        # Bir eski adın kalıcı kimliği de aynı kayda çözülmeli.
        tokens.update({base_key(prior[token]) for token in tokens if token in prior})
        for token in sorted(tokens):
            if token in prior and token != prior[token]:
                sql("INSERT INTO bank_identity_history VALUES (?, ?)", (token, prior[token]))

    sql("ALTER TABLE bank_identifiers RENAME TO old_bank_identifiers")
    sql("""CREATE TABLE bank_identifiers (
        id INTEGER PRIMARY KEY, bank_id INTEGER NOT NULL REFERENCES banks(id) ON DELETE CASCADE,
        kind TEXT NOT NULL CHECK(kind IN ('identifier','previous')), value TEXT NOT NULL,
        is_default BOOLEAN NOT NULL DEFAULT 0, UNIQUE(bank_id, kind, value))""")
    # Yalnızca birebir tekrarları birleştir. Farklı yazımları ve sabit işaretini koru.
    sql("""INSERT INTO bank_identifiers(id, bank_id, kind, value, is_default)
           SELECT MIN(id), bank_id, CASE WHEN kind='previous' THEN kind ELSE 'identifier' END,
                  value, MAX(is_default)
           FROM old_bank_identifiers GROUP BY bank_id, 3, value""")
    sql("DROP TABLE old_bank_identifiers")
    sql("INSERT INTO schema_migration(version, applied_at) VALUES (30, CURRENT_TIMESTAMP)")


def _migrate_31(connection):
    sql = connection.exec_driver_sql
    sql("ALTER TABLE banks ADD COLUMN revision TEXT NOT NULL DEFAULT ''")
    sql("UPDATE banks SET revision=lower(hex(randomblob(16)))")
    sql("INSERT INTO schema_migration(version, applied_at) VALUES (31, CURRENT_TIMESTAMP)")


def _migrate_32(connection):
    sql = connection.exec_driver_sql
    if "event_code" not in {row[1] for row in sql("PRAGMA table_info(activitylog)")}:
        sql("ALTER TABLE activitylog ADD COLUMN event_code VARCHAR")
    sql("CREATE INDEX IF NOT EXISTS ix_activitylog_code_time ON activitylog(event_code,created_at)")
    sql("INSERT INTO schema_migration(version, applied_at) VALUES (32,CURRENT_TIMESTAMP)")


def _migrate_33(connection):
    sql = connection.exec_driver_sql
    existing = {row[1] for row in sql("PRAGMA table_info(authsession)")}
    for field in ("public_id", "client_ip", "device"):
        if field not in existing:
            sql(f"ALTER TABLE authsession ADD COLUMN {field} VARCHAR")
    sql("UPDATE authsession SET public_id=lower(hex(randomblob(16))) WHERE public_id IS NULL")
    sql("CREATE UNIQUE INDEX IF NOT EXISTS ix_authsession_public_id ON authsession(public_id)")
    if "device" not in {row[1] for row in sql("PRAGMA table_info(activitylog)")}:
        sql("ALTER TABLE activitylog ADD COLUMN device VARCHAR")
    sql("INSERT INTO schema_migration(version, applied_at) VALUES (33,CURRENT_TIMESTAMP)")


def _migrate_34(connection):
    # Hesap anahtarı gerektiren veri aktarımı hesap dizini hazırlandıktan sonra yapılır.
    connection.exec_driver_sql("""CREATE TABLE IF NOT EXISTS cardowner (
        bank_key VARCHAR NOT NULL, card_last_4 VARCHAR NOT NULL,
        owner_name_encrypted VARCHAR NOT NULL, PRIMARY KEY (bank_key, card_last_4))""")
    connection.exec_driver_sql(
        "INSERT INTO schema_migration(version, applied_at) VALUES (34,CURRENT_TIMESTAMP)"
    )


def _migrate_35(connection):
    sql = connection.exec_driver_sql
    if "deletion_pending" not in {row[1] for row in sql("PRAGMA table_info(appuser)")}:
        sql("ALTER TABLE appuser ADD COLUMN deletion_pending BOOLEAN NOT NULL DEFAULT 0")
    sql("INSERT INTO schema_migration(version, applied_at) VALUES (35,CURRENT_TIMESTAMP)")
