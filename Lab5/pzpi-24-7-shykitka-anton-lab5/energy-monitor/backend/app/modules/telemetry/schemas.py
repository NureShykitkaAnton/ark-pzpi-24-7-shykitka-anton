"""Pydantic-схеми для прийому пакетів від ESP32, вибірки графіків та програвання профілів."""

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.types import UUID7
from app.modules.users.enums import MeasurementSystem


class TelemetrySampleInput(BaseModel):
    """Одиничний вимір від мікроконтролера ESP32 або з його кільцевого RAM-буфера."""

    recorded_at: datetime
    voltage_rms: Decimal = Field(ge=Decimal(0), le=Decimal(1000))
    current_rms: Decimal = Field(ge=Decimal(0), le=Decimal(500))
    active_power: Decimal | None = Field(
        default=None,
        ge=Decimal(0),
        description="Активна потужність P (Вт); якщо не передана — обчислюється як U_rms * I_rms * cos(phi)",
    )
    power_factor: Decimal = Field(
        default=Decimal("0.980"), ge=Decimal(0), le=Decimal(1)
    )
    is_buffered: bool = Field(
        default=False,
        description="Ознака того, що пакет був збережений у RAM-буфері ESP32 під час обриву зв'язку",
    )


class TelemetryIngestRequest(BaseModel):
    """Пакетний запит на завантаження телеметрії від IoT-клієнта або симулятора."""

    power_line_id: UUID7 | None = Field(
        default=None,
        description="Ідентифікатор лінії (необов'язковий при автентифікації через X-Device-Token)",
    )
    samples: list[TelemetrySampleInput] = Field(min_length=1, max_length=500)


class TelemetryReadingRead(BaseModel):
    """Схема одного збереженого відліку телеметрії."""

    id: UUID7
    power_line_id: UUID7
    recorded_at: datetime
    voltage_rms: Decimal
    current_rms: Decimal
    active_power: Decimal
    power_factor: Decimal
    energy_delta_kwh: Decimal
    tariff_zone: str
    cost_delta: Decimal
    is_buffered: bool
    is_interpolated: bool
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class TelemetryIngestResponse(BaseModel):
    """Підсумок обробки пакета телеметрії сервером."""

    ingested_count: int
    interpolated_gaps_count: int
    anomalies_detected_count: int
    readings: list[TelemetryReadingRead]


class TelemetrySummaryResponse(BaseModel):
    """Агрегована статистика споживання та якості даних за обраний період (з підтримкою i18n)."""

    power_line_id: UUID7
    total_readings: int
    interpolated_readings: int
    buffered_readings: int
    total_energy_kwh: Decimal
    day_energy_kwh: Decimal
    night_energy_kwh: Decimal
    total_cost: Decimal
    avg_power_watts: Decimal
    peak_power_watts: Decimal
    currency: str = "UAH"
    unit_system: MeasurementSystem = MeasurementSystem.METRIC
    energy_unit: str = "kWh"
    power_unit: str = "W"
    display_total_energy: Decimal = Decimal("0.0000")
    display_avg_power: Decimal = Decimal("0.00")
    display_peak_power: Decimal = Decimal("0.00")


class TelemetryBucketRead(BaseModel):
    """Агрегований інтервал споживання (година, доба або місяць) у часовому поясі користувача."""

    bucket_label: str
    readings_count: int
    interpolated_count: int
    total_energy_kwh: Decimal
    day_energy_kwh: Decimal
    night_energy_kwh: Decimal
    total_cost: Decimal
    avg_power_watts: Decimal
    peak_power_watts: Decimal
    display_energy: Decimal
    display_peak_power: Decimal


class TelemetryAggregationResponse(BaseModel):
    """Результат часової агрегації телеметрії за годинами, добами або місяцями."""

    power_line_id: UUID7
    granularity: Literal["hour", "day", "month"]
    timezone: str
    currency: str
    unit_system: MeasurementSystem
    energy_unit: str
    power_unit: str
    buckets: list[TelemetryBucketRead]


class TariffOptimizationResponse(BaseModel):
    """Математична оцінка ефективності двозонного тарифу та потенційної економії."""

    power_line_id: UUID7
    currency: str
    total_energy_kwh: Decimal
    day_energy_kwh: Decimal
    night_energy_kwh: Decimal
    night_share_pct: Decimal
    actual_cost: Decimal
    flat_single_zone_cost: Decimal
    current_two_zone_savings: Decimal
    shift_percent: Decimal
    projected_cost_after_shift: Decimal
    additional_savings_after_shift: Decimal
    total_savings_pct: Decimal
    recommendation: str


class SensorOfflineCheckResponse(BaseModel):
    """Результат перевірки доступності датчиків ESP32 (виявлення SENSOR_OFFLINE)."""

    checked_lines_count: int
    offline_lines_count: int
    offline_line_ids: list[UUID7]
    threshold_minutes: int


class LoadProfileCreate(BaseModel):
    """Схема збереження профілю навантаження для ретроспективного аналізу."""

    power_line_id: UUID7
    name: str = Field(min_length=2, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    readings_payload: list[dict[str, Any]] = Field(min_length=1)


class LoadProfileRead(BaseModel):
    """Схема читання збереженого профілю навантаження."""

    id: UUID7
    power_line_id: UUID7
    name: str
    description: str | None = None
    readings_payload: list[dict[str, Any]]
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class LoadProfileReplayRequest(BaseModel):
    """Параметри повторного програвання профілю за альтернативним тарифом."""

    tariff_id: UUID7 | None = None


class LoadProfileReplayResult(BaseModel):
    """Результат моделювання витрат під час повторного програвання профілю."""

    profile_id: UUID7
    profile_name: str
    simulated_samples: int
    total_energy_kwh: Decimal
    day_energy_kwh: Decimal
    night_energy_kwh: Decimal
    simulated_total_cost: Decimal
    currency: str
