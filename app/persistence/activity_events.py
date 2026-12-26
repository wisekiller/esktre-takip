"""İşlem kodları sabittir. Başlık ve ayrıntılar yalnız görüntüleme içindir."""

import re

from app.statements.validation import bank_name_is_unknown, format_period

CATEGORIES = {
    "all": "Tüm işlemler",
    "login": "Giriş",
    "telegram": "Telegram",
    "mail": "Mail",
    "statement": "Ekstre",
    "card": "Kartlar",
    "system": "Bildirimler",
    "settings": "Ayarlar",
    "users": "Kullanıcılar",
}
LEGACY = {
    "login": ("Giriş", "Başarısız giriş", "Çıkış", "Şifre"),
    "telegram": ("Telegram", "Başarısız Telegram"),
    "mail": ("Mail",),
    "statement": ("Ekstre", "PDF", "Ödeme", "Yükleme"),
    "card": ("Kart takibi", "Kart-banka", "Ekstre takibi"),
    "system": ("Bildirim",),
    "settings": (
        "Hesap ayarları",
        "Parametre ayarları",
        "Çalışma tercihleri",
        "Entegrasyon ayarları",
    ),
    "users": ("Kullanıcı",),
}
EVENTS = {
    "login.ok": ("login", "Giriş yapıldı"),
    "login.failed": ("login", "Başarısız giriş"),
    "login.revoked": ("login", "Diğer oturumlar yönetildi"),
    "login.logout": ("login", "Çıkış yapıldı"),
    "password.rejected": ("login", "Şifre değişikliği reddedildi"),
    "password.saved": ("login", "Şifre değiştirildi"),
    "tg.retry": ("telegram", "Telegram bildirimleri yeniden kuyruğa alındı"),
    "tg.confirm": ("telegram", "Telegram teslimi doğrulandı"),
    "tg.cleared": ("telegram", "Başarısız Telegram bildirimleri silindi"),
    "tg.deleted": ("telegram", "Telegram mesajları silindi"),
    "tg.delete_failed": ("telegram", "Telegram mesajı silinemedi"),
    "tg.message": ("telegram", "Telegram mesajı gönderildi"),
    "tg.file": ("telegram", "Telegram dosyası gönderildi"),
    "tg.received": ("telegram", "Telegram mesajı alındı"),
    "tg.sent": ("telegram", "Telegram bildirimi gönderildi"),
    "tg.failed": ("telegram", "Telegram bildirimi gönderilemedi"),
    "mail.queued": ("mail", "Mail taraması kuyruğa alındı"),
    "mail.done": ("mail", "Mail taraması tamamlandı"),
    "mail.partial": ("mail", "Mail taraması kısmen tamamlandı"),
    "mail.failed": ("mail", "Mail taraması başarısız oldu"),
    "statement.created": ("statement", "Ekstre oluşturuldu"),
    "statement.review": ("statement", "Ekstre kontrol edildi"),
    "statement.edit": ("statement", "Ekstre düzenlendi"),
    "statement.corrected": ("statement", "Ekstre alanları doğrulandı"),
    "statement.deleted": ("statement", "Ekstre silindi"),
    "statement.bulk": ("statement", "Ekstreler silindi"),
    "payment.changed": ("statement", "Ödeme durumu değiştirildi"),
    "pdf.upload": ("statement", "PDF yükleme kuyruğuna alındı"),
    "pdf.retry": ("statement", "PDF yeniden kuyruğa alındı"),
    "pdf.view": ("statement", "PDF görüntülendi"),
    "pdf.download": ("statement", "PDF indirildi"),
    "pdf.failed": ("statement", "PDF işlenemedi"),
    "pdf.cleanup": ("statement", "PDF temizliği başarısız"),
    "card.open": ("card", "Kart takibi yeniden açıldı"),
    "card.close": ("card", "Kart takibi kapatıldı"),
    "card.transfer": ("card", "Kart takibi aktarıldı"),
    "card.owner": ("card", "Kart sahibi güncellendi"),
    "card.mapping": ("card", "Kart-banka eşlemesi silindi"),
    "notice.read": ("system", "Bildirimler okundu"),
    "settings.account": ("settings", "Hesap ayarları güncellendi"),
    "settings.parameters": ("settings", "Çalışma tercihleri güncellendi"),
    "settings.integrations": ("settings", "Entegrasyon ayarları güncellendi"),
    "user.deleted": ("users", "Kullanıcı silindi"),
    "user.created": ("users", "Kullanıcı oluşturuldu"),
    "user.status": ("users", "Kullanıcı durumu güncellendi"),
    "user.permissions": ("users", "Kullanıcı izinleri güncellendi"),
}


def summary(*parts):
    values = [" ".join(str(p).split()) for p in parts if p]
    if len(values) > 3:
        values = [*values[:2], f"+{len(values) - 2} diğer"]
    text = " · ".join(values)
    if len(text) > 110:
        text = text[:109].rpartition(" ")[0].rstrip(" ·") + "…"
    return text or "—"


def changes(labels):
    return ", ".join(labels[:2]) + (f" +{len(labels) - 2}" if len(labels) > 2 else "")


def bank_label(name):
    return "" if bank_name_is_unknown(name) else name.partition(" (*")[0].strip()


def deletion_detail(rows):
    if len(rows) == 1:
        return statement_detail(rows[0])
    banks = {bank_label(row.bank_name).casefold() for row in rows}
    return summary(f"{len(rows)} ekstre", f"{len(banks)} banka" if "" not in banks else None)


def statement_detail(row, extra=None):
    bank = bank_label(row.bank_name)
    date = row.statement_date or ""
    period = (
        format_period(date) if re.fullmatch(r"[0-9]{4}-(0[1-9]|1[012])-[0-9]{2}", date) else None
    )
    card = row.card_last_4 or ""
    target = extra or (f"•••• {card}" if re.fullmatch(r"[0-9]{4}", card) else None)
    if not (period and bank):
        return summary(f"Ekstre #{row.id}", bank or period, target)
    return summary(bank, period, target)


def file_detail(kind, size):
    label = f"{size / 1048576:.2f} MB" if size >= 1048576 else f"{max(1, round(size / 1024))} KB"
    return summary(kind, label.replace(".", ","))


def notification_type(key):
    return {
        "due-reminders": "Ödeme hatırlatması",
        "delayed-mail-daily": "Geciken ekstre",
        "mail-scan-error": "Mail tarama hatası",
        "statement": "Ekstre bildirimi",
    }.get(key.partition(":")[0], "Otomatik bildirim")


SETTINGS_LABELS = {
    "telegram_notifications_enabled": "Telegram bildirimleri",
    "telegram_chat_enabled": "Sohbet balonu",
    "telegram_reminder_days": "Hatırlatma günleri",
    "mail_scan_time": "Mail tarama saati",
    "due_reminder_time": "Ödeme hatırlatma saati",
    "delayed_mail_notification_time": "Geciken ekstre saati",
    "pdf_max_pages": "PDF sayfa sınırı",
    "mail_enabled": "Gmail entegrasyonu",
    "email_user": "Mail hesabı",
    "email_password": "Mail parolası",
    "mail_folder": "Mail klasörü",
    "gemini_api_key": "Gemini anahtarı",
    "telegram_enabled": "Telegram entegrasyonu",
    "telegram_bot_token": "Telegram botu",
    "telegram_chat_id": "Telegram sohbeti",
    "app_name": "Panel adı",
}


def setting_detail(before, after):
    keys = [key for key in after if before.get(key) != after[key] and key in SETTINGS_LABELS]
    if not keys:
        return ""
    key = keys[0]
    if len(keys) == 1:
        label = SETTINGS_LABELS[key]
        old, new = before.get(key), after[key]
        if type(old) is bool and type(new) is bool:
            return summary(label, "Açık → Kapalı" if old else "Kapalı → Açık")
        if key == "pdf_max_pages" or (
            key.endswith("_time") and all(re.fullmatch(r"\d\d:\d\d", str(v)) for v in (old, new))
        ):
            return summary(label, f"{old} → {new}")
    return changes([SETTINGS_LABELS[key] for key in keys])
