"""Сервіс обробки телеметрії, контролю часових пропусків, агрегації, оптимізації тарифів та профілів."""

import uuid
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from typing import Literal

from app.core.exceptions import BadRequestException, NotFoundException
from app.core.i18n import (
    build_anomaly_notification_message,
    convert_energy,
    convert_power,
    to_user_local_time,
)
from app.modules.anomalies.enums import AnomalyType
from app.modules.anomalies.repository import AnomalyRepository
from app.modules.budgets.service import BudgetService
from app.modules.lines.models import PowerLine
from app.modules.lines.repository import PowerLineRepository
from app.modules.lines.service import PowerLineService
from app.modules.notifications.enums import NotificationType
from app.modules.notifications.service import NotificationService
from app.modules.tariffs.repository import TariffRepository
from app.modules.tariffs.service import TariffService
from app.modules.telemetry.models import LoadProfile, TelemetryReading
from app.modules.telemetry.repository import LoadProfileRepository, TelemetryRepository
from app.modules.telemetry.schemas import (
    LoadProfileCreate,
    LoadProfileReplayResult,
    SensorOfflineCheckResponse,
    TariffOptimizationResponse,
    TelemetryAggregationResponse,
    TelemetryBucketRead,
    TelemetryIngestRequest,
    TelemetryIngestResponse,
    TelemetryReadingRead,
    TelemetrySummaryResponse,
)
from app.modules.users.enums import MeasurementSystem
from app.modules.users.models import User

# Іменовані константи математичної обробки часових рядів (відповідно до ДСТУ EN 50160 та Vision & Scope)
TIME_GAP_INTERVAL_MULTIPLIER = 3
MAX_INTERPOLATION_GAP_SEC = 3600
VOLTAGE_TOLERANCE_RATIO = Decimal("0.10")
WATTS_PER_KILOWATT = Decimal(1000)
SECONDS_PER_HOUR = Decimal(3600)
DEFAULT_DAY_RATE_UAH = Decimal("4.3200")
DEFAULT_NIGHT_MULTIPLIER = Decimal("0.5000")


class TelemetryService:
    """Сервіс централізованої математичної обробки, агрегації та архівування телеметрії."""

    def __init__(
        self,
        telemetry_repo: TelemetryRepository,
        profile_repo: LoadProfileRepository,
        line_repo: PowerLineRepository,
        line_service: PowerLineService,
        tariff_repo: TariffRepository,
        anomaly_repo: AnomalyRepository,
        budget_service: BudgetService,
        notification_service: NotificationService | None = None,
    ) -> None:
        self.telemetry_repo = telemetry_repo
        self.profile_repo = profile_repo
        self.line_repo = line_repo
        self.line_service = line_service
        self.tariff_repo = tariff_repo
        self.anomaly_repo = anomaly_repo
        self.budget_service = budget_service
        self.notification_service = notification_service

    @staticmethod
    def _ensure_utc(ts: datetime) -> datetime:
        """Гарантує наявність часової зони UTC для коректних обчислень різниці часу."""
        return ts if ts.tzinfo is not None else ts.replace(tzinfo=UTC)

    @staticmethod
    def _get_owner_preferences(
        line: PowerLine,
    ) -> tuple[str, str, MeasurementSystem]:
        """Повертає налаштування локалізації власника лінії (locale, timezone, unit_system)."""
        if line.user is None:
            return "uk", "UTC", MeasurementSystem.METRIC
        return line.user.locale, line.user.timezone, line.user.measurement_system

    async def _emit_anomaly_notification(
        self,
        *,
        line: PowerLine,
        anomaly_type: AnomalyType,
        notification_type: NotificationType,
        delta_power: Decimal,
        peak_power: Decimal,
        extra_detail: str = "",
    ) -> None:
        """Формує локалізоване сповіщення для власника лінії при виявленні аномалії."""
        if self.notification_service is None:
            return
        locale, _, unit_system = self._get_owner_preferences(line)
        title, body = build_anomaly_notification_message(
            locale=locale,
            line_name=line.name,
            anomaly_type=anomaly_type.value,
            delta_power=delta_power,
            peak_power=peak_power,
            unit_system=unit_system,
            extra_detail=extra_detail,
        )
        await self.notification_service.create_notification(
            user_id=line.user_id,
            notification_type=notification_type,
            title=title,
            body=body,
            power_line_id=line.id,
        )

    async def ingest_samples(
        self,
        data: TelemetryIngestRequest,
        iot_line: PowerLine | None = None,
        user_id: uuid.UUID | None = None,
    ) -> TelemetryIngestResponse:
        """Приймає пакет відліків, контролює пропуски методом трапецій, фіксує аномалії та оновлює бюджет."""
        if iot_line is not None:
            line = iot_line
        elif data.power_line_id is not None and user_id is not None:
            line = await self.line_service.get_user_line(data.power_line_id, user_id)
        else:
            raise BadRequestException(
                "Either X-Device-Token header or power_line_id with user authentication is required"
            )

        _, user_tz, _ = self._get_owner_preferences(line)
        sorted_samples = sorted(data.samples, key=lambda s: s.recorded_at)
        previous_reading = await self.telemetry_repo.get_latest_for_line(line.id)

        created_readings: list[TelemetryReading] = []
        interpolated_count = 0
        anomalies_count = 0

        expected_step = max(1, line.sampling_interval_sec)
        min_safe_voltage = (
            line.nominal_voltage * (Decimal("1.00") - VOLTAGE_TOLERANCE_RATIO)
        ).quantize(Decimal("0.01"))
        max_safe_voltage = (
            line.nominal_voltage * (Decimal("1.00") + VOLTAGE_TOLERANCE_RATIO)
        ).quantize(Decimal("0.01"))

        for sample in sorted_samples:
            sample_ts = self._ensure_utc(sample.recorded_at)
            active_power = (
                sample.active_power
                if sample.active_power is not None
                else (
                    sample.voltage_rms * sample.current_rms * sample.power_factor
                ).quantize(Decimal("0.01"))
            )
            gap_was_interpolated = False

            # 1. Контроль часових пропусків (Time-gap control) та інтегрування методом трапецій
            if previous_reading is not None:
                prev_ts = self._ensure_utc(previous_reading.recorded_at)
                gap_seconds = (sample_ts - prev_ts).total_seconds()
                if (
                    gap_seconds > expected_step * TIME_GAP_INTERVAL_MULTIPLIER
                    and gap_seconds <= MAX_INTERPOLATION_GAP_SEC
                ):
                    midpoint_ts = prev_ts + timedelta(seconds=gap_seconds / 2)
                    interp_v = (
                        (previous_reading.voltage_rms + sample.voltage_rms) / Decimal(2)
                    ).quantize(Decimal("0.01"))
                    interp_i = (
                        (previous_reading.current_rms + sample.current_rms) / Decimal(2)
                    ).quantize(Decimal("0.001"))
                    interp_p = (
                        (previous_reading.active_power + active_power) / Decimal(2)
                    ).quantize(Decimal("0.01"))

                    # Метод трапецій: інтерпольований запис покриває (gap_seconds - expected_step),
                    # а поточний відлік покриває expected_step — без подвійного обліку енергії.
                    gap_covered_sec = max(1.0, gap_seconds - float(expected_step))
                    interp_dt_hours = Decimal(str(gap_covered_sec)) / SECONDS_PER_HOUR
                    interp_kwh = (
                        (interp_p / WATTS_PER_KILOWATT) * interp_dt_hours
                    ).quantize(Decimal("0.000001"))

                    local_midpoint = to_user_local_time(midpoint_ts, user_tz)
                    zone, rate = TariffService.resolve_zone_and_rate(
                        line.tariff, local_midpoint.time()
                    )
                    interp_cost = (interp_kwh * rate).quantize(Decimal("0.0001"))

                    interp_reading = await self.telemetry_repo.create(
                        power_line_id=line.id,
                        recorded_at=midpoint_ts,
                        voltage_rms=interp_v,
                        current_rms=interp_i,
                        active_power=interp_p,
                        power_factor=sample.power_factor,
                        energy_delta_kwh=interp_kwh,
                        tariff_zone=zone,
                        cost_delta=interp_cost,
                        is_buffered=False,
                        is_interpolated=True,
                    )
                    created_readings.append(interp_reading)
                    interpolated_count += 1
                    gap_was_interpolated = True

                    await self.anomaly_repo.create(
                        power_line_id=line.id,
                        detected_at=midpoint_ts,
                        anomaly_type=AnomalyType.TIME_GAP,
                        delta_power_watts=abs(
                            active_power - previous_reading.active_power
                        ),
                        peak_power_watts=max(
                            active_power, previous_reading.active_power
                        ),
                    )
                    anomalies_count += 1
                    await self.budget_service.register_consumption(
                        line.id, midpoint_ts, interp_kwh, interp_cost, line=line
                    )
                    previous_reading = interp_reading

            # 2. Обчислення інтервалу часу, приросту енергії та вартості у локальній зоні користувача
            if gap_was_interpolated or previous_reading is None:
                dt_seconds = float(expected_step)
            else:
                prev_ts = self._ensure_utc(previous_reading.recorded_at)
                dt_seconds = max(
                    1.0,
                    min(
                        (sample_ts - prev_ts).total_seconds(),
                        float(expected_step * 4),
                    ),
                )

            dt_hours = Decimal(str(dt_seconds)) / SECONDS_PER_HOUR
            energy_delta_kwh = (
                (active_power / WATTS_PER_KILOWATT) * dt_hours
            ).quantize(Decimal("0.000001"))

            local_sample_dt = to_user_local_time(sample_ts, user_tz)
            zone, rate = TariffService.resolve_zone_and_rate(
                line.tariff, local_sample_dt.time()
            )
            cost_delta = (energy_delta_kwh * rate).quantize(Decimal("0.0001"))

            # 3. Детектування аномалій: стрибки ΔP, перевантаження за струмом, вихід напруги за ±10%
            if previous_reading is not None:
                delta_p = active_power - previous_reading.active_power
                if delta_p >= line.spike_threshold_watts:
                    delta_q = delta_p.quantize(Decimal("0.01"))
                    await self.anomaly_repo.create(
                        power_line_id=line.id,
                        detected_at=sample_ts,
                        anomaly_type=AnomalyType.POWER_SPIKE,
                        delta_power_watts=delta_q,
                        peak_power_watts=active_power,
                    )
                    anomalies_count += 1
                    await self._emit_anomaly_notification(
                        line=line,
                        anomaly_type=AnomalyType.POWER_SPIKE,
                        notification_type=NotificationType.POWER_SPIKE,
                        delta_power=delta_q,
                        peak_power=active_power,
                    )
            elif active_power >= line.spike_threshold_watts:
                await self.anomaly_repo.create(
                    power_line_id=line.id,
                    detected_at=sample_ts,
                    anomaly_type=AnomalyType.POWER_SPIKE,
                    delta_power_watts=active_power,
                    peak_power_watts=active_power,
                )
                anomalies_count += 1
                await self._emit_anomaly_notification(
                    line=line,
                    anomaly_type=AnomalyType.POWER_SPIKE,
                    notification_type=NotificationType.POWER_SPIKE,
                    delta_power=active_power,
                    peak_power=active_power,
                )

            if sample.current_rms > line.max_current_limit:
                await self.anomaly_repo.create(
                    power_line_id=line.id,
                    detected_at=sample_ts,
                    anomaly_type=AnomalyType.OVERLOAD,
                    delta_power_watts=active_power,
                    peak_power_watts=active_power,
                )
                anomalies_count += 1
                await self._emit_anomaly_notification(
                    line=line,
                    anomaly_type=AnomalyType.OVERLOAD,
                    notification_type=NotificationType.OVERLOAD,
                    delta_power=active_power,
                    peak_power=active_power,
                    extra_detail=(
                        f"I_rms={sample.current_rms} A > limit {line.max_current_limit} A."
                    ),
                )

            if sample.voltage_rms > 0 and (
                sample.voltage_rms < min_safe_voltage
                or sample.voltage_rms > max_safe_voltage
            ):
                await self.anomaly_repo.create(
                    power_line_id=line.id,
                    detected_at=sample_ts,
                    anomaly_type=AnomalyType.VOLTAGE_OUT_OF_RANGE,
                    delta_power_watts=abs(sample.voltage_rms - line.nominal_voltage),
                    peak_power_watts=active_power,
                )
                anomalies_count += 1
                await self._emit_anomaly_notification(
                    line=line,
                    anomaly_type=AnomalyType.VOLTAGE_OUT_OF_RANGE,
                    notification_type=NotificationType.OVERLOAD,
                    delta_power=abs(sample.voltage_rms - line.nominal_voltage),
                    peak_power=active_power,
                    extra_detail=(
                        f"U_rms={sample.voltage_rms} V "
                        f"(norm: {min_safe_voltage}..{max_safe_voltage} V)."
                    ),
                )

            reading = await self.telemetry_repo.create(
                power_line_id=line.id,
                recorded_at=sample_ts,
                voltage_rms=sample.voltage_rms,
                current_rms=sample.current_rms,
                active_power=active_power,
                power_factor=sample.power_factor,
                energy_delta_kwh=energy_delta_kwh,
                tariff_zone=zone,
                cost_delta=cost_delta,
                is_buffered=sample.is_buffered,
                is_interpolated=False,
            )
            created_readings.append(reading)
            previous_reading = reading

            await self.budget_service.register_consumption(
                line.id, sample_ts, energy_delta_kwh, cost_delta, line=line
            )

        if created_readings:
            await self.line_repo.update(
                line, last_seen_at=created_readings[-1].recorded_at
            )

        return TelemetryIngestResponse(
            ingested_count=len(created_readings) - interpolated_count,
            interpolated_gaps_count=interpolated_count,
            anomalies_detected_count=anomalies_count,
            readings=[TelemetryReadingRead.model_validate(r) for r in created_readings],
        )

    async def list_readings(
        self,
        user_id: uuid.UUID,
        power_line_id: uuid.UUID,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        limit: int = 500,
    ) -> Sequence[TelemetryReading]:
        """Повертає часовий ряд вимірювань для обраної лінії користувача."""
        await self.line_service.get_user_line(power_line_id, user_id)
        return await self.telemetry_repo.get_range_for_line(
            power_line_id=power_line_id,
            start_time=start_time,
            end_time=end_time,
            limit=limit,
        )

    async def get_summary(
        self,
        user_id: uuid.UUID,
        power_line_id: uuid.UUID,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        unit_system: MeasurementSystem | None = None,
    ) -> TelemetrySummaryResponse:
        """Обчислює агреговану статистику споживання (день/ніч, піки, пропуски) з конвертацією одиниць."""
        line = await self.line_service.get_user_line(power_line_id, user_id)
        _, _, owner_units = self._get_owner_preferences(line)
        effective_units = unit_system or owner_units
        currency = line.tariff.currency if line.tariff is not None else "UAH"

        readings = await self.telemetry_repo.get_range_for_line(
            power_line_id=power_line_id,
            start_time=start_time,
            end_time=end_time,
            limit=5000,
        )
        if not readings:
            disp_e, e_unit = convert_energy(Decimal("0.0000"), effective_units)
            disp_p, p_unit = convert_power(Decimal("0.00"), effective_units)
            return TelemetrySummaryResponse(
                power_line_id=power_line_id,
                total_readings=0,
                interpolated_readings=0,
                buffered_readings=0,
                total_energy_kwh=Decimal("0.0000"),
                day_energy_kwh=Decimal("0.0000"),
                night_energy_kwh=Decimal("0.0000"),
                total_cost=Decimal("0.00"),
                avg_power_watts=Decimal("0.00"),
                peak_power_watts=Decimal("0.00"),
                currency=currency,
                unit_system=effective_units,
                energy_unit=e_unit,
                power_unit=p_unit,
                display_total_energy=disp_e,
                display_avg_power=disp_p,
                display_peak_power=disp_p,
            )

        total_kwh = sum((r.energy_delta_kwh for r in readings), Decimal("0.000000"))
        day_kwh = sum(
            (r.energy_delta_kwh for r in readings if r.tariff_zone == "DAY"),
            Decimal("0.000000"),
        )
        night_kwh = sum(
            (r.energy_delta_kwh for r in readings if r.tariff_zone == "NIGHT"),
            Decimal("0.000000"),
        )
        total_cost = sum((r.cost_delta for r in readings), Decimal("0.0000"))
        avg_power = sum((r.active_power for r in readings), Decimal("0.00")) / Decimal(
            len(readings)
        )
        peak_power = max(r.active_power for r in readings)

        disp_total_e, e_unit = convert_energy(total_kwh, effective_units)
        disp_avg_p, p_unit = convert_power(avg_power, effective_units)
        disp_peak_p, _ = convert_power(peak_power, effective_units)

        return TelemetrySummaryResponse(
            power_line_id=power_line_id,
            total_readings=len(readings),
            interpolated_readings=sum(1 for r in readings if r.is_interpolated),
            buffered_readings=sum(1 for r in readings if r.is_buffered),
            total_energy_kwh=total_kwh.quantize(Decimal("0.0001")),
            day_energy_kwh=day_kwh.quantize(Decimal("0.0001")),
            night_energy_kwh=night_kwh.quantize(Decimal("0.0001")),
            total_cost=total_cost.quantize(Decimal("0.01")),
            avg_power_watts=avg_power.quantize(Decimal("0.01")),
            peak_power_watts=peak_power.quantize(Decimal("0.01")),
            currency=currency,
            unit_system=effective_units,
            energy_unit=e_unit,
            power_unit=p_unit,
            display_total_energy=disp_total_e,
            display_avg_power=disp_avg_p,
            display_peak_power=disp_peak_p,
        )

    async def get_aggregated_series(
        self,
        user: User,
        power_line_id: uuid.UUID,
        granularity: Literal["hour", "day", "month"] = "hour",
        start_time: datetime | None = None,
        end_time: datetime | None = None,
    ) -> TelemetryAggregationResponse:
        """Агрегує часовий ряд споживання за годинами, добами або місяцями у часовому поясі користувача."""
        line = await self.line_service.get_user_line(power_line_id, user.id)
        currency = line.tariff.currency if line.tariff is not None else "UAH"
        readings = await self.telemetry_repo.get_range_for_line(
            power_line_id=power_line_id,
            start_time=start_time,
            end_time=end_time,
            limit=5000,
        )

        fmt_map = {
            "hour": "%Y-%m-%d %H:00",
            "day": "%Y-%m-%d",
            "month": "%Y-%m",
        }
        bucket_fmt = fmt_map[granularity]
        grouped: dict[str, list[TelemetryReading]] = defaultdict(list)

        for reading in readings:
            local_dt = to_user_local_time(reading.recorded_at, user.timezone)
            grouped[local_dt.strftime(bucket_fmt)].append(reading)

        _, energy_unit = convert_energy(Decimal(0), user.measurement_system)
        _, power_unit = convert_power(Decimal(0), user.measurement_system)

        buckets: list[TelemetryBucketRead] = []
        for label in sorted(grouped.keys()):
            items = grouped[label]
            tot_e = sum((r.energy_delta_kwh for r in items), Decimal("0.000000"))
            day_e = sum(
                (r.energy_delta_kwh for r in items if r.tariff_zone == "DAY"),
                Decimal("0.000000"),
            )
            night_e = sum(
                (r.energy_delta_kwh for r in items if r.tariff_zone == "NIGHT"),
                Decimal("0.000000"),
            )
            tot_c = sum((r.cost_delta for r in items), Decimal("0.0000"))
            avg_p = sum((r.active_power for r in items), Decimal("0.00")) / Decimal(
                len(items)
            )
            peak_p = max(r.active_power for r in items)
            disp_e, _ = convert_energy(tot_e, user.measurement_system)
            disp_peak, _ = convert_power(peak_p, user.measurement_system)

            buckets.append(
                TelemetryBucketRead(
                    bucket_label=label,
                    readings_count=len(items),
                    interpolated_count=sum(1 for r in items if r.is_interpolated),
                    total_energy_kwh=tot_e.quantize(Decimal("0.0001")),
                    day_energy_kwh=day_e.quantize(Decimal("0.0001")),
                    night_energy_kwh=night_e.quantize(Decimal("0.0001")),
                    total_cost=tot_c.quantize(Decimal("0.01")),
                    avg_power_watts=avg_p.quantize(Decimal("0.01")),
                    peak_power_watts=peak_p.quantize(Decimal("0.01")),
                    display_energy=disp_e,
                    display_peak_power=disp_peak,
                )
            )

        return TelemetryAggregationResponse(
            power_line_id=power_line_id,
            granularity=granularity,
            timezone=user.timezone,
            currency=currency,
            unit_system=user.measurement_system,
            energy_unit=energy_unit,
            power_unit=power_unit,
            buckets=buckets,
        )

    async def analyze_tariff_optimization(
        self,
        user: User,
        power_line_id: uuid.UUID,
        shift_percent: Decimal = Decimal(30),
        start_time: datetime | None = None,
        end_time: datetime | None = None,
    ) -> TariffOptimizationResponse:
        """Обчислює рентабельність двозонного тарифу та потенційну економію при зміщенні навантаження на ніч."""
        line = await self.line_service.get_user_line(power_line_id, user.id)
        tariff = line.tariff
        day_rate = tariff.day_rate_per_kwh if tariff else DEFAULT_DAY_RATE_UAH
        night_mult = tariff.night_multiplier if tariff else DEFAULT_NIGHT_MULTIPLIER
        night_rate = (day_rate * night_mult).quantize(Decimal("0.0001"))
        currency = tariff.currency if tariff else "UAH"

        readings = await self.telemetry_repo.get_range_for_line(
            power_line_id=power_line_id,
            start_time=start_time,
            end_time=end_time,
            limit=5000,
        )

        total_kwh = sum((r.energy_delta_kwh for r in readings), Decimal("0.000000"))
        day_kwh = sum(
            (r.energy_delta_kwh for r in readings if r.tariff_zone == "DAY"),
            Decimal("0.000000"),
        )
        night_kwh = sum(
            (r.energy_delta_kwh for r in readings if r.tariff_zone == "NIGHT"),
            Decimal("0.000000"),
        )
        actual_cost = sum((r.cost_delta for r in readings), Decimal("0.0000"))
        flat_cost = (total_kwh * day_rate).quantize(Decimal("0.01"))
        current_savings = max(Decimal("0.00"), flat_cost - actual_cost).quantize(
            Decimal("0.01")
        )

        shift_ratio = shift_percent / Decimal(100)
        shifted_kwh = day_kwh * shift_ratio
        projected_day_kwh = day_kwh - shifted_kwh
        projected_night_kwh = night_kwh + shifted_kwh
        projected_cost = (
            projected_day_kwh * day_rate + projected_night_kwh * night_rate
        ).quantize(Decimal("0.01"))
        additional_savings = max(
            Decimal("0.00"), actual_cost - projected_cost
        ).quantize(Decimal("0.01"))

        night_share = (
            (night_kwh / total_kwh) * Decimal(100) if total_kwh > 0 else Decimal("0.00")
        ).quantize(Decimal("0.01"))
        total_savings_pct = (
            ((flat_cost - projected_cost) / flat_cost) * Decimal(100)
            if flat_cost > 0
            else Decimal("0.00")
        ).quantize(Decimal("0.01"))

        if user.locale == "en":
            recommendation = (
                f"Night-zone share is {night_share}%. Shifting {shift_percent}% of daytime load "
                f"(water heater, washing machine, dishwasher) to 23:00–07:00 can save an additional "
                f"{additional_savings} {currency} (total {total_savings_pct}% vs single-zone rate)."
            )
        else:
            recommendation = (
                f"Частка нічного споживання становить {night_share}%. Перенесення {shift_percent}% "
                f"денного навантаження (бойлер, пральна або посудомийна машина) у зону 23:00–07:00 "
                f"дозволить додатково заощадити {additional_savings} {currency} "
                f"(загальна економія {total_savings_pct}% відносно однозонного тарифу)."
            )

        return TariffOptimizationResponse(
            power_line_id=power_line_id,
            currency=currency,
            total_energy_kwh=total_kwh.quantize(Decimal("0.0001")),
            day_energy_kwh=day_kwh.quantize(Decimal("0.0001")),
            night_energy_kwh=night_kwh.quantize(Decimal("0.0001")),
            night_share_pct=night_share,
            actual_cost=actual_cost.quantize(Decimal("0.01")),
            flat_single_zone_cost=flat_cost,
            current_two_zone_savings=current_savings,
            shift_percent=shift_percent,
            projected_cost_after_shift=projected_cost,
            additional_savings_after_shift=additional_savings,
            total_savings_pct=total_savings_pct,
            recommendation=recommendation,
        )

    async def check_offline_sensors(
        self,
        user: User,
        power_line_id: uuid.UUID | None = None,
        threshold_minutes: int = 15,
    ) -> SensorOfflineCheckResponse:
        """Перевіряє активні лінії на тривалу відсутність зв'язку з датчиком ESP32 (SENSOR_OFFLINE)."""
        if power_line_id is not None:
            lines: Sequence[PowerLine] = [
                await self.line_service.get_user_line(power_line_id, user.id)
            ]
        else:
            lines = await self.line_repo.get_by_user(user.id)

        now = datetime.now(UTC)
        cutoff = now - timedelta(minutes=threshold_minutes)
        offline_ids: list[uuid.UUID] = []

        for line in lines:
            if not line.is_active:
                continue
            last_seen = (
                self._ensure_utc(line.last_seen_at)
                if line.last_seen_at is not None
                else self._ensure_utc(line.created_at)
            )
            if last_seen < cutoff:
                offline_ids.append(line.id)
                silent_minutes = int((now - last_seen).total_seconds() // 60)
                await self.anomaly_repo.create(
                    power_line_id=line.id,
                    detected_at=now,
                    anomaly_type=AnomalyType.SENSOR_OFFLINE,
                    delta_power_watts=Decimal("0.00"),
                    peak_power_watts=Decimal("0.00"),
                )
                await self._emit_anomaly_notification(
                    line=line,
                    anomaly_type=AnomalyType.SENSOR_OFFLINE,
                    notification_type=NotificationType.SENSOR_OFFLINE,
                    delta_power=Decimal("0.00"),
                    peak_power=Decimal("0.00"),
                    extra_detail=f"Last seen {silent_minutes} min ago (threshold: {threshold_minutes} min).",
                )

        return SensorOfflineCheckResponse(
            checked_lines_count=len(lines),
            offline_lines_count=len(offline_ids),
            offline_line_ids=offline_ids,
            threshold_minutes=threshold_minutes,
        )

    async def create_profile(
        self, user_id: uuid.UUID, data: LoadProfileCreate
    ) -> LoadProfile:
        """Зберігає еталонний або історичний профіль навантаження у БД."""
        await self.line_service.get_user_line(data.power_line_id, user_id)
        return await self.profile_repo.create(**data.model_dump())

    async def list_profiles(
        self, user_id: uuid.UUID, power_line_id: uuid.UUID | None = None
    ) -> Sequence[LoadProfile]:
        """Повертає список збережених профілів навантаження."""
        return await self.profile_repo.get_by_user(
            user_id=user_id, power_line_id=power_line_id
        )

    async def replay_profile(
        self,
        profile_id: uuid.UUID,
        user_id: uuid.UUID,
        tariff_id: uuid.UUID | None = None,
    ) -> LoadProfileReplayResult:
        """Моделює витрати електроенергії шляхом повторного програвання збереженого профілю за обраним тарифом."""
        profile = await self.profile_repo.get_by_id(profile_id)
        if not profile:
            raise NotFoundException("Load profile not found")
        line = await self.line_service.get_user_line(profile.power_line_id, user_id)

        tariff = line.tariff
        if tariff_id is not None:
            tariff = await self.tariff_repo.get_by_id(tariff_id)
            if not tariff:
                raise NotFoundException("Tariff for replay simulation not found")

        total_kwh = Decimal("0.000000")
        day_kwh = Decimal("0.000000")
        night_kwh = Decimal("0.000000")
        total_cost = Decimal("0.0000")

        for item in profile.readings_payload:
            power_w = Decimal(str(item.get("active_power", 0)))
            duration_sec = Decimal(
                str(item.get("duration_sec", line.sampling_interval_sec))
            )
            hour_int = int(item.get("hour", 12))
            sim_time = time(hour=hour_int % 24, minute=0, second=0)
            zone, rate = TariffService.resolve_zone_and_rate(tariff, sim_time)
            kwh = (power_w / WATTS_PER_KILOWATT) * (duration_sec / SECONDS_PER_HOUR)
            total_kwh += kwh
            if zone == "NIGHT":
                night_kwh += kwh
            else:
                day_kwh += kwh
            total_cost += kwh * rate

        return LoadProfileReplayResult(
            profile_id=profile.id,
            profile_name=profile.name,
            simulated_samples=len(profile.readings_payload),
            total_energy_kwh=total_kwh.quantize(Decimal("0.0001")),
            day_energy_kwh=day_kwh.quantize(Decimal("0.0001")),
            night_energy_kwh=night_kwh.quantize(Decimal("0.0001")),
            simulated_total_cost=total_cost.quantize(Decimal("0.01")),
            currency=tariff.currency if tariff else "UAH",
        )
