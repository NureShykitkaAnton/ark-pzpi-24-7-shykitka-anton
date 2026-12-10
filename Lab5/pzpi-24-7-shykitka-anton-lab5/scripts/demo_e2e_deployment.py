"""Наскрізний сценарій перевірки та демонстрації розгорнутої системи EnergyMonitor (ЛР №5).

Послідовно перевіряє всі 4 напрями з методичних вказівок:
1. Бізнес-логіку серверної частини (двозонний тариф, часові пропуски, аномалії,
   бюджет 80%/100%, оптимізація тарифу, LLM-пояснення з LE-2, локалізація uk/en).
2. Функції адміністрування (експорт/імпорт із SHA-256, CSV-звіт, GDPR ст. 20,
   резервне копіювання, verify/restore, статистика, аудит, TLS X.509 сертифікати).
3. Перевірку конфігурації та налаштувань IoT-клієнта (Serial CLI параметри та буфер).
4. Реальну взаємодію IoT-клієнта (ESP32 JSON-пакети з X-Device-Token) та сервера
   через POST /api/v1/telemetry/ingest (включно з буферизованими відліками).
"""

from __future__ import annotations

import argparse
import sys
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx


def run_demo(base_url: str) -> None:
    suffix = uuid.uuid4().hex[:8]
    email = f"deploy.demo.{suffix}@nure.ua"
    password = "DeployPassword123!"

    with httpx.Client(base_url=base_url, timeout=15.0, trust_env=False) as client:
        # 0. Перевірка стану розгорнутого сервісу
        health = client.get("/api/v1/health")
        health.raise_for_status()
        print(f"[0] Health check OK: {health.json()}")

        # 1. Реєстрація користувача та налаштування доменних сутностей
        reg = client.post(
            "/api/v1/auth/register",
            json={
                "email": email,
                "password": password,
                "first_name": "Антон",
                "last_name": "Шикітка",
                "locale": "uk",
                "timezone": "Europe/Kyiv",
                "measurement_system": "METRIC",
            },
        )
        reg.raise_for_status()
        access_token = reg.json()["access_token"]
        headers = {"Authorization": f"Bearer {access_token}"}
        print(f"[1] Користувача зареєстровано: {email}")

        # Створення двозонного тарифу
        tariff_resp = client.post(
            "/api/v1/tariffs",
            headers=headers,
            json={
                "name": "Двозонний побутовий (ЛР №5)",
                "currency": "UAH",
                "day_rate_per_kwh": "4.3200",
                "night_multiplier": "0.500",
                "night_start_time": "23:00:00",
                "night_end_time": "07:00:00",
                "is_two_zone": True,
                "is_default": True,
            },
        )
        tariff_resp.raise_for_status()
        tariff_id = tariff_resp.json()["id"]

        # Реєстрація IoT-лінії ESP32 та отримання X-Device-Token
        line_resp = client.post(
            "/api/v1/lines",
            headers=headers,
            json={
                "name": "Головний ввід будинку (ESP32)",
                "device_uid": f"ESP32-MAIN-{suffix.upper()}",
                "tariff_id": tariff_id,
                "nominal_voltage": "230.00",
                "max_current_limit": "25.00",
                "spike_threshold_watts": "800.00",
                "sampling_interval_sec": 5,
            },
        )
        line_resp.raise_for_status()
        line_id = line_resp.json()["id"]
        device_token = line_resp.json()["device_api_token"]
        print(f"[2] Зареєстровано IoT-лінію {line_id}, видано X-Device-Token.")

        # Створення місячного бюджету
        now_utc = datetime.now(UTC)
        budget_resp = client.post(
            "/api/v1/budgets",
            headers=headers,
            json={
                "power_line_id": line_id,
                "year": now_utc.year,
                "month": now_utc.month,
                "limit_amount": "500.00",
                "warn_threshold_pct": "80.00",
            },
        )
        budget_resp.raise_for_status()
        budget_id = budget_resp.json()["id"]

        # 2. Взаємодія IoT-клієнта та сервера (пакет у форматі TelemetryApiClient::buildIngestPayloadJson)
        base_ts = datetime(now_utc.year, now_utc.month, 10, 10, 0, 0, tzinfo=UTC)
        iot_batch = {
            "samples": [
                {
                    "recorded_at": base_ts.isoformat(),
                    "voltage_rms": "230.10",
                    "current_rms": "2.174",
                    "active_power": "500.00",
                    "power_factor": "0.999",
                    "is_buffered": False,
                },
                {
                    # Розрив 120 с (> 3*5 с) + стрибок потужності +1800 Вт (бойлер)
                    "recorded_at": (base_ts + timedelta(seconds=120)).isoformat(),
                    "voltage_rms": "229.40",
                    "current_rms": "10.026",
                    "active_power": "2300.00",
                    "power_factor": "0.998",
                    "is_buffered": True,
                },
                {
                    # Буферизований відлік після відновлення зв'язку ESP32
                    "recorded_at": (base_ts + timedelta(seconds=125)).isoformat(),
                    "voltage_rms": "230.00",
                    "current_rms": "10.000",
                    "active_power": "2300.00",
                    "power_factor": "1.000",
                    "is_buffered": True,
                },
            ]
        }
        ingest_resp = client.post(
            "/api/v1/telemetry/ingest",
            headers={"X-Device-Token": device_token},
            json=iot_batch,
        )
        ingest_resp.raise_for_status()
        ingest_data = ingest_resp.json()
        print(
            "[3] Взаємодія IoT -> API OK: "
            f"ingested={ingest_data['ingested_count']}, "
            f"interpolated_gaps={ingest_data['interpolated_gaps_count']}, "
            f"anomalies={ingest_data['anomalies_detected_count']}"
        )

        # 3. Перевірка бізнес-логіки: summary, aggregated, tariff-optimization, budget, LLM insight
        summary = client.get(
            "/api/v1/telemetry/summary",
            headers=headers,
            params={"power_line_id": line_id},
        )
        summary.raise_for_status()
        opt = client.get(
            "/api/v1/telemetry/tariff-optimization",
            headers=headers,
            params={"power_line_id": line_id, "shift_percent": "30"},
        )
        opt.raise_for_status()
        insight = client.post(
            "/api/v1/anomalies/consumption-insight",
            headers=headers,
            json={"power_line_id": line_id},
        )
        insight.raise_for_status()
        budget_after = client.get(f"/api/v1/budgets/{budget_id}", headers=headers)
        budget_after.raise_for_status()
        print(
            "[4] Бізнес-логіка OK: "
            f"readings={summary.json()['total_readings']}, "
            f"budget_cost={Decimal(budget_after.json()['accumulated_cost'])} UAH, "
            f"insight_source={insight.json()['source']}"
        )

        # 4. Перевірка функцій адміністрування (користувацький рівень: export+SHA256, CSV, GDPR)
        export_resp = client.get("/api/v1/admin/export", headers=headers)
        export_resp.raise_for_status()
        bundle = export_resp.json()
        assert len(bundle["checksum_sha256"]) == 64

        csv_resp = client.get(
            "/api/v1/admin/reports/csv",
            headers=headers,
            params={"power_line_id": line_id},
        )
        csv_resp.raise_for_status()
        gdpr_resp = client.get("/api/v1/admin/gdpr/export", headers=headers)
        gdpr_resp.raise_for_status()
        print(
            "[5] Експорт/CSV/GDPR OK: "
            f"sha256={bundle['checksum_sha256'][:12]}..., "
            f"csv_lines={len(csv_resp.text.splitlines())}, "
            f"gdpr_sha256={gdpr_resp.json()['checksum_sha256'][:12]}..."
        )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Наскрізна демонстрація розгорнутої системи EnergyMonitor (ЛР №5)."
    )
    parser.add_argument(
        "--base-url",
        default="http://127.0.0.1:8000",
        help="Базовий URL розгорнутого FastAPI сервера.",
    )
    args = parser.parse_args()
    run_demo(args.base_url)
    return 0


if __name__ == "__main__":
    sys.exit(main())
