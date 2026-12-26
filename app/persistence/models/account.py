from datetime import datetime
from uuid import uuid4

from sqlmodel import Field, SQLModel

from app.persistence.models.common import utcnow


class AppUser(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    username: str = Field(index=True)
    password_hash: str
    session_version: int = Field(default=0)
    role: str = Field(default="user")
    active: bool = Field(default=True)
    deletion_pending: bool = Field(default=False)
    disabled_features: str = Field(default="[]")


class DeletedAccount(SQLModel, table=True):
    # Arşiv veritabanı numarayla, PDF dizini kullanıcı adıyla eşleşir.
    id: int = Field(primary_key=True)
    username: str = Field(unique=True)


class AppSetting(SQLModel, table=True):
    key: str = Field(primary_key=True)
    value: str
    updated_at: datetime = Field(default_factory=utcnow)


class AccountIntegration(SQLModel, table=True):
    user_id: int = Field(primary_key=True, foreign_key="appuser.id")
    encrypted_settings: str


class NotificationRead(SQLModel, table=True):
    notification_key: str = Field(primary_key=True)
    read_at: datetime = Field(default_factory=utcnow)


class DelayedMailIgnore(SQLModel, table=True):
    notification_key: str = Field(primary_key=True)
    created_at: datetime = Field(default_factory=utcnow)


class ActivityLog(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    device: str | None = None
    action: str = Field(index=True)
    event_code: str | None = None
    details: str
    username: str | None = None
    client_ip: str | None = None
    created_at: datetime = Field(default_factory=utcnow, index=True)


class LoginAttempt(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    client_ip: str = Field(index=True)
    attempted_at: datetime = Field(default_factory=utcnow, index=True)
    account_key: str | None = Field(default=None, index=True)


class AuthSession(SQLModel, table=True):
    token_hash: str = Field(primary_key=True)
    public_id: str = Field(default_factory=lambda: uuid4().hex)
    client_ip: str | None = None
    device: str | None = None
    user_id: int = Field(foreign_key="appuser.id", index=True, ondelete="CASCADE")
    session_version: int
    last_activity: float
    expires_at: float = Field(index=True)
    remember: bool = False
