"""Pydantic-схеми для журналу аудиту, резервного копіювання, експорту/імпорту, GDPR та сертифікатів."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.core.types import UUID7


class AuditLogRead(BaseModel):
    """Схема запису журналу аудиту."""

    id: UUID7
    user_id: UUID7 | None = None
    action: str
    entity_type: str
    entity_id: str | None = None
    ip_address: str | None = None
    details: dict[str, Any] | None = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class SystemBackupRead(BaseModel):
    """Схема інформації про резервну копію бази даних."""

    id: UUID7
    created_by_id: UUID7 | None = None
    filename: str
    file_size_bytes: int
    checksum_sha256: str
    status: str
    verified_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class BackupRestoreRequest(BaseModel):
    """Параметри відновлення бази даних із резервної копії."""

    dry_run: bool = Field(
        default=True,
        description="Якщо True — виконується лише перевірка готовності до відновлення без змін у БД",
    )


class BackupRestoreResponse(BaseModel):
    """Результат перевірки або виконання відновлення з резервної копії."""

    backup_id: UUID7
    filename: str
    dry_run: bool
    checksum_verified: bool
    table_row_counts: dict[str, int]
    restored_records: dict[str, int]
    restored_at: datetime


class SystemExportBundle(BaseModel):
    """Схема повного експорту конфігурацій користувача з контрольною сумою цілісності."""

    exported_at: datetime
    user_id: UUID7
    tariffs: list[dict[str, Any]]
    power_lines: list[dict[str, Any]]
    budgets: list[dict[str, Any]]
    checksum_sha256: str


class SystemImportRequest(BaseModel):
    """Схема імпорту налаштувань із обов'язковою перевіркою цілісності SHA-256."""

    tariffs: list[dict[str, Any]] = []
    power_lines: list[dict[str, Any]] = []
    budgets: list[dict[str, Any]] = []
    checksum_sha256: str = Field(
        min_length=64,
        max_length=64,
        description="Обов'язкова контрольна сума SHA-256 для верифікації цілісності пакета",
    )


class SystemImportResponse(BaseModel):
    """Підсумок імпорту конфігурацій користувача."""

    imported_tariffs: int
    imported_budgets: int
    skipped_budgets: int
    integrity_verified: bool


class GdprExportBundle(BaseModel):
    """Повний експорт персональних даних користувача відповідно до ст. 20 GDPR."""

    exported_at: datetime
    standard: str = "GDPR Art. 20 (Right to Data Portability)"
    profile: dict[str, Any]
    tariffs: list[dict[str, Any]]
    power_lines: list[dict[str, Any]]
    budgets: list[dict[str, Any]]
    anomalies_count: int
    notifications_count: int
    checksum_sha256: str


class SystemStatsRead(BaseModel):
    """Агрегована системна статистика для панелі адміністратора."""

    generated_at: datetime
    total_users: int
    active_users: int
    pro_users: int
    total_power_lines: int
    active_power_lines: int
    total_telemetry_readings: int
    total_anomalies: int
    total_budgets: int
    total_notifications: int
    total_backups: int
    total_audit_logs: int


class CertificateInfoRead(BaseModel):
    """Метадані TLS/SSL-сертифіката з директорії certs/."""

    filename: str
    subject: str
    issuer: str
    not_valid_before: datetime
    not_valid_after: datetime
    days_remaining: int
    is_expired: bool
    fingerprint_sha256: str


class CertificateGenerateRequest(BaseModel):
    """Параметри генерації локального самопідписаного TLS-сертифіката."""

    common_name: str = Field(
        default="energymon.localhost", min_length=3, max_length=120
    )
    valid_days: int = Field(default=365, ge=1, le=825)
