"""Репозиторій доступу до часових рядів телеметрії, SQL-агрегацій та профілів навантаження."""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.repositories import BaseRepository
from app.modules.lines.models import PowerLine
from app.modules.telemetry.models import LoadProfile, TelemetryReading


@dataclass(frozen=True)
class TelemetryAggregateStats:
    """Результат SQL-агрегації телеметрії без обмеження кількості рядків."""

    total_readings: int
    interpolated_readings: int
    buffered_readings: int
    total_energy_kwh: Decimal
    day_energy_kwh: Decimal
    night_energy_kwh: Decimal
    total_cost: Decimal
    avg_power_watts: Decimal
    peak_power_watts: Decimal


@dataclass(frozen=True)
class TelemetryBucketAggregate:
    """Результат SQL-групування часового ряду за годиною, добою або місяцем."""

    bucket_start: datetime
    readings_count: int
    interpolated_count: int
    total_energy_kwh: Decimal
    day_energy_kwh: Decimal
    night_energy_kwh: Decimal
    total_cost: Decimal
    avg_power_watts: Decimal
    peak_power_watts: Decimal


class TelemetryRepository(BaseRepository[TelemetryReading]):
    """Клас репозиторію для високошвидкісного запису, вибірки та SQL-агрегації часових рядів."""

    def __init__(self, session: AsyncSession) -> None:
        super().__init__(TelemetryReading, session)

    async def get_latest_for_line(
        self, power_line_id: uuid.UUID
    ) -> TelemetryReading | None:
        """Повертає останній за часом вимір для вказаної лінії живлення."""
        query = (
            select(TelemetryReading)
            .where(TelemetryReading.power_line_id == power_line_id)
            .order_by(TelemetryReading.recorded_at.desc())
            .limit(1)
        )
        result = await self.session.execute(query)
        return result.scalar_one_or_none()

    async def get_range_for_line(
        self,
        power_line_id: uuid.UUID,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        limit: int | None = 500,
    ) -> Sequence[TelemetryReading]:
        """Вибирає впорядкований часовий ряд відліків за інтервал часу (limit=None — без обмеження)."""
        query = select(TelemetryReading).where(
            TelemetryReading.power_line_id == power_line_id
        )
        if start_time is not None:
            query = query.where(TelemetryReading.recorded_at >= start_time)
        if end_time is not None:
            query = query.where(TelemetryReading.recorded_at <= end_time)

        query = query.order_by(TelemetryReading.recorded_at.asc())
        if limit is not None:
            query = query.limit(limit)
        result = await self.session.execute(query)
        return result.scalars().all()

    async def get_summary_aggregates(
        self,
        power_line_id: uuid.UUID,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
    ) -> TelemetryAggregateStats:
        """Обчислює агреговану статистику споживання засобами SQL PostgreSQL без ліміту рядків."""
        zero_e = Decimal("0.000000")
        zero_c = Decimal("0.0000")
        zero_p = Decimal("0.00")

        query = select(
            func.count(TelemetryReading.id),
            func.coalesce(
                func.sum(
                    case((TelemetryReading.is_interpolated.is_(True), 1), else_=0)
                ),
                0,
            ),
            func.coalesce(
                func.sum(case((TelemetryReading.is_buffered.is_(True), 1), else_=0)),
                0,
            ),
            func.coalesce(func.sum(TelemetryReading.energy_delta_kwh), zero_e),
            func.coalesce(
                func.sum(
                    case(
                        (
                            TelemetryReading.tariff_zone == "DAY",
                            TelemetryReading.energy_delta_kwh,
                        ),
                        else_=zero_e,
                    )
                ),
                zero_e,
            ),
            func.coalesce(
                func.sum(
                    case(
                        (
                            TelemetryReading.tariff_zone == "NIGHT",
                            TelemetryReading.energy_delta_kwh,
                        ),
                        else_=zero_e,
                    )
                ),
                zero_e,
            ),
            func.coalesce(func.sum(TelemetryReading.cost_delta), zero_c),
            func.coalesce(func.avg(TelemetryReading.active_power), zero_p),
            func.coalesce(func.max(TelemetryReading.active_power), zero_p),
        ).where(TelemetryReading.power_line_id == power_line_id)

        if start_time is not None:
            query = query.where(TelemetryReading.recorded_at >= start_time)
        if end_time is not None:
            query = query.where(TelemetryReading.recorded_at <= end_time)

        row = (await self.session.execute(query)).one()
        return TelemetryAggregateStats(
            total_readings=int(row[0] or 0),
            interpolated_readings=int(row[1] or 0),
            buffered_readings=int(row[2] or 0),
            total_energy_kwh=Decimal(str(row[3] or 0)),
            day_energy_kwh=Decimal(str(row[4] or 0)),
            night_energy_kwh=Decimal(str(row[5] or 0)),
            total_cost=Decimal(str(row[6] or 0)),
            avg_power_watts=Decimal(str(row[7] or 0)),
            peak_power_watts=Decimal(str(row[8] or 0)),
        )

    async def get_bucketed_aggregates(
        self,
        power_line_id: uuid.UUID,
        granularity: Literal["hour", "day", "month"],
        tz_name: str = "UTC",
        start_time: datetime | None = None,
        end_time: datetime | None = None,
    ) -> list[TelemetryBucketAggregate]:
        """Агрегує телеметрію в SQL за годинами, добами або місяцями у часовому поясі користувача."""
        zero_e = Decimal("0.000000")
        zero_c = Decimal("0.0000")
        zero_p = Decimal("0.00")

        local_ts = func.timezone(tz_name, TelemetryReading.recorded_at)
        bucket_expr = func.date_trunc(granularity, local_ts).label("bucket_start")

        query = (
            select(
                bucket_expr,
                func.count(TelemetryReading.id),
                func.coalesce(
                    func.sum(
                        case((TelemetryReading.is_interpolated.is_(True), 1), else_=0)
                    ),
                    0,
                ),
                func.coalesce(func.sum(TelemetryReading.energy_delta_kwh), zero_e),
                func.coalesce(
                    func.sum(
                        case(
                            (
                                TelemetryReading.tariff_zone == "DAY",
                                TelemetryReading.energy_delta_kwh,
                            ),
                            else_=zero_e,
                        )
                    ),
                    zero_e,
                ),
                func.coalesce(
                    func.sum(
                        case(
                            (
                                TelemetryReading.tariff_zone == "NIGHT",
                                TelemetryReading.energy_delta_kwh,
                            ),
                            else_=zero_e,
                        )
                    ),
                    zero_e,
                ),
                func.coalesce(func.sum(TelemetryReading.cost_delta), zero_c),
                func.coalesce(func.avg(TelemetryReading.active_power), zero_p),
                func.coalesce(func.max(TelemetryReading.active_power), zero_p),
            )
            .where(TelemetryReading.power_line_id == power_line_id)
            .group_by(bucket_expr)
            .order_by(bucket_expr.asc())
        )

        if start_time is not None:
            query = query.where(TelemetryReading.recorded_at >= start_time)
        if end_time is not None:
            query = query.where(TelemetryReading.recorded_at <= end_time)

        rows = (await self.session.execute(query)).all()
        return [
            TelemetryBucketAggregate(
                bucket_start=row[0],
                readings_count=int(row[1] or 0),
                interpolated_count=int(row[2] or 0),
                total_energy_kwh=Decimal(str(row[3] or 0)),
                day_energy_kwh=Decimal(str(row[4] or 0)),
                night_energy_kwh=Decimal(str(row[5] or 0)),
                total_cost=Decimal(str(row[6] or 0)),
                avg_power_watts=Decimal(str(row[7] or 0)),
                peak_power_watts=Decimal(str(row[8] or 0)),
            )
            for row in rows
        ]

    async def get_period_totals(
        self,
        power_line_id: uuid.UUID,
        start_utc: datetime,
        end_utc: datetime,
    ) -> tuple[Decimal, Decimal]:
        """Повертає точні суми (energy_delta_kwh, cost_delta) за заданий UTC-інтервал без похибок округлення."""
        query = select(
            func.coalesce(
                func.sum(TelemetryReading.energy_delta_kwh), Decimal("0.000000")
            ),
            func.coalesce(func.sum(TelemetryReading.cost_delta), Decimal("0.0000")),
        ).where(
            TelemetryReading.power_line_id == power_line_id,
            TelemetryReading.recorded_at >= start_utc,
            TelemetryReading.recorded_at < end_utc,
        )
        row = (await self.session.execute(query)).one()
        return Decimal(str(row[0] or 0)), Decimal(str(row[1] or 0))


class LoadProfileRepository(BaseRepository[LoadProfile]):
    """Клас репозиторію для збережених профілів навантаження."""

    def __init__(self, session: AsyncSession) -> None:
        super().__init__(LoadProfile, session)

    async def get_by_user(
        self, user_id: uuid.UUID, power_line_id: uuid.UUID | None = None
    ) -> Sequence[LoadProfile]:
        """Повертає збережені профілі навантаження для ліній користувача."""
        query = (
            select(LoadProfile)
            .join(PowerLine, LoadProfile.power_line_id == PowerLine.id)
            .where(PowerLine.user_id == user_id)
        )
        if power_line_id is not None:
            query = query.where(LoadProfile.power_line_id == power_line_id)
        query = query.order_by(LoadProfile.created_at.desc())
        result = await self.session.execute(query)
        return result.scalars().all()
