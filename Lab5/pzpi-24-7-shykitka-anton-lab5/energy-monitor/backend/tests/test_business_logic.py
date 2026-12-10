"""Модульні тести розширеної бізнес-логіки, математичних методів та інтернаціоналізації (ЛР №3)."""

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.i18n import (
    build_anomaly_notification_message,
    build_budget_warning_message,
    convert_energy,
    convert_power,
    format_datetime_localized,
    to_user_local_time,
)
from app.modules.admin.schemas import CertificateGenerateRequest, SystemImportRequest
from app.modules.admin.service import AdminService
from app.modules.tariffs.models import Tariff
from app.modules.tariffs.service import TariffService
from app.modules.users.enums import MeasurementSystem


def test_unit_conversion_metric_and_imperial() -> None:
    """Перевіряє точність конвертації потужності (W <-> BTU/h) та енергії (kWh <-> kBTU)."""
    w_val, w_unit = convert_power(Decimal("1000.00"), MeasurementSystem.METRIC)
    assert w_val == Decimal("1000.00")
    assert w_unit == "W"

    btu_h, imp_p_unit = convert_power(Decimal("1000.00"), MeasurementSystem.IMPERIAL)
    assert btu_h == Decimal("3412.14")
    assert imp_p_unit == "BTU/h"

    kwh_val, kwh_unit = convert_energy(Decimal("2.5000"), MeasurementSystem.METRIC)
    assert kwh_val == Decimal("2.5000")
    assert kwh_unit == "kWh"

    kbtu_val, imp_e_unit = convert_energy(Decimal("2.5000"), MeasurementSystem.IMPERIAL)
    assert kbtu_val == Decimal("8.5304")
    assert imp_e_unit == "kBTU"


def test_timezone_aware_two_zone_tariff_resolution() -> None:
    """Перевіряє коректність визначення нічної зони 23:00–07:00 у часовому поясі Europe/Kyiv."""
    from datetime import time

    tariff = Tariff(
        name="День/Ніч",
        currency="UAH",
        day_rate_per_kwh=Decimal("4.3200"),
        night_multiplier=Decimal("0.5000"),
        night_start_time=time(23, 0, 0),
        night_end_time=time(7, 0, 0),
        is_two_zone=True,
    )

    # 21:30 UTC у Europe/Kyiv (UTC+2 взимку) = 23:30 місцевого часу -> NIGHT (2.16 грн)
    utc_late_evening = datetime(2026, 11, 15, 21, 30, 0, tzinfo=UTC)
    kyiv_dt = to_user_local_time(utc_late_evening, "Europe/Kyiv")
    zone, rate = TariffService.resolve_zone_and_rate(tariff, kyiv_dt.time())
    assert zone == "NIGHT"
    assert rate == Decimal("2.1600")

    # 10:00 UTC у Europe/Kyiv = 12:00 місцевого часу -> DAY (4.32 грн)
    utc_midday = datetime(2026, 11, 15, 10, 0, 0, tzinfo=UTC)
    kyiv_midday = to_user_local_time(utc_midday, "Europe/Kyiv")
    zone_day, rate_day = TariffService.resolve_zone_and_rate(tariff, kyiv_midday.time())
    assert zone_day == "DAY"
    assert rate_day == Decimal("4.3200")


def test_localized_messages_and_datetime_formatting() -> None:
    """Перевіряє локалізацію сповіщень бюджету, аномалій та форматування дати (uk / en)."""
    ts = datetime(2026, 11, 20, 14, 15, 0, tzinfo=UTC)
    formatted_uk = format_datetime_localized(ts, "Europe/Kyiv", "uk")
    formatted_en = format_datetime_localized(ts, "UTC", "en")
    assert formatted_uk.startswith("20.11.2026 16:15:00")
    assert formatted_en.startswith("2026-11-20 14:15:00")

    title_uk, body_uk = build_budget_warning_message(
        locale="uk",
        line_name="Квартира",
        utilization_pct=Decimal("82.5"),
        accumulated_cost=Decimal("1237.50"),
        limit_amount=Decimal("1500.00"),
        forecasted_cost=Decimal("1856.25"),
        currency="UAH",
        is_exceeded=False,
    )
    assert "82.5%" in title_uk
    assert "Квартира" in body_uk

    title_en, body_en = build_anomaly_notification_message(
        locale="en",
        line_name="Main Line",
        anomaly_type="POWER_SPIKE",
        delta_power=Decimal("2000.00"),
        peak_power=Decimal("2400.00"),
        unit_system=MeasurementSystem.IMPERIAL,
    )
    assert "BTU/h" in title_en
    assert "Label appliance" in body_en


def test_admin_export_checksum_determinism() -> None:
    """Перевіряє детермінованість SHA-256 контрольної суми пакета експорту/імпорту."""
    tariffs = [{"name": "День/Ніч", "day_rate_per_kwh": "4.3200"}]
    lines = [{"name": "Квартира", "device_uid": "ESP32-01"}]
    budgets = [{"year": 2026, "month": 11, "limit_amount": "1500.00"}]

    c1 = AdminService.compute_bundle_checksum(tariffs, lines, budgets)
    c2 = AdminService.compute_bundle_checksum(tariffs, lines, budgets)
    c3 = AdminService.compute_bundle_checksum(
        [{"name": "Інший", "day_rate_per_kwh": "4.3200"}], lines, budgets
    )
    assert len(c1) == 64
    assert c1 == c2
    assert c1 != c3


def test_tls_certificate_generation_and_inspection(tmp_path: Path) -> None:
    """Перевіряє генерацію та інспекцію локального X.509 TLS-сертифіката."""
    generated = AdminService.build_self_signed_certificate(
        data=CertificateGenerateRequest(
            common_name="test.energymon.localhost", valid_days=90
        ),
        certs_dir=tmp_path,
    )
    assert generated.filename == "test.energymon.localhost.pem"
    assert not generated.is_expired
    assert 88 <= generated.days_remaining <= 90
    assert len(generated.fingerprint_sha256) == 64

    inspected = AdminService.inspect_certificates(certs_dir=tmp_path)
    assert len(inspected) == 1
    assert inspected[0].fingerprint_sha256 == generated.fingerprint_sha256
    assert "test.energymon.localhost" in inspected[0].subject


def test_import_schema_requires_sha256() -> None:
    """Перевіряє, що імпорт неможливий без обов'язкової 64-символьної SHA-256 суми."""
    with pytest.raises(ValidationError):
        SystemImportRequest(tariffs=[{"name": "Без суми"}])  # type: ignore[call-arg]

    with pytest.raises(ValidationError):
        SystemImportRequest(tariffs=[], checksum_sha256="short_invalid_hash")


def test_sub_kopiyka_cost_accumulation_500w_5s_one_hour() -> None:
    """Перевіряє відсутність втрати точності при 500 Вт із кроком 5 с за 1 годину (720 кроків = 2.16 грн)."""
    power_w = Decimal(500)
    dt_hours = Decimal(5) / Decimal(3600)
    rate = Decimal("4.3200")

    raw_kwh = (power_w / Decimal(1000)) * dt_hours
    cost_delta = (raw_kwh * rate).quantize(Decimal("0.0001"))
    assert cost_delta == Decimal("0.0030")

    total_cost_1h = sum((cost_delta for _ in range(720)), Decimal("0.0000"))
    assert total_cost_1h.quantize(Decimal("0.01")) == Decimal("2.16")


@pytest.mark.asyncio
async def test_health_returns_503_when_db_degraded() -> None:
    """Перевіряє, що /api/v1/health повертає HTTP 503 при недоступності БД (degraded)."""
    from fastapi import Response
    from sqlalchemy.exc import SQLAlchemyError

    from app.modules.health.router import health_check

    class FailingSession:
        async def execute(self, *_args: object, **_kwargs: object) -> None:
            raise SQLAlchemyError("DB unreachable")

    resp = Response()
    body = await health_check(session=FailingSession(), response=resp)  # type: ignore[arg-type]
    assert body.status == "degraded"
    assert body.database.startswith("unhealthy")
    assert resp.status_code == 503
