"""Сервіс системного адміністрування: резервне копіювання, відновлення, звіти CSV, GDPR, сертифікати та аудит."""

import csv
import hashlib
import io
import json
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import ROOT_DIR, settings
from app.core.exceptions import (
    BadRequestException,
    ForbiddenException,
    NotFoundException,
)
from app.core.i18n import convert_energy, convert_power, format_datetime_localized
from app.modules.admin.models import AuditLog, SystemBackup
from app.modules.admin.repository import AuditLogRepository, SystemBackupRepository
from app.modules.admin.schemas import (
    BackupRestoreResponse,
    CertificateGenerateRequest,
    CertificateInfoRead,
    GdprExportBundle,
    SystemExportBundle,
    SystemImportRequest,
    SystemImportResponse,
    SystemStatsRead,
)
from app.modules.anomalies.models import AnomalyEvent
from app.modules.budgets.models import Budget
from app.modules.budgets.repository import BudgetRepository
from app.modules.lines.models import PowerLine
from app.modules.lines.repository import PowerLineRepository
from app.modules.notifications.models import Notification
from app.modules.tariffs.models import Tariff
from app.modules.tariffs.repository import TariffRepository
from app.modules.telemetry.models import LoadProfile, TelemetryReading
from app.modules.telemetry.repository import TelemetryRepository
from app.modules.users.enums import (
    MeasurementSystem,
    SubscriptionTier,
    UserRole,
    UserStatus,
)
from app.modules.users.models import User

BACKUP_SNAPSHOT_FORMAT = "energymon_logical_snapshot_v2"
DEFAULT_CERTS_DIR = ROOT_DIR / "certs"


class AdminService:
    """Сервіс адміністрування, резервного копіювання, верифікації цілісності, GDPR та сертифікатів."""

    def __init__(
        self,
        session: AsyncSession,
        audit_repo: AuditLogRepository,
        backup_repo: SystemBackupRepository,
        tariff_repo: TariffRepository,
        line_repo: PowerLineRepository,
        budget_repo: BudgetRepository,
        telemetry_repo: TelemetryRepository | None = None,
    ) -> None:
        self.session = session
        self.audit_repo = audit_repo
        self.backup_repo = backup_repo
        self.tariff_repo = tariff_repo
        self.line_repo = line_repo
        self.budget_repo = budget_repo
        self.telemetry_repo = telemetry_repo

    @staticmethod
    def _serialize_value(value: Any) -> Any:
        """Серіалізує UUID, datetime, time, Decimal та Enum у JSON-сумісний формат."""
        if isinstance(value, uuid.UUID):
            return str(value)
        if isinstance(value, (datetime, time)):
            return value.isoformat()
        if isinstance(value, Decimal):
            return str(value)
        return value

    @classmethod
    def _serialize_row(
        cls, model_obj: Any, exclude: set[str] | None = None
    ) -> dict[str, Any]:
        """Перетворює ORM-об'єкт у словник усіх колонок (із виключенням секретних полів)."""
        excluded = exclude or set()
        return {
            col.name: cls._serialize_value(getattr(model_obj, col.name))
            for col in model_obj.__table__.columns
            if col.name not in excluded
        }

    async def record_audit(
        self,
        user_id: uuid.UUID | None,
        action: str,
        entity_type: str,
        entity_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> AuditLog:
        """Записує подію до журналу аудиту."""
        return await self.audit_repo.create(
            user_id=user_id,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            details=details,
        )

    async def list_audit_logs(
        self,
        skip: int = 0,
        limit: int = 100,
        action: str | None = None,
        entity_type: str | None = None,
        user_id: uuid.UUID | None = None,
    ) -> Sequence[AuditLog]:
        """Повертає записи журналу аудиту з опціональною фільтрацією."""
        return await self.audit_repo.get_recent(
            skip=skip,
            limit=limit,
            action=action,
            entity_type=entity_type,
            user_id=user_id,
        )

    async def create_backup(self, admin_user_id: uuid.UUID) -> SystemBackup:
        """Створює повний логічний знімок таблиць БД із обчисленням контрольної суми SHA-256."""
        backup_dir = Path(settings.BACKUP_DIR)
        backup_dir.mkdir(parents=True, exist_ok=True)

        now = datetime.now(UTC)
        filename = f"energymon_backup_{now.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}.dump.json"
        file_path = backup_dir / filename

        # Збираємо повні дані основних таблиць системи для можливості відновлення навіть із порожньої БД
        users = (await self.session.execute(select(User))).scalars().all()
        tariffs = (await self.session.execute(select(Tariff))).scalars().all()
        lines = (await self.session.execute(select(PowerLine))).scalars().all()
        budgets = (await self.session.execute(select(Budget))).scalars().all()
        readings = (
            (await self.session.execute(select(TelemetryReading))).scalars().all()
        )
        anomalies = (await self.session.execute(select(AnomalyEvent))).scalars().all()
        profiles = (await self.session.execute(select(LoadProfile))).scalars().all()
        notifications = (
            (await self.session.execute(select(Notification))).scalars().all()
        )

        tables_payload: dict[str, list[dict[str, Any]]] = {
            "users": [self._serialize_row(u) for u in users],
            "tariffs": [self._serialize_row(t) for t in tariffs],
            "power_lines": [self._serialize_row(ln) for ln in lines],
            "budgets": [self._serialize_row(b) for b in budgets],
            "telemetry_readings": [self._serialize_row(r) for r in readings],
            "anomaly_events": [self._serialize_row(a) for a in anomalies],
            "load_profiles": [self._serialize_row(p) for p in profiles],
            "notifications": [self._serialize_row(n) for n in notifications],
        }
        row_counts = {name: len(rows) for name, rows in tables_payload.items()}

        snapshot_payload = {
            "project": settings.PROJECT_NAME,
            "format": BACKUP_SNAPSHOT_FORMAT,
            "created_at": now.isoformat(),
            "created_by": str(admin_user_id),
            "database": settings.POSTGRES_DB,
            "row_counts": row_counts,
            "tables": tables_payload,
        }
        raw_bytes = json.dumps(snapshot_payload, indent=2, ensure_ascii=False).encode(
            "utf-8"
        )
        file_path.write_bytes(raw_bytes)
        checksum = hashlib.sha256(raw_bytes).hexdigest()

        backup = await self.backup_repo.create(
            created_by_id=admin_user_id,
            filename=filename,
            file_size_bytes=len(raw_bytes),
            checksum_sha256=checksum,
            status="COMPLETED",
        )
        await self.record_audit(
            user_id=admin_user_id,
            action="CREATE_BACKUP",
            entity_type="SystemBackup",
            entity_id=str(backup.id),
            details={
                "filename": filename,
                "checksum_sha256": checksum,
                "row_counts": row_counts,
            },
        )
        return backup

    async def list_backups(
        self, skip: int = 0, limit: int = 100
    ) -> Sequence[SystemBackup]:
        """Повертає список створених резервних копій."""
        return await self.backup_repo.get_recent(skip=skip, limit=limit)

    @staticmethod
    def parse_and_validate_backup_file(
        file_path: Path, expected_sha256: str | None = None
    ) -> tuple[dict[str, Any], str]:
        """Читає JSON-файл резервної копії з диска, звіряє SHA-256 (якщо передано) та структуру таблиць."""
        if not file_path.exists():
            raise BadRequestException(
                f"Backup file '{file_path.name}' is missing on disk"
            )

        raw_bytes = file_path.read_bytes()
        actual_hash = hashlib.sha256(raw_bytes).hexdigest()
        if expected_sha256 is not None and actual_hash != expected_sha256:
            raise BadRequestException("Backup integrity check failed: SHA-256 mismatch")

        try:
            payload = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise BadRequestException(f"Corrupted backup JSON payload: {exc}") from exc

        tables = payload.get("tables")
        row_counts = payload.get("row_counts")
        if not isinstance(tables, dict) or not isinstance(row_counts, dict):
            raise BadRequestException(
                "Backup snapshot is missing required table blocks"
            )

        for table_name, expected_count in row_counts.items():
            actual_rows = tables.get(table_name)
            if not isinstance(actual_rows, list) or len(actual_rows) != expected_count:
                raise BadRequestException(
                    f"Backup row count mismatch for table '{table_name}'"
                )

        return payload, actual_hash

    async def _load_and_validate_backup(self, backup: SystemBackup) -> dict[str, Any]:
        """Читає файл резервної копії, звіряє SHA-256 та структурну цілісність таблиць."""
        file_path = Path(settings.BACKUP_DIR) / backup.filename
        try:
            payload, _ = self.parse_and_validate_backup_file(
                file_path, expected_sha256=backup.checksum_sha256
            )
        except BadRequestException:
            await self.backup_repo.update(backup, status="FAILED")
            raise
        return payload

    async def verify_backup_integrity(
        self, backup_id: uuid.UUID, admin_user_id: uuid.UUID
    ) -> SystemBackup:
        """Перевіряє цілісність файлу резервної копії за SHA-256 та структурою даних."""
        backup = await self.backup_repo.get_by_id(backup_id)
        if not backup:
            raise NotFoundException("Backup record not found")

        payload = await self._load_and_validate_backup(backup)
        now = datetime.now(UTC)
        updated = await self.backup_repo.update(
            backup, status="VERIFIED", verified_at=now
        )
        await self.record_audit(
            user_id=admin_user_id,
            action="VERIFY_BACKUP_RESTORE",
            entity_type="SystemBackup",
            entity_id=str(backup.id),
            details={
                "status": "VERIFIED",
                "verified_at": now.isoformat(),
                "row_counts": payload.get("row_counts", {}),
            },
        )
        return updated

    async def restore_from_payload(
        self, payload: dict[str, Any], dry_run: bool = False
    ) -> dict[str, int]:
        """Виконує повний транзакційний upsert усіх 8 таблиць із валідованого знімка (працює і на порожній БД)."""
        tables: dict[str, list[dict[str, Any]]] = payload["tables"]
        restored: dict[str, int] = {
            "users": 0,
            "tariffs": 0,
            "power_lines": 0,
            "budgets": 0,
            "telemetry_readings": 0,
            "anomaly_events": 0,
            "load_profiles": 0,
            "notifications": 0,
        }

        if not dry_run:
            # 0. Користувачі (дозволяє повне відновлення навіть із порожньої БД)
            for item in tables.get("users", []):
                user_id = uuid.UUID(item["id"])
                existing_u = await self.session.get(User, user_id)
                user_status = UserStatus(item.get("status", UserStatus.ACTIVE.value))
                user_role = UserRole(item.get("role", UserRole.USER.value))
                user_tier = SubscriptionTier(
                    item.get("subscription_tier", SubscriptionTier.FREE.value)
                )
                user_ms = MeasurementSystem(
                    item.get("measurement_system", MeasurementSystem.METRIC.value)
                )
                if existing_u is None:
                    self.session.add(
                        User(
                            id=user_id,
                            email=str(item["email"]),
                            hashed_password=item.get("hashed_password"),
                            first_name=item.get("first_name"),
                            last_name=item.get("last_name"),
                            status=user_status,
                            role=user_role,
                            subscription_tier=user_tier,
                            locale=str(item.get("locale", "uk")),
                            timezone=str(item.get("timezone", "Europe/Kyiv")),
                            measurement_system=user_ms,
                            is_verified=bool(item.get("is_verified", False)),
                            is_superuser=bool(item.get("is_superuser", False)),
                            is_deleted=bool(item.get("is_deleted", False)),
                        )
                    )
                else:
                    existing_u.email = str(item["email"])
                    if "hashed_password" in item:
                        existing_u.hashed_password = item.get("hashed_password")
                    existing_u.first_name = item.get("first_name")
                    existing_u.last_name = item.get("last_name")
                    existing_u.status = user_status
                    existing_u.role = user_role
                    existing_u.subscription_tier = user_tier
                    existing_u.locale = str(item.get("locale", "uk"))
                    existing_u.timezone = str(item.get("timezone", "Europe/Kyiv"))
                    existing_u.measurement_system = user_ms
                    existing_u.is_verified = bool(item.get("is_verified", False))
                    existing_u.is_superuser = bool(item.get("is_superuser", False))
                    existing_u.is_deleted = bool(item.get("is_deleted", False))
                restored["users"] += 1
            await self.session.flush()

            # 1. Тарифи (вставка видалених або оновлення змінених полів)
            for item in tables.get("tariffs", []):
                tariff_id = uuid.UUID(item["id"])
                user_id = uuid.UUID(item["user_id"])
                if await self.session.get(User, user_id) is None:
                    continue
                tariff_fields: dict[str, Any] = {
                    "name": str(item["name"]),
                    "currency": str(item.get("currency", "UAH")),
                    "day_rate_per_kwh": Decimal(str(item["day_rate_per_kwh"])),
                    "night_multiplier": Decimal(str(item["night_multiplier"])),
                    "night_start_time": time.fromisoformat(item["night_start_time"]),
                    "night_end_time": time.fromisoformat(item["night_end_time"]),
                    "is_two_zone": bool(item.get("is_two_zone", True)),
                    "is_default": bool(item.get("is_default", False)),
                }
                existing_t = await self.tariff_repo.get_by_id(tariff_id)
                if existing_t is None:
                    await self.tariff_repo.create(
                        id=tariff_id, user_id=user_id, **tariff_fields
                    )
                else:
                    await self.tariff_repo.update(existing_t, **tariff_fields)
                restored["tariffs"] += 1

            # 2. Лінії живлення (відновлення з оригінальним SHA-256 хешем токена ESP32)
            for item in tables.get("power_lines", []):
                line_id = uuid.UUID(item["id"])
                user_id = uuid.UUID(item["user_id"])
                if await self.session.get(User, user_id) is None:
                    continue
                tariff_id_val = (
                    uuid.UUID(item["tariff_id"]) if item.get("tariff_id") else None
                )
                line_fields: dict[str, Any] = {
                    "tariff_id": tariff_id_val,
                    "name": str(item["name"]),
                    "description": item.get("description"),
                    "device_uid": str(item["device_uid"]),
                    "nominal_voltage": Decimal(str(item["nominal_voltage"])),
                    "max_current_limit": Decimal(str(item["max_current_limit"])),
                    "spike_threshold_watts": Decimal(
                        str(item["spike_threshold_watts"])
                    ),
                    "sampling_interval_sec": int(item["sampling_interval_sec"]),
                    "is_active": bool(item.get("is_active", True)),
                    "last_seen_at": (
                        datetime.fromisoformat(item["last_seen_at"])
                        if item.get("last_seen_at")
                        else None
                    ),
                }
                backup_token_hash = item.get("device_token_hash")
                existing_ln = await self.line_repo.get_by_id(line_id)
                if existing_ln is None:
                    restored_hash = (
                        str(backup_token_hash)
                        if backup_token_hash
                        else hashlib.sha256(
                            f"restored:{line_id}:{item['device_uid']}".encode()
                        ).hexdigest()
                    )
                    await self.line_repo.create(
                        id=line_id,
                        user_id=user_id,
                        device_token_hash=restored_hash,
                        **line_fields,
                    )
                else:
                    if backup_token_hash:
                        line_fields["device_token_hash"] = str(backup_token_hash)
                    await self.line_repo.update(
                        existing_ln, exclude_none=False, **line_fields
                    )
                restored["power_lines"] += 1

            # 3. Місячні бюджети
            for item in tables.get("budgets", []):
                budget_id = uuid.UUID(item["id"])
                line_id = uuid.UUID(item["power_line_id"])
                if await self.line_repo.get_by_id(line_id) is None:
                    continue
                budget_fields: dict[str, Any] = {
                    "year": int(item["year"]),
                    "month": int(item["month"]),
                    "limit_amount": Decimal(str(item["limit_amount"])),
                    "warn_threshold_pct": Decimal(
                        str(item.get("warn_threshold_pct", "80.00"))
                    ),
                    "consumed_kwh": Decimal(str(item.get("consumed_kwh", "0.0000"))),
                    "accumulated_cost": Decimal(
                        str(item.get("accumulated_cost", "0.00"))
                    ),
                    "forecasted_cost": Decimal(
                        str(item.get("forecasted_cost", "0.00"))
                    ),
                    "warn_notified": bool(item.get("warn_notified", False)),
                    "limit_notified": bool(item.get("limit_notified", False)),
                }
                existing_b = await self.budget_repo.get_by_id(budget_id)
                if existing_b is None:
                    await self.budget_repo.create(
                        id=budget_id, power_line_id=line_id, **budget_fields
                    )
                else:
                    await self.budget_repo.update(existing_b, **budget_fields)
                restored["budgets"] += 1

            # 4. Часові ряди телеметрії (повний upsert усіх полів)
            for item in tables.get("telemetry_readings", []):
                reading_id = uuid.UUID(item["id"])
                line_id = uuid.UUID(item["power_line_id"])
                if await self.line_repo.get_by_id(line_id) is None:
                    continue
                existing_r = await self.session.get(TelemetryReading, reading_id)
                recorded_at = datetime.fromisoformat(item["recorded_at"])
                voltage_rms = Decimal(str(item["voltage_rms"]))
                current_rms = Decimal(str(item["current_rms"]))
                active_power = Decimal(str(item["active_power"]))
                power_factor = Decimal(str(item["power_factor"]))
                energy_delta_kwh = Decimal(str(item["energy_delta_kwh"]))
                tariff_zone = str(item["tariff_zone"])
                cost_delta = Decimal(str(item["cost_delta"]))
                is_buffered = bool(item.get("is_buffered", False))
                is_interpolated = bool(item.get("is_interpolated", False))
                if existing_r is None:
                    self.session.add(
                        TelemetryReading(
                            id=reading_id,
                            power_line_id=line_id,
                            recorded_at=recorded_at,
                            voltage_rms=voltage_rms,
                            current_rms=current_rms,
                            active_power=active_power,
                            power_factor=power_factor,
                            energy_delta_kwh=energy_delta_kwh,
                            tariff_zone=tariff_zone,
                            cost_delta=cost_delta,
                            is_buffered=is_buffered,
                            is_interpolated=is_interpolated,
                        )
                    )
                else:
                    existing_r.power_line_id = line_id
                    existing_r.recorded_at = recorded_at
                    existing_r.voltage_rms = voltage_rms
                    existing_r.current_rms = current_rms
                    existing_r.active_power = active_power
                    existing_r.power_factor = power_factor
                    existing_r.energy_delta_kwh = energy_delta_kwh
                    existing_r.tariff_zone = tariff_zone
                    existing_r.cost_delta = cost_delta
                    existing_r.is_buffered = is_buffered
                    existing_r.is_interpolated = is_interpolated
                restored["telemetry_readings"] += 1

            # 5. Аномальні події (повний upsert усіх полів)
            for item in tables.get("anomaly_events", []):
                anom_id = uuid.UUID(item["id"])
                line_id = uuid.UUID(item["power_line_id"])
                if await self.line_repo.get_by_id(line_id) is None:
                    continue
                existing_a = await self.session.get(AnomalyEvent, anom_id)
                detected_at = datetime.fromisoformat(item["detected_at"])
                delta_w = Decimal(str(item["delta_power_watts"]))
                peak_w = Decimal(str(item["peak_power_watts"]))
                if existing_a is None:
                    self.session.add(
                        AnomalyEvent(
                            id=anom_id,
                            power_line_id=line_id,
                            detected_at=detected_at,
                            anomaly_type=item["anomaly_type"],
                            delta_power_watts=delta_w,
                            peak_power_watts=peak_w,
                            user_appliance_label=item.get("user_appliance_label"),
                            llm_explanation=item.get("llm_explanation"),
                            is_acknowledged=bool(item.get("is_acknowledged", False)),
                        )
                    )
                else:
                    existing_a.power_line_id = line_id
                    existing_a.detected_at = detected_at
                    existing_a.anomaly_type = item["anomaly_type"]
                    existing_a.delta_power_watts = delta_w
                    existing_a.peak_power_watts = peak_w
                    existing_a.user_appliance_label = item.get("user_appliance_label")
                    existing_a.llm_explanation = item.get("llm_explanation")
                    existing_a.is_acknowledged = bool(
                        item.get("is_acknowledged", False)
                    )
                restored["anomaly_events"] += 1

            # 6. Профілі навантаження (повний upsert усіх полів)
            for item in tables.get("load_profiles", []):
                profile_id = uuid.UUID(item["id"])
                line_id = uuid.UUID(item["power_line_id"])
                if await self.line_repo.get_by_id(line_id) is None:
                    continue
                existing_p = await self.session.get(LoadProfile, profile_id)
                if existing_p is None:
                    self.session.add(
                        LoadProfile(
                            id=profile_id,
                            power_line_id=line_id,
                            name=str(item["name"]),
                            description=item.get("description"),
                            readings_payload=item.get("readings_payload", []),
                        )
                    )
                else:
                    existing_p.power_line_id = line_id
                    existing_p.name = str(item["name"])
                    existing_p.description = item.get("description")
                    existing_p.readings_payload = item.get("readings_payload", [])
                restored["load_profiles"] += 1

            # 7. Сповіщення (повний upsert усіх полів)
            for item in tables.get("notifications", []):
                notif_id = uuid.UUID(item["id"])
                user_id = uuid.UUID(item["user_id"])
                if await self.session.get(User, user_id) is None:
                    continue
                existing_n = await self.session.get(Notification, notif_id)
                notif_line_id = (
                    uuid.UUID(item["power_line_id"])
                    if item.get("power_line_id")
                    else None
                )
                sent_at = (
                    datetime.fromisoformat(item["sent_at"])
                    if item.get("sent_at")
                    else None
                )
                if existing_n is None:
                    self.session.add(
                        Notification(
                            id=notif_id,
                            user_id=user_id,
                            power_line_id=notif_line_id,
                            notification_type=item["notification_type"],
                            title=str(item["title"]),
                            body=str(item["body"]),
                            is_read=bool(item.get("is_read", False)),
                            sent_at=sent_at,
                        )
                    )
                else:
                    existing_n.user_id = user_id
                    existing_n.power_line_id = notif_line_id
                    existing_n.notification_type = item["notification_type"]
                    existing_n.title = str(item["title"])
                    existing_n.body = str(item["body"])
                    existing_n.is_read = bool(item.get("is_read", False))
                    existing_n.sent_at = sent_at
                restored["notifications"] += 1

            await self.session.flush()

        return restored

    async def restore_from_file(
        self,
        file_path: Path,
        expected_sha256: str | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Початкове відновлення БД напряму з JSON-файлу бекапу (без запису SystemBackup і без авторизації)."""
        payload, actual_hash = self.parse_and_validate_backup_file(
            file_path, expected_sha256=expected_sha256
        )
        restored = await self.restore_from_payload(payload, dry_run=dry_run)
        return {
            "filename": file_path.name,
            "checksum_sha256": actual_hash,
            "dry_run": dry_run,
            "table_row_counts": payload["row_counts"],
            "restored_records": restored,
        }

    async def restore_backup(
        self, backup_id: uuid.UUID, admin_user_id: uuid.UUID, dry_run: bool = True
    ) -> BackupRestoreResponse:
        """Перевіряє або виконує повне транзакційне відновлення (upsert) усіх таблиць із резервної копії."""
        backup = await self.backup_repo.get_by_id(backup_id)
        if not backup:
            raise NotFoundException("Backup record not found")

        payload = await self._load_and_validate_backup(backup)
        row_counts: dict[str, int] = payload["row_counts"]
        restored = await self.restore_from_payload(payload, dry_run=dry_run)

        now = datetime.now(UTC)
        await self.record_audit(
            user_id=admin_user_id,
            action="RESTORE_BACKUP_DRY_RUN" if dry_run else "RESTORE_BACKUP",
            entity_type="SystemBackup",
            entity_id=str(backup.id),
            details={"dry_run": dry_run, "restored_records": restored},
        )
        return BackupRestoreResponse(
            backup_id=backup.id,
            filename=backup.filename,
            dry_run=dry_run,
            checksum_verified=True,
            table_row_counts=row_counts,
            restored_records=restored,
            restored_at=now,
        )

    @staticmethod
    def compute_bundle_checksum(
        tariffs: list[dict[str, Any]],
        power_lines: list[dict[str, Any]],
        budgets: list[dict[str, Any]],
    ) -> str:
        """Обчислює канонічну SHA-256 контрольну суму для пакета експорту/імпорту."""
        canonical = json.dumps(
            {
                "tariffs": tariffs,
                "power_lines": power_lines,
                "budgets": budgets,
            },
            sort_keys=True,
        ).encode("utf-8")
        return hashlib.sha256(canonical).hexdigest()

    async def export_user_data(self, user_id: uuid.UUID) -> SystemExportBundle:
        """Експортує конфігурації тарифів, ліній та бюджетів користувача з SHA-256 підписом."""
        tariffs = await self.tariff_repo.get_by_user(user_id)
        lines = await self.line_repo.get_by_user(user_id)
        budgets = await self.budget_repo.get_by_user(user_id)

        tariffs_data = [
            {
                "name": t.name,
                "currency": t.currency,
                "day_rate_per_kwh": str(t.day_rate_per_kwh),
                "night_multiplier": str(t.night_multiplier),
                "is_two_zone": t.is_two_zone,
            }
            for t in tariffs
        ]
        lines_data = [
            {
                "id": str(ln.id),
                "name": ln.name,
                "device_uid": ln.device_uid,
                "nominal_voltage": str(ln.nominal_voltage),
                "max_current_limit": str(ln.max_current_limit),
                "spike_threshold_watts": str(ln.spike_threshold_watts),
            }
            for ln in lines
        ]
        budgets_data = [
            {
                "power_line_id": str(b.power_line_id),
                "year": b.year,
                "month": b.month,
                "limit_amount": str(b.limit_amount),
                "consumed_kwh": str(b.consumed_kwh),
                "accumulated_cost": str(b.accumulated_cost),
            }
            for b in budgets
        ]

        checksum = self.compute_bundle_checksum(tariffs_data, lines_data, budgets_data)

        await self.record_audit(
            user_id=user_id,
            action="EXPORT_DATA",
            entity_type="UserConfig",
            entity_id=str(user_id),
            details={"checksum_sha256": checksum},
        )
        return SystemExportBundle(
            exported_at=datetime.now(UTC),
            user_id=user_id,
            tariffs=tariffs_data,
            power_lines=lines_data,
            budgets=budgets_data,
            checksum_sha256=checksum,
        )

    async def import_user_data(
        self, user_id: uuid.UUID, data: SystemImportRequest
    ) -> SystemImportResponse:
        """Імпортує налаштування тарифів та бюджетів із обов'язковою перевіркою SHA-256."""
        expected = self.compute_bundle_checksum(
            data.tariffs, data.power_lines, data.budgets
        )
        if expected != data.checksum_sha256:
            raise BadRequestException(
                "Import payload integrity verification failed: SHA-256 mismatch"
            )

        imported_tariffs = 0
        for item in data.tariffs:
            await self.tariff_repo.create(
                user_id=user_id,
                name=str(item.get("name", "Imported Tariff")),
                currency=str(item.get("currency", "UAH")),
                day_rate_per_kwh=Decimal(str(item.get("day_rate_per_kwh", "4.3200"))),
                night_multiplier=Decimal(str(item.get("night_multiplier", "0.5000"))),
                is_two_zone=bool(item.get("is_two_zone", True)),
            )
            imported_tariffs += 1

        imported_budgets = 0
        skipped_budgets = 0
        user_lines = await self.line_repo.get_by_user(user_id)
        allowed_line_ids = {ln.id for ln in user_lines}

        for item in data.budgets:
            raw_line_id = item.get("power_line_id")
            if not raw_line_id:
                skipped_budgets += 1
                continue
            try:
                line_id = uuid.UUID(str(raw_line_id))
            except ValueError:
                skipped_budgets += 1
                continue
            if line_id not in allowed_line_ids:
                skipped_budgets += 1
                continue
            year = int(item.get("year", datetime.now(UTC).year))
            month = int(item.get("month", datetime.now(UTC).month))
            existing = await self.budget_repo.get_by_line_and_period(
                line_id, year, month
            )
            if existing is not None:
                skipped_budgets += 1
                continue
            await self.budget_repo.create(
                power_line_id=line_id,
                year=year,
                month=month,
                limit_amount=Decimal(str(item.get("limit_amount", "1500.00"))),
            )
            imported_budgets += 1

        await self.record_audit(
            user_id=user_id,
            action="IMPORT_DATA",
            entity_type="UserConfig",
            entity_id=str(user_id),
            details={
                "imported_tariffs": imported_tariffs,
                "imported_budgets": imported_budgets,
                "skipped_budgets": skipped_budgets,
            },
        )
        return SystemImportResponse(
            imported_tariffs=imported_tariffs,
            imported_budgets=imported_budgets,
            skipped_budgets=skipped_budgets,
            integrity_verified=True,
        )

    async def export_consumption_csv(
        self,
        user: User,
        power_line_id: uuid.UUID,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
    ) -> tuple[str, str]:
        """Формує CSV-звіт споживання лінії з урахуванням часового поясу та системи одиниць користувача."""
        line = await self.line_repo.get_by_id_with_tariff(power_line_id)
        if not line:
            raise NotFoundException("Power line not found")
        if line.user_id != user.id and not user.is_superuser:
            raise ForbiddenException("Access to this power line is forbidden")

        readings = (
            await self.telemetry_repo.get_range_for_line(
                power_line_id=power_line_id,
                start_time=start_time,
                end_time=end_time,
                limit=None,
            )
            if self.telemetry_repo is not None
            else []
        )

        _, energy_unit = convert_energy(Decimal(0), user.measurement_system)
        _, power_unit = convert_power(Decimal(0), user.measurement_system)
        currency = line.tariff.currency if line.tariff is not None else "UAH"

        buf = io.StringIO()
        buf.write("\ufeff")  # UTF-8 BOM для коректного відкриття кирилиці в Excel
        writer = csv.writer(buf)
        writer.writerow(
            [
                "timestamp_utc",
                f"timestamp_local ({user.timezone})",
                "voltage_rms_V",
                "current_rms_A",
                f"active_power ({power_unit})",
                "power_factor",
                f"energy_delta ({energy_unit})",
                "tariff_zone",
                f"cost_delta ({currency})",
                "is_buffered",
                "is_interpolated",
            ]
        )

        for r in readings:
            disp_p, _ = convert_power(r.active_power, user.measurement_system)
            disp_e, _ = convert_energy(r.energy_delta_kwh, user.measurement_system)
            local_str = format_datetime_localized(
                r.recorded_at, user.timezone, user.locale
            )
            writer.writerow(
                [
                    r.recorded_at.isoformat(),
                    local_str,
                    str(r.voltage_rms),
                    str(r.current_rms),
                    str(disp_p),
                    str(r.power_factor),
                    str(disp_e),
                    r.tariff_zone,
                    str(r.cost_delta),
                    str(r.is_buffered),
                    str(r.is_interpolated),
                ]
            )

        await self.record_audit(
            user_id=user.id,
            action="EXPORT_CSV_REPORT",
            entity_type="PowerLine",
            entity_id=str(power_line_id),
            details={
                "rows_exported": len(readings),
                "unit_system": user.measurement_system.value,
            },
        )
        filename = f"energymon_report_{line.device_uid}_{datetime.now(UTC).strftime('%Y%m%d')}.csv"
        return filename, buf.getvalue()

    async def export_gdpr_personal_data(self, user: User) -> GdprExportBundle:
        """Експортує повний набір персональних даних користувача за ст. 20 GDPR."""
        bundle = await self.export_user_data(user.id)

        anom_count_q = (
            select(func.count(AnomalyEvent.id))
            .join(PowerLine, AnomalyEvent.power_line_id == PowerLine.id)
            .where(PowerLine.user_id == user.id)
        )
        notif_count_q = select(func.count(Notification.id)).where(
            Notification.user_id == user.id
        )
        anomalies_count = int((await self.session.execute(anom_count_q)).scalar_one())
        notifications_count = int(
            (await self.session.execute(notif_count_q)).scalar_one()
        )

        profile = {
            "id": str(user.id),
            "email": user.email,
            "first_name": user.first_name,
            "last_name": user.last_name,
            "role": user.role.value,
            "subscription_tier": user.subscription_tier.value,
            "locale": user.locale,
            "timezone": user.timezone,
            "measurement_system": user.measurement_system.value,
            "created_at": user.created_at.isoformat(),
        }
        canonical = json.dumps(
            {
                "profile": profile,
                "tariffs": bundle.tariffs,
                "power_lines": bundle.power_lines,
                "budgets": bundle.budgets,
            },
            sort_keys=True,
        ).encode("utf-8")
        checksum = hashlib.sha256(canonical).hexdigest()

        await self.record_audit(
            user_id=user.id,
            action="GDPR_EXPORT",
            entity_type="User",
            entity_id=str(user.id),
            details={"checksum_sha256": checksum},
        )
        return GdprExportBundle(
            exported_at=datetime.now(UTC),
            profile=profile,
            tariffs=bundle.tariffs,
            power_lines=bundle.power_lines,
            budgets=bundle.budgets,
            anomalies_count=anomalies_count,
            notifications_count=notifications_count,
            checksum_sha256=checksum,
        )

    async def get_system_stats(self) -> SystemStatsRead:
        """Збирає агреговану системну статистику для адміністративної панелі."""
        total_users = int(
            (await self.session.execute(select(func.count(User.id)))).scalar_one()
        )
        active_users = int(
            (
                await self.session.execute(
                    select(func.count(User.id)).where(
                        User.status == UserStatus.ACTIVE, User.is_deleted.is_(False)
                    )
                )
            ).scalar_one()
        )
        pro_users = int(
            (
                await self.session.execute(
                    select(func.count(User.id)).where(
                        User.subscription_tier == SubscriptionTier.PRO
                    )
                )
            ).scalar_one()
        )
        total_lines = int(
            (await self.session.execute(select(func.count(PowerLine.id)))).scalar_one()
        )
        active_lines = int(
            (
                await self.session.execute(
                    select(func.count(PowerLine.id)).where(
                        PowerLine.is_active.is_(True)
                    )
                )
            ).scalar_one()
        )
        total_readings = int(
            (
                await self.session.execute(select(func.count(TelemetryReading.id)))
            ).scalar_one()
        )
        total_anomalies = int(
            (
                await self.session.execute(select(func.count(AnomalyEvent.id)))
            ).scalar_one()
        )
        total_budgets = int(
            (await self.session.execute(select(func.count(Budget.id)))).scalar_one()
        )
        total_notifications = int(
            (
                await self.session.execute(select(func.count(Notification.id)))
            ).scalar_one()
        )
        total_backups = int(
            (
                await self.session.execute(select(func.count(SystemBackup.id)))
            ).scalar_one()
        )
        total_audit_logs = int(
            (await self.session.execute(select(func.count(AuditLog.id)))).scalar_one()
        )

        return SystemStatsRead(
            generated_at=datetime.now(UTC),
            total_users=total_users,
            active_users=active_users,
            pro_users=pro_users,
            total_power_lines=total_lines,
            active_power_lines=active_lines,
            total_telemetry_readings=total_readings,
            total_anomalies=total_anomalies,
            total_budgets=total_budgets,
            total_notifications=total_notifications,
            total_backups=total_backups,
            total_audit_logs=total_audit_logs,
        )

    @staticmethod
    def inspect_certificates(
        certs_dir: Path | None = None,
    ) -> list[CertificateInfoRead]:
        """Сканує директорію сертифікатів та повертає інформацію про термін дії TLS-сертифікатів."""
        directory = certs_dir or DEFAULT_CERTS_DIR
        if not directory.exists():
            return []

        now = datetime.now(UTC)
        results: list[CertificateInfoRead] = []
        for cert_file in sorted(directory.iterdir()):
            if cert_file.suffix.lower() not in {".pem", ".crt"}:
                continue
            try:
                cert = x509.load_pem_x509_certificate(cert_file.read_bytes())
                not_before = cert.not_valid_before_utc
                not_after = cert.not_valid_after_utc
                days_left = (not_after - now).days
                results.append(
                    CertificateInfoRead(
                        filename=cert_file.name,
                        subject=cert.subject.rfc4514_string(),
                        issuer=cert.issuer.rfc4514_string(),
                        not_valid_before=not_before,
                        not_valid_after=not_after,
                        days_remaining=days_left,
                        is_expired=now > not_after,
                        fingerprint_sha256=cert.fingerprint(hashes.SHA256()).hex(),
                    )
                )
            except ValueError, OSError:
                continue
        return results

    @staticmethod
    def build_self_signed_certificate(
        data: CertificateGenerateRequest,
        certs_dir: Path | None = None,
    ) -> CertificateInfoRead:
        """Генерує локальний самопідписаний X.509 TLS-сертифікат та зберігає PEM-файли."""
        directory = certs_dir or DEFAULT_CERTS_DIR
        directory.mkdir(parents=True, exist_ok=True)

        private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        subject = issuer = x509.Name(
            [
                x509.NameAttribute(NameOID.COUNTRY_NAME, "UA"),
                x509.NameAttribute(NameOID.ORGANIZATION_NAME, "EnergyMonitor"),
                x509.NameAttribute(NameOID.COMMON_NAME, data.common_name),
            ]
        )
        now = datetime.now(UTC)
        not_after = now + timedelta(days=data.valid_days)

        cert = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(issuer)
            .public_key(private_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now)
            .not_valid_after(not_after)
            .add_extension(
                x509.SubjectAlternativeName([x509.DNSName(data.common_name)]),
                critical=False,
            )
            .sign(private_key, hashes.SHA256())
        )

        safe_name = data.common_name.replace("*", "wildcard").replace(" ", "_")
        cert_path = directory / f"{safe_name}.pem"
        key_path = directory / f"{safe_name}-key.pem"

        cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        key_path.write_bytes(
            private_key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.TraditionalOpenSSL,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )

        fingerprint = cert.fingerprint(hashes.SHA256()).hex()
        return CertificateInfoRead(
            filename=cert_path.name,
            subject=cert.subject.rfc4514_string(),
            issuer=cert.issuer.rfc4514_string(),
            not_valid_before=cert.not_valid_before_utc,
            not_valid_after=cert.not_valid_after_utc,
            days_remaining=(cert.not_valid_after_utc - now).days,
            is_expired=False,
            fingerprint_sha256=fingerprint,
        )

    async def generate_self_signed_certificate(
        self,
        admin_user_id: uuid.UUID,
        data: CertificateGenerateRequest,
        certs_dir: Path | None = None,
    ) -> CertificateInfoRead:
        """Генерує самопідписаний TLS-сертифікат X.509 та фіксує дію в журналі аудиту."""
        info = self.build_self_signed_certificate(data=data, certs_dir=certs_dir)
        await self.record_audit(
            user_id=admin_user_id,
            action="GENERATE_TLS_CERTIFICATE",
            entity_type="Certificate",
            entity_id=info.filename,
            details={
                "common_name": data.common_name,
                "valid_days": data.valid_days,
                "fingerprint_sha256": info.fingerprint_sha256,
            },
        )
        return info
