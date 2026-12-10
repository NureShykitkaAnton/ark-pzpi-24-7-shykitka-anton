"""Залежності FastAPI для модуля фінансових бюджетів."""

from typing import Annotated

from fastapi import Depends

from app.core.database import SessionDep
from app.modules.budgets.repository import BudgetRepository
from app.modules.budgets.service import BudgetService
from app.modules.lines.dependencies import get_power_line_service
from app.modules.lines.service import PowerLineService
from app.modules.notifications.dependencies import get_notification_service
from app.modules.notifications.service import NotificationService
from app.modules.telemetry.repository import TelemetryRepository


def get_budget_repository(session: SessionDep) -> BudgetRepository:
    """Фабрика репозиторію бюджетів."""
    return BudgetRepository(session)


def get_budget_service(
    session: SessionDep,
    repo: Annotated[BudgetRepository, Depends(get_budget_repository)],
    line_service: Annotated[PowerLineService, Depends(get_power_line_service)],
    notification_service: Annotated[
        NotificationService, Depends(get_notification_service)
    ],
) -> BudgetService:
    """Фабрика сервісу бюджетів."""
    return BudgetService(
        repo=repo,
        line_service=line_service,
        notification_service=notification_service,
        telemetry_repo=TelemetryRepository(session),
    )
