"""REST API маршрутизатор для журналу аудиту, резервного копіювання, звітів, GDPR та сертифікатів."""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status

from app.core.types import UUID7
from app.modules.admin.dependencies import get_admin_service
from app.modules.admin.schemas import (
    AuditLogRead,
    BackupRestoreRequest,
    BackupRestoreResponse,
    CertificateGenerateRequest,
    CertificateInfoRead,
    GdprExportBundle,
    SystemBackupRead,
    SystemExportBundle,
    SystemImportRequest,
    SystemImportResponse,
    SystemStatsRead,
)
from app.modules.admin.service import AdminService
from app.modules.auth.dependencies import get_current_superuser, get_current_user
from app.modules.users.models import User

router = APIRouter(prefix="/admin", tags=["admin"])


@router.get(
    "/stats",
    response_model=SystemStatsRead,
    dependencies=[Depends(get_current_superuser)],
)
async def get_system_statistics(
    service: Annotated[AdminService, Depends(get_admin_service)],
) -> SystemStatsRead:
    """Повертає агреговану системну статистику БД (доступно адміністратору)."""
    return await service.get_system_stats()


@router.get(
    "/audit-logs",
    response_model=list[AuditLogRead],
    dependencies=[Depends(get_current_superuser)],
)
async def list_audit_logs(
    service: Annotated[AdminService, Depends(get_admin_service)],
    action: str | None = None,
    entity_type: str | None = None,
    user_id: UUID7 | None = None,
    skip: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> list[AuditLogRead]:
    """Повертає журнал аудиту дій у системі з фільтрацією (доступно адміністратору)."""
    logs = await service.list_audit_logs(
        skip=skip,
        limit=limit,
        action=action,
        entity_type=entity_type,
        user_id=user_id,
    )
    return [AuditLogRead.model_validate(item) for item in logs]


@router.post(
    "/backups",
    response_model=SystemBackupRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_system_backup(
    current_admin: Annotated[User, Depends(get_current_superuser)],
    service: Annotated[AdminService, Depends(get_admin_service)],
) -> SystemBackupRead:
    """Створює повну резервну копію таблиць бази даних із контрольною сумою SHA-256."""
    backup = await service.create_backup(current_admin.id)
    return SystemBackupRead.model_validate(backup)


@router.get(
    "/backups",
    response_model=list[SystemBackupRead],
    dependencies=[Depends(get_current_superuser)],
)
async def list_system_backups(
    service: Annotated[AdminService, Depends(get_admin_service)],
    skip: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 100,
) -> list[SystemBackupRead]:
    """Повертає список створених резервних копій бази даних."""
    backups = await service.list_backups(skip=skip, limit=limit)
    return [SystemBackupRead.model_validate(b) for b in backups]


@router.post(
    "/backups/{backup_id}/verify",
    response_model=SystemBackupRead,
)
async def verify_backup_restore_integrity(
    backup_id: UUID7,
    current_admin: Annotated[User, Depends(get_current_superuser)],
    service: Annotated[AdminService, Depends(get_admin_service)],
) -> SystemBackupRead:
    """Перевіряє цілісність файлу резервної копії за SHA-256 та валідність його структури."""
    backup = await service.verify_backup_integrity(backup_id, current_admin.id)
    return SystemBackupRead.model_validate(backup)


@router.post(
    "/backups/{backup_id}/restore",
    response_model=BackupRestoreResponse,
)
async def restore_system_backup(
    backup_id: UUID7,
    current_admin: Annotated[User, Depends(get_current_superuser)],
    service: Annotated[AdminService, Depends(get_admin_service)],
    data: BackupRestoreRequest | None = None,
) -> BackupRestoreResponse:
    """Перевіряє (dry_run=True) або виконує ідемпотентне відновлення конфігурацій із резервної копії."""
    dry_run = data.dry_run if data else True
    return await service.restore_backup(backup_id, current_admin.id, dry_run=dry_run)


@router.get(
    "/certificates",
    response_model=list[CertificateInfoRead],
    dependencies=[Depends(get_current_superuser)],
)
async def list_tls_certificates(
    service: Annotated[AdminService, Depends(get_admin_service)],
) -> list[CertificateInfoRead]:
    """Повертає статус і термін дії TLS/SSL-сертифікатів системи (доступно адміністратору)."""
    return service.inspect_certificates()


@router.post(
    "/certificates/self-signed",
    response_model=CertificateInfoRead,
    status_code=status.HTTP_201_CREATED,
)
async def generate_self_signed_certificate(
    data: CertificateGenerateRequest,
    current_admin: Annotated[User, Depends(get_current_superuser)],
    service: Annotated[AdminService, Depends(get_admin_service)],
) -> CertificateInfoRead:
    """Генерує локальний самопідписаний TLS-сертифікат X.509 (доступно адміністратору)."""
    return await service.generate_self_signed_certificate(current_admin.id, data)


@router.get("/export", response_model=SystemExportBundle)
async def export_user_configuration(
    current_user: Annotated[User, Depends(get_current_user)],
    service: Annotated[AdminService, Depends(get_admin_service)],
) -> SystemExportBundle:
    """Експортує конфігурацію ліній, тарифів і бюджетів із контрольною сумою SHA-256."""
    return await service.export_user_data(current_user.id)


@router.post("/import", response_model=SystemImportResponse)
async def import_user_configuration(
    data: SystemImportRequest,
    current_user: Annotated[User, Depends(get_current_user)],
    service: Annotated[AdminService, Depends(get_admin_service)],
) -> SystemImportResponse:
    """Імпортує налаштування користувача з обов'язковою перевіркою цілісності SHA-256."""
    return await service.import_user_data(current_user.id, data)


@router.get("/reports/csv")
async def export_consumption_csv_report(
    power_line_id: UUID7,
    current_user: Annotated[User, Depends(get_current_user)],
    service: Annotated[AdminService, Depends(get_admin_service)],
    start_time: datetime | None = None,
    end_time: datetime | None = None,
) -> Response:
    """Експортує звіт споживання електроенергії у форматі CSV з урахуванням локалізації користувача."""
    filename, csv_content = await service.export_consumption_csv(
        user=current_user,
        power_line_id=power_line_id,
        start_time=start_time,
        end_time=end_time,
    )
    return Response(
        content=csv_content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/gdpr/export", response_model=GdprExportBundle)
async def export_gdpr_personal_data(
    current_user: Annotated[User, Depends(get_current_user)],
    service: Annotated[AdminService, Depends(get_admin_service)],
) -> GdprExportBundle:
    """Вивантажує повний набір персональних даних користувача відповідно до ст. 20 GDPR."""
    return await service.export_gdpr_personal_data(current_user)
