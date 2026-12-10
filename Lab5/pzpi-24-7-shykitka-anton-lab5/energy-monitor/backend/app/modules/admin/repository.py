"""Репозиторії для журналу аудиту та реєстру резервних копій."""

import uuid
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.repositories import BaseRepository
from app.modules.admin.models import AuditLog, SystemBackup


class AuditLogRepository(BaseRepository[AuditLog]):
    """Репозиторій доступу до записів журналу аудиту."""

    def __init__(self, session: AsyncSession) -> None:
        super().__init__(AuditLog, session)

    async def get_recent(
        self,
        skip: int = 0,
        limit: int = 100,
        action: str | None = None,
        entity_type: str | None = None,
        user_id: uuid.UUID | None = None,
    ) -> Sequence[AuditLog]:
        """Повертає записи журналу аудиту з опціональною фільтрацією."""
        query = select(AuditLog)
        if action is not None:
            query = query.where(AuditLog.action == action)
        if entity_type is not None:
            query = query.where(AuditLog.entity_type == entity_type)
        if user_id is not None:
            query = query.where(AuditLog.user_id == user_id)

        query = query.order_by(AuditLog.created_at.desc()).offset(skip).limit(limit)
        result = await self.session.execute(query)
        return result.scalars().all()


class SystemBackupRepository(BaseRepository[SystemBackup]):
    """Репозиторій доступу до записів про резервні копії."""

    def __init__(self, session: AsyncSession) -> None:
        super().__init__(SystemBackup, session)

    async def get_recent(
        self, skip: int = 0, limit: int = 100
    ) -> Sequence[SystemBackup]:
        """Повертає список резервних копій у зворотному хронологічному порядку."""
        query = (
            select(SystemBackup)
            .order_by(SystemBackup.created_at.desc())
            .offset(skip)
            .limit(limit)
        )
        result = await self.session.execute(query)
        return result.scalars().all()
