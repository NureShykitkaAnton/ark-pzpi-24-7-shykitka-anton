"""Сервісний шар управління місячними бюджетами та фінансовим прогнозуванням."""

import calendar
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal

from app.core.exceptions import ConflictException, NotFoundException
from app.core.i18n import (
    build_budget_warning_message,
    resolve_timezone,
    to_user_local_time,
)
from app.modules.budgets.models import Budget
from app.modules.budgets.repository import BudgetRepository
from app.modules.budgets.schemas import BudgetCreate, BudgetUpdate
from app.modules.lines.models import PowerLine
from app.modules.lines.service import PowerLineService
from app.modules.notifications.enums import NotificationType
from app.modules.notifications.service import NotificationService
from app.modules.telemetry.repository import TelemetryRepository


class BudgetService:
    """Сервіс бізнес-логіки контролю місячних бюджетів споживання."""

    def __init__(
        self,
        repo: BudgetRepository,
        line_service: PowerLineService,
        notification_service: NotificationService | None = None,
        telemetry_repo: TelemetryRepository | None = None,
    ) -> None:
        self.repo = repo
        self.line_service = line_service
        self.notification_service = notification_service
        self.telemetry_repo = telemetry_repo

    async def create_budget(self, user_id: uuid.UUID, data: BudgetCreate) -> Budget:
        """Встановлює місячний бюджет для обраної лінії живлення."""
        await self.line_service.get_user_line(data.power_line_id, user_id)
        existing = await self.repo.get_by_line_and_period(
            data.power_line_id, data.year, data.month
        )
        if existing:
            raise ConflictException(
                f"Budget for {data.year}-{data.month:02d} already exists on this line"
            )
        return await self.repo.create(**data.model_dump())

    async def list_budgets(
        self,
        user_id: uuid.UUID,
        power_line_id: uuid.UUID | None = None,
        year: int | None = None,
        month: int | None = None,
    ) -> Sequence[Budget]:
        """Повертає список бюджетів користувача."""
        return await self.repo.get_by_user(
            user_id=user_id,
            power_line_id=power_line_id,
            year=year,
            month=month,
        )

    async def get_user_budget(self, budget_id: uuid.UUID, user_id: uuid.UUID) -> Budget:
        """Отримує бюджет за UUID і перевіряє право доступу."""
        budget = await self.repo.get_by_id(budget_id)
        if not budget:
            raise NotFoundException("Budget not found")
        await self.line_service.get_user_line(budget.power_line_id, user_id)
        return budget

    async def update_budget(
        self, budget_id: uuid.UUID, user_id: uuid.UUID, data: BudgetUpdate
    ) -> Budget:
        """Оновлює суму ліміту або поріг попередження бюджету."""
        budget = await self.get_user_budget(budget_id, user_id)
        update_data = data.model_dump(exclude_unset=True)
        return await self.repo.update(budget, **update_data)

    async def delete_budget(self, budget_id: uuid.UUID, user_id: uuid.UUID) -> None:
        """Видаляє місячний бюджетний ліміт."""
        budget = await self.get_user_budget(budget_id, user_id)
        await self.repo.delete(budget)

    async def register_consumption(
        self,
        power_line_id: uuid.UUID,
        recorded_at: datetime,
        energy_delta_kwh: Decimal,
        cost_delta: Decimal,
        line: PowerLine | None = None,
    ) -> Budget | None:
        """Оновлює накопичені витрати, прогноз до кінця місяця та формує сповіщення (80% / 100%)."""
        user_tz = (
            line.user.timezone
            if (line is not None and line.user is not None)
            else "UTC"
        )
        local_dt = to_user_local_time(recorded_at, user_tz)

        budget = await self.repo.get_by_line_and_period(
            power_line_id, local_dt.year, local_dt.month
        )
        if not budget:
            return None

        # Точний SQL-підрахунок місячної суми з telemetry_readings усуває похибку
        # покрокового округлення до копійок (напр. 500 Вт * 5 с = 0.0030 грн/крок).
        if self.telemetry_repo is not None:
            tz = resolve_timezone(user_tz)
            month_start_local = datetime(local_dt.year, local_dt.month, 1, tzinfo=tz)
            next_year = local_dt.year + (1 if local_dt.month == 12 else 0)
            next_month = 1 if local_dt.month == 12 else local_dt.month + 1
            next_month_start_local = datetime(next_year, next_month, 1, tzinfo=tz)
            raw_kwh, raw_cost = await self.telemetry_repo.get_period_totals(
                power_line_id,
                month_start_local.astimezone(UTC),
                next_month_start_local.astimezone(UTC),
            )
            new_kwh = raw_kwh.quantize(Decimal("0.0001"))
            new_cost = raw_cost.quantize(Decimal("0.01"))
        else:
            new_kwh = (budget.consumed_kwh + energy_delta_kwh).quantize(
                Decimal("0.0001")
            )
            new_cost = (budget.accumulated_cost + cost_delta).quantize(Decimal("0.01"))

        days_in_month = calendar.monthrange(local_dt.year, local_dt.month)[1]
        elapsed_days = Decimal(max(1, local_dt.day))
        forecasted = ((new_cost / elapsed_days) * Decimal(days_in_month)).quantize(
            Decimal("0.01")
        )

        utilization_pct = (
            (new_cost / budget.limit_amount) * Decimal(100)
            if budget.limit_amount > 0
            else Decimal(0)
        )
        crossed_warn = (
            not budget.warn_notified and utilization_pct >= budget.warn_threshold_pct
        )
        crossed_limit = not budget.limit_notified and utilization_pct >= Decimal(
            "100.00"
        )

        warn_notified = budget.warn_notified or crossed_warn
        limit_notified = budget.limit_notified or crossed_limit

        updated_budget = await self.repo.update(
            budget,
            consumed_kwh=new_kwh,
            accumulated_cost=new_cost,
            forecasted_cost=forecasted,
            warn_notified=warn_notified,
            limit_notified=limit_notified,
        )

        if self.notification_service is not None and line is not None:
            locale = line.user.locale if line.user is not None else "uk"
            currency = line.tariff.currency if line.tariff is not None else "UAH"
            if crossed_limit:
                title, body = build_budget_warning_message(
                    locale=locale,
                    line_name=line.name,
                    utilization_pct=utilization_pct,
                    accumulated_cost=new_cost,
                    limit_amount=budget.limit_amount,
                    forecasted_cost=forecasted,
                    currency=currency,
                    is_exceeded=True,
                )
                await self.notification_service.create_notification(
                    user_id=line.user_id,
                    notification_type=NotificationType.BUDGET_LIMIT_100,
                    title=title,
                    body=body,
                    power_line_id=line.id,
                )
            elif crossed_warn:
                title, body = build_budget_warning_message(
                    locale=locale,
                    line_name=line.name,
                    utilization_pct=utilization_pct,
                    accumulated_cost=new_cost,
                    limit_amount=budget.limit_amount,
                    forecasted_cost=forecasted,
                    currency=currency,
                    is_exceeded=False,
                )
                await self.notification_service.create_notification(
                    user_id=line.user_id,
                    notification_type=NotificationType.BUDGET_WARN_80,
                    title=title,
                    body=body,
                    power_line_id=line.id,
                )

        return updated_budget
