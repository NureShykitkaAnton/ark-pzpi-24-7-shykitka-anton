"""Комплексне функціональне тестування БД та REST API системи EnergyMonitor (ЛР №2)."""

import json
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, insert, select, update

from app.cli.restore_backup import restore_database_from_file
from app.core.config import settings
from app.modules.anomalies.models import AnomalyEvent
from app.modules.notifications.models import Notification
from app.modules.telemetry.models import TelemetryReading
from app.modules.users.enums import UserRole
from app.modules.users.models import User
from tests.conftest import TestSessionLocal


@pytest.mark.asyncio
async def test_health_check(async_client: AsyncClient) -> None:
    """Перевірка доступності сервера та з'єднання з БД."""
    resp = await async_client.get("/api/v1/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "healthy"
    assert body["database"] == "connected"


@pytest.mark.asyncio
async def test_full_energy_monitor_workflow(async_client: AsyncClient) -> None:
    """Наскрізний тест: реєстрація -> тариф -> лінія ESP32 -> бюджет -> телеметрія -> аномалії -> LLM."""
    suffix = uuid.uuid4().hex[:8]
    # 1. Реєстрація користувача
    reg_resp = await async_client.post(
        "/api/v1/auth/register",
        json={
            "email": f"anton.shykitka.{suffix}@nure.ua",
            "password": "StrongPassword123!",
            "first_name": "Антон",
            "last_name": "Шикітка",
            "locale": "uk",
            "timezone": "Europe/Kyiv",
        },
    )
    assert reg_resp.status_code == 201
    token = reg_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # 2. Створення двозонного тарифу «День/Ніч»
    tariff_resp = await async_client.post(
        "/api/v1/tariffs",
        headers=headers,
        json={
            "name": "Двозонний тариф (День/Ніч)",
            "currency": "UAH",
            "day_rate_per_kwh": "4.3200",
            "night_multiplier": "0.5000",
            "night_start_time": "23:00:00",
            "night_end_time": "07:00:00",
            "is_two_zone": True,
            "is_default": True,
        },
    )
    assert tariff_resp.status_code == 201
    tariff_id = tariff_resp.json()["id"]

    # 3. Створення лінії живлення та реєстрація датчика ESP32
    line_resp = await async_client.post(
        "/api/v1/lines",
        headers=headers,
        json={
            "name": "Головний ввід квартири",
            "description": "Щиток DIN-рейка, ESP32 + SCT-013",
            "device_uid": f"ESP32-{suffix.upper()}",
            "tariff_id": tariff_id,
            "nominal_voltage": "230.00",
            "max_current_limit": "25.00",
            "spike_threshold_watts": "800.00",
            "sampling_interval_sec": 5,
        },
    )
    assert line_resp.status_code == 201
    line_data = line_resp.json()
    line_id = line_data["id"]
    device_token = line_data["device_api_token"]
    assert device_token.startswith("em_iot_")

    # 4. Встановлення місячного бюджету на листопад 2026
    budget_resp = await async_client.post(
        "/api/v1/budgets",
        headers=headers,
        json={
            "power_line_id": line_id,
            "year": 2026,
            "month": 11,
            "limit_amount": "1500.00",
            "warn_threshold_pct": "80.00",
        },
    )
    assert budget_resp.status_code == 201
    budget_id = budget_resp.json()["id"]

    # 5. Відправка пакета телеметрії від ESP32 за X-Device-Token (включно зі стрибком потужності та пропуском часу)
    ingest_resp = await async_client.post(
        "/api/v1/telemetry/ingest",
        headers={"X-Device-Token": device_token},
        json={
            "samples": [
                {
                    "recorded_at": "2026-11-05T21:00:00Z",
                    "voltage_rms": "229.50",
                    "current_rms": "1.500",
                    "power_factor": "0.980",
                    "is_buffered": False,
                },
                {
                    "recorded_at": "2026-11-05T21:00:05Z",
                    "voltage_rms": "228.10",
                    "current_rms": "10.800",
                    "power_factor": "0.990",
                    "is_buffered": False,
                },
                {
                    "recorded_at": "2026-11-05T21:00:30Z",
                    "voltage_rms": "230.00",
                    "current_rms": "2.100",
                    "power_factor": "0.980",
                    "is_buffered": True,
                },
            ]
        },
    )
    assert ingest_resp.status_code == 201
    ingest_data = ingest_resp.json()
    assert ingest_data["ingested_count"] == 3
    assert ingest_data["interpolated_gaps_count"] == 1
    assert ingest_data["anomalies_detected_count"] >= 2

    # 6. Отримання агрегованої статистики споживання
    summary_resp = await async_client.get(
        "/api/v1/telemetry/summary",
        headers=headers,
        params={"power_line_id": line_id},
    )
    assert summary_resp.status_code == 200
    summary = summary_resp.json()
    assert summary["total_readings"] == 4
    assert summary["interpolated_readings"] == 1
    assert summary["buffered_readings"] == 1

    # 7. Перевірка оновлення місячного бюджету
    budget_check = await async_client.get(
        f"/api/v1/budgets/{budget_id}", headers=headers
    )
    assert budget_check.status_code == 200
    assert float(budget_check.json()["consumed_kwh"]) > 0

    # 8. Перевірка зафіксованих аномалій, маркування приладу та генерація пояснення від LLM
    anom_resp = await async_client.get(
        "/api/v1/anomalies",
        headers=headers,
        params={"power_line_id": line_id},
    )
    assert anom_resp.status_code == 200
    anomalies = anom_resp.json()
    assert len(anomalies) >= 2
    spike_anomaly = next(a for a in anomalies if a["anomaly_type"] == "POWER_SPIKE")
    anomaly_id = spike_anomaly["id"]

    label_resp = await async_client.patch(
        f"/api/v1/anomalies/{anomaly_id}/label",
        headers=headers,
        json={"user_appliance_label": "Бойлер 2.2 кВт", "is_acknowledged": True},
    )
    assert label_resp.status_code == 200
    assert label_resp.json()["user_appliance_label"] == "Бойлер 2.2 кВт"

    explain_resp = await async_client.post(
        f"/api/v1/anomalies/{anomaly_id}/explain",
        headers=headers,
        json={"locale": "uk"},
    )
    assert explain_resp.status_code == 200
    assert "ΔP =" in explain_resp.json()["llm_explanation"]

    # 9. Збереження та повторне програвання профілю навантаження
    profile_resp = await async_client.post(
        "/api/v1/telemetry/profiles",
        headers=headers,
        json={
            "power_line_id": line_id,
            "name": "Вечірній та нічний профіль бойлера",
            "readings_payload": [
                {"hour": 19, "active_power": 2000, "duration_sec": 3600},
                {"hour": 2, "active_power": 2000, "duration_sec": 3600},
            ],
        },
    )
    assert profile_resp.status_code == 201
    profile_id = profile_resp.json()["id"]

    replay_resp = await async_client.post(
        f"/api/v1/telemetry/profiles/{profile_id}/replay",
        headers=headers,
        json={"tariff_id": tariff_id},
    )
    assert replay_resp.status_code == 200
    replay_data = replay_resp.json()
    assert float(replay_data["total_energy_kwh"]) == 4.0
    assert float(replay_data["day_energy_kwh"]) == 2.0
    assert float(replay_data["night_energy_kwh"]) == 2.0
    # 2 кВт·год * 4.32 + 2 кВт·год * 2.16 = 8.64 + 4.32 = 12.96 грн
    assert float(replay_data["simulated_total_cost"]) == 12.96

    # 10. Реєстрація push-токена мобільного клієнта (FCM/APNs) та перевірка сповіщень
    push_resp = await async_client.post(
        "/api/v1/notifications/push-tokens",
        headers=headers,
        json={
            "platform": "ANDROID",
            "device_token": f"fcm_test_token_{suffix}_1234567890abcdef",
            "device_name": "Pixel 8 Pro",
        },
    )
    assert push_resp.status_code == 201
    assert push_resp.json()["platform"] == "ANDROID"

    # 11. Перевірка розширеної бізнес-логіки ЛР №3: агрегація, оптимізація тарифу, LLM-інсайт та сповіщення
    agg_resp = await async_client.get(
        "/api/v1/telemetry/aggregated",
        headers=headers,
        params={"power_line_id": line_id, "granularity": "hour"},
    )
    assert agg_resp.status_code == 200
    assert len(agg_resp.json()["buckets"]) >= 1

    opt_resp = await async_client.get(
        "/api/v1/telemetry/tariff-optimization",
        headers=headers,
        params={"power_line_id": line_id, "shift_percent": "30"},
    )
    assert opt_resp.status_code == 200
    assert "recommendation" in opt_resp.json()

    insight_resp = await async_client.post(
        "/api/v1/anomalies/consumption-insight",
        headers=headers,
        json={"power_line_id": line_id, "locale": "uk"},
    )
    assert insight_resp.status_code == 200
    assert insight_resp.json()["source"] in {"llm", "heuristic"}
    assert "LE-2" in insight_resp.json()["disclaimer"]

    # Автоматичні сповіщення про стрибок потужності мають з'явитися після ingest
    notif_resp = await async_client.get("/api/v1/notifications", headers=headers)
    assert notif_resp.status_code == 200
    assert len(notif_resp.json()) >= 1

    # 12. Експорт конфігурації з перевіркою контрольної суми SHA-256, CSV-звіт та GDPR-експорт
    export_resp = await async_client.get("/api/v1/admin/export", headers=headers)
    assert export_resp.status_code == 200
    assert len(export_resp.json()["checksum_sha256"]) == 64

    csv_resp = await async_client.get(
        "/api/v1/admin/reports/csv",
        headers=headers,
        params={"power_line_id": line_id},
    )
    assert csv_resp.status_code == 200
    assert "text/csv" in csv_resp.headers["content-type"]
    assert "timestamp_utc" in csv_resp.text

    gdpr_resp = await async_client.get("/api/v1/admin/gdpr/export", headers=headers)
    assert gdpr_resp.status_code == 200
    assert gdpr_resp.json()["profile"]["email"].startswith("anton.shykitka.")
    assert len(gdpr_resp.json()["checksum_sha256"]) == 64


@pytest.mark.asyncio
async def test_rounding_500w_5s_and_import_sha256_and_full_backup_restore(
    async_client: AsyncClient,
) -> None:
    """Регресійний тест зауважень ЛР №3: 500 Вт × 5 с × 720 = 2.16 грн, обов'язковий SHA-256 імпорту та повний restore."""
    suffix = uuid.uuid4().hex[:8]
    email = f"admin.verify.{suffix}@nure.ua"

    reg_resp = await async_client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "password": "StrongPassword123!",
            "first_name": "Адмін",
            "last_name": "Тест",
            "locale": "uk",
            "timezone": "Europe/Kyiv",
        },
    )
    assert reg_resp.status_code == 201
    token = reg_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Підвищуємо тестового користувача до адміністратора для перевірки backup/restore
    async with TestSessionLocal() as session:
        await session.execute(
            update(User)
            .where(User.email == email)
            .values(role=UserRole.ADMIN, is_superuser=True)
        )
        await session.commit()

    tariff_resp = await async_client.post(
        "/api/v1/tariffs",
        headers=headers,
        json={
            "name": "Тестовий тариф 4.32",
            "currency": "UAH",
            "day_rate_per_kwh": "4.3200",
            "night_multiplier": "0.5000",
            "night_start_time": "23:00:00",
            "night_end_time": "07:00:00",
            "is_two_zone": True,
            "is_default": True,
        },
    )
    assert tariff_resp.status_code == 201
    tariff_id = tariff_resp.json()["id"]

    line_resp = await async_client.post(
        "/api/v1/lines",
        headers=headers,
        json={
            "name": "Лінія 500 Вт",
            "device_uid": f"ESP32-RND-{suffix.upper()}",
            "tariff_id": tariff_id,
            "nominal_voltage": "230.00",
            "max_current_limit": "25.00",
            "spike_threshold_watts": "1500.00",
            "sampling_interval_sec": 5,
        },
    )
    assert line_resp.status_code == 201
    line_id = line_resp.json()["id"]
    device_token = line_resp.json()["device_api_token"]

    budget_resp = await async_client.post(
        "/api/v1/budgets",
        headers=headers,
        json={
            "power_line_id": line_id,
            "year": 2026,
            "month": 11,
            "limit_amount": "100.00",
            "warn_threshold_pct": "80.00",
        },
    )
    assert budget_resp.status_code == 201
    budget_id = budget_resp.json()["id"]

    # 1. Навантаження 500 Вт із кроком 5 с протягом 1 години (720 відліків = 2 пакети по 360)
    # 10:00..11:00 UTC = 12:00..13:00 Europe/Kyiv (денна зона 4.32 грн/кВт·год)
    base_ts = datetime(2026, 11, 10, 10, 0, 0, tzinfo=UTC)
    for batch_idx in range(2):
        samples = [
            {
                "recorded_at": (
                    base_ts + timedelta(seconds=5 * (batch_idx * 360 + i))
                ).isoformat(),
                "voltage_rms": "230.00",
                "current_rms": "2.174",
                "active_power": "500.00",
                "power_factor": "1.000",
                "is_buffered": False,
            }
            for i in range(360)
        ]
        ing = await async_client.post(
            "/api/v1/telemetry/ingest",
            headers={"X-Device-Token": device_token},
            json={"samples": samples},
        )
        assert ing.status_code == 201

    # Очікуємо рівно 2.16 грн (а не 0.00 грн!)
    budget_after = await async_client.get(
        f"/api/v1/budgets/{budget_id}", headers=headers
    )
    assert budget_after.status_code == 200
    assert Decimal(budget_after.json()["accumulated_cost"]) == Decimal("2.16")

    summary_after = await async_client.get(
        "/api/v1/telemetry/summary",
        headers=headers,
        params={"power_line_id": line_id},
    )
    assert summary_after.status_code == 200
    assert summary_after.json()["total_readings"] == 720
    assert Decimal(summary_after.json()["total_cost"]) == Decimal("2.16")

    # 2. Перевірка обов'язковості SHA-256 при імпорті
    export_resp = await async_client.get("/api/v1/admin/export", headers=headers)
    assert export_resp.status_code == 200
    bundle = export_resp.json()

    # Без checksum_sha256 -> 422 Unprocessable Entity
    bad_no_hash = await async_client.post(
        "/api/v1/admin/import",
        headers=headers,
        json={"tariffs": bundle["tariffs"]},
    )
    assert bad_no_hash.status_code == 422

    # Зіпсований checksum_sha256 -> 400 Bad Request
    bad_wrong_hash = await async_client.post(
        "/api/v1/admin/import",
        headers=headers,
        json={
            "tariffs": bundle["tariffs"],
            "power_lines": bundle["power_lines"],
            "budgets": bundle["budgets"],
            "checksum_sha256": "0" * 64,
        },
    )
    assert bad_wrong_hash.status_code == 400

    # Валідний SHA-256 -> 200 OK
    ok_import = await async_client.post(
        "/api/v1/admin/import",
        headers=headers,
        json={
            "tariffs": bundle["tariffs"],
            "power_lines": bundle["power_lines"],
            "budgets": bundle["budgets"],
            "checksum_sha256": bundle["checksum_sha256"],
        },
    )
    assert ok_import.status_code == 200
    assert ok_import.json()["integrity_verified"] is True

    # 3. Повне резервне копіювання -> зміна даних -> повне відновлення (dry_run=False)
    bkp_resp = await async_client.post("/api/v1/admin/backups", headers=headers)
    assert bkp_resp.status_code == 201
    backup_id = bkp_resp.json()["id"]

    verify_resp = await async_client.post(
        f"/api/v1/admin/backups/{backup_id}/verify", headers=headers
    )
    assert verify_resp.status_code == 200
    assert verify_resp.json()["status"] == "VERIFIED"

    # Псуємо назву тарифу, видаляємо бюджет та лінію живлення (каскадно з телеметрією)
    patch_t = await async_client.patch(
        f"/api/v1/tariffs/{tariff_id}",
        headers=headers,
        json={"name": "ЗІПСОВАНА НАЗВА"},
    )
    assert patch_t.status_code == 200
    del_b = await async_client.delete(f"/api/v1/budgets/{budget_id}", headers=headers)
    assert del_b.status_code == 204
    del_ln = await async_client.delete(f"/api/v1/lines/{line_id}", headers=headers)
    assert del_ln.status_code == 204

    restore_resp = await async_client.post(
        f"/api/v1/admin/backups/{backup_id}/restore",
        headers=headers,
        json={"dry_run": False},
    )
    assert restore_resp.status_code == 200
    restored_counts = restore_resp.json()["restored_records"]
    assert restored_counts["users"] >= 1
    assert restored_counts["tariffs"] >= 1
    assert restored_counts["power_lines"] >= 1
    assert restored_counts["budgets"] >= 1
    assert restored_counts["telemetry_readings"] >= 720

    # Перевіряємо, що тариф повернув оригінальну назву, а видалений бюджет відновлено
    t_restored = await async_client.get(f"/api/v1/tariffs/{tariff_id}", headers=headers)
    assert t_restored.status_code == 200
    assert t_restored.json()["name"] == "Тестовий тариф 4.32"

    b_restored = await async_client.get(f"/api/v1/budgets/{budget_id}", headers=headers)
    assert b_restored.status_code == 200
    assert Decimal(b_restored.json()["accumulated_cost"]) == Decimal("2.16")

    # Старий X-Device-Token ESP32 продовжує працювати після відновлення видаленої лінії
    after_restore_ts = (base_ts + timedelta(seconds=721 * 5)).isoformat()
    ingest_after_restore = await async_client.post(
        "/api/v1/telemetry/ingest",
        headers={"X-Device-Token": device_token},
        json={
            "samples": [
                {
                    "recorded_at": after_restore_ts,
                    "voltage_rms": "220.00",
                    "current_rms": "2.273",
                    "active_power": "500.00",
                    "power_factor": "1.000",
                }
            ]
        },
    )
    assert ingest_after_restore.status_code == 201

    # Перевипуск токена пристрою (переприв'язка ESP32) анулює старий і активує новий
    regen_resp = await async_client.post(
        f"/api/v1/lines/{line_id}/regenerate-token", headers=headers
    )
    assert regen_resp.status_code == 200
    new_device_token = regen_resp.json()["device_api_token"]
    assert new_device_token != device_token

    old_tok_resp = await async_client.post(
        "/api/v1/telemetry/ingest",
        headers={"X-Device-Token": device_token},
        json={
            "samples": [
                {
                    "recorded_at": (base_ts + timedelta(seconds=722 * 5)).isoformat(),
                    "voltage_rms": "220.00",
                    "current_rms": "2.273",
                    "active_power": "500.00",
                    "power_factor": "1.000",
                }
            ]
        },
    )
    assert old_tok_resp.status_code == 401

    new_tok_resp = await async_client.post(
        "/api/v1/telemetry/ingest",
        headers={"X-Device-Token": new_device_token},
        json={
            "samples": [
                {
                    "recorded_at": (base_ts + timedelta(seconds=722 * 5)).isoformat(),
                    "voltage_rms": "220.00",
                    "current_rms": "2.273",
                    "active_power": "500.00",
                    "power_factor": "1.000",
                }
            ]
        },
    )
    assert new_tok_resp.status_code == 201


@pytest.mark.asyncio
async def test_cli_restore_deleted_user_and_modified_telemetry_anomalies_notifications(
    async_client: AsyncClient,
) -> None:
    """Перевіряє: 1) оновлення змінених полів телеметрії/аномалій/сповіщень при restore;
    2) CLI-відновлення фактично видаленого користувача напряму з JSON-файлу резервної копії.
    """
    suffix = uuid.uuid4().hex[:8]
    admin_email = f"cli.admin.{suffix}@nure.ua"
    victim_email = f"cli.victim.{suffix}@nure.ua"
    victim_password = "VictimPassword123!"

    reg_admin = await async_client.post(
        "/api/v1/auth/register",
        json={
            "email": admin_email,
            "password": "AdminPassword123!",
            "first_name": "Адмін",
            "last_name": "Клі",
        },
    )
    assert reg_admin.status_code == 201
    admin_headers = {"Authorization": f"Bearer {reg_admin.json()['access_token']}"}
    async with TestSessionLocal() as session:
        await session.execute(
            update(User)
            .where(User.email == admin_email)
            .values(role=UserRole.ADMIN, is_superuser=True)
        )
        await session.commit()

    reg_victim = await async_client.post(
        "/api/v1/auth/register",
        json={
            "email": victim_email,
            "password": victim_password,
            "first_name": "Віктор",
            "last_name": "Тестовий",
        },
    )
    assert reg_victim.status_code == 201
    victim_headers = {"Authorization": f"Bearer {reg_victim.json()['access_token']}"}
    me_resp = await async_client.get("/api/v1/users/me", headers=victim_headers)
    assert me_resp.status_code == 200
    victim_id = uuid.UUID(me_resp.json()["id"])

    tariff_resp = await async_client.post(
        "/api/v1/tariffs",
        headers=victim_headers,
        json={
            "name": "Тариф CLI",
            "currency": "UAH",
            "day_rate_per_kwh": "4.3200",
            "night_multiplier": "0.500",
            "night_start_time": "23:00:00",
            "night_end_time": "07:00:00",
            "is_two_zone": True,
            "is_default": True,
        },
    )
    assert tariff_resp.status_code == 201
    tariff_id = tariff_resp.json()["id"]

    line_resp = await async_client.post(
        "/api/v1/lines",
        headers=victim_headers,
        json={
            "name": "Лінія CLI",
            "device_uid": f"ESP32-CLI-{suffix.upper()}",
            "tariff_id": tariff_id,
            "nominal_voltage": "230.00",
            "max_current_limit": "25.00",
            "spike_threshold_watts": "500.00",
            "sampling_interval_sec": 5,
        },
    )
    assert line_resp.status_code == 201
    line_id = uuid.UUID(line_resp.json()["id"])
    dev_token = line_resp.json()["device_api_token"]

    # Надсилаємо 2 відліки зі стрибком > 500 Вт -> створюються TelemetryReading, AnomalyEvent і Notification
    t0 = datetime(2026, 11, 15, 10, 0, 0, tzinfo=UTC)
    ing_resp = await async_client.post(
        "/api/v1/telemetry/ingest",
        headers={"X-Device-Token": dev_token},
        json={
            "samples": [
                {
                    "recorded_at": t0.isoformat(),
                    "voltage_rms": "230.00",
                    "current_rms": "1.000",
                    "active_power": "230.00",
                    "power_factor": "1.000",
                },
                {
                    "recorded_at": (t0 + timedelta(seconds=5)).isoformat(),
                    "voltage_rms": "230.00",
                    "current_rms": "8.000",
                    "active_power": "1840.00",
                    "power_factor": "1.000",
                },
            ]
        },
    )
    assert ing_resp.status_code == 201

    # Створюємо резервну копію
    bkp_resp = await async_client.post("/api/v1/admin/backups", headers=admin_headers)
    assert bkp_resp.status_code == 201
    backup_id = bkp_resp.json()["id"]
    backup_filename = bkp_resp.json()["filename"]
    backup_checksum = bkp_resp.json()["checksum_sha256"]

    # 1. Вручну псуємо поля наявних записів telemetry_readings, anomaly_events та notifications
    async with TestSessionLocal() as session:
        reading = (
            await session.execute(
                select(TelemetryReading)
                .where(TelemetryReading.power_line_id == line_id)
                .order_by(TelemetryReading.recorded_at.desc())
            )
        ).scalars().first()
        assert reading is not None
        orig_power = reading.active_power
        reading_id = reading.id

        anom = (
            await session.execute(
                select(AnomalyEvent).where(AnomalyEvent.power_line_id == line_id)
            )
        ).scalars().first()
        assert anom is not None
        orig_delta = anom.delta_power_watts
        anom_id = anom.id

        notif = (
            await session.execute(
                select(Notification).where(Notification.user_id == victim_id)
            )
        ).scalars().first()
        assert notif is not None
        orig_title = notif.title
        notif_id = notif.id

        await session.execute(
            update(TelemetryReading)
            .where(TelemetryReading.id == reading_id)
            .values(active_power=Decimal("9999.99"))
        )
        await session.execute(
            update(AnomalyEvent)
            .where(AnomalyEvent.id == anom_id)
            .values(delta_power_watts=Decimal("1.00"), llm_explanation="CORRUPTED")
        )
        await session.execute(
            update(Notification)
            .where(Notification.id == notif_id)
            .values(title="CORRUPTED_TITLE", is_read=True)
        )
        await session.commit()

    # Виконуємо restore_backup -> перевіряємо відновлення змінених полів
    restore_resp = await async_client.post(
        f"/api/v1/admin/backups/{backup_id}/restore",
        headers=admin_headers,
        json={"dry_run": False},
    )
    assert restore_resp.status_code == 200

    async with TestSessionLocal() as session:
        r_after = await session.get(TelemetryReading, reading_id)
        a_after = await session.get(AnomalyEvent, anom_id)
        n_after = await session.get(Notification, notif_id)
        assert r_after is not None and r_after.active_power == orig_power
        assert a_after is not None and a_after.delta_power_watts == orig_delta
        assert a_after.llm_explanation is None
        assert n_after is not None and n_after.title == orig_title
        assert n_after.is_read is False

    # 2. Фактично видаляємо користувача з БД -> перевіряємо, що логін не працює
    async with TestSessionLocal() as session:
        await session.execute(delete(User).where(User.id == victim_id))
        await session.commit()

    login_deleted = await async_client.post(
        "/api/v1/auth/login",
        json={"email": victim_email, "password": victim_password},
    )
    assert login_deleted.status_code == 401

    # Виконуємо автономне CLI-відновлення напряму з JSON-файлу резервної копії
    backup_file = Path(settings.BACKUP_DIR) / backup_filename
    async with TestSessionLocal() as session:
        cli_result = await restore_database_from_file(
            file_path=backup_file,
            expected_sha256=backup_checksum,
            dry_run=False,
            session=session,
        )
        await session.commit()
    assert cli_result["restored_records"]["users"] >= 1

    # Відновлений користувач знову може залогінитися своїм паролем
    login_restored = await async_client.post(
        "/api/v1/auth/login",
        json={"email": victim_email, "password": victim_password},
    )
    assert login_restored.status_code == 200


@pytest.mark.asyncio
async def test_telemetry_over_5000_records_summary_csv_and_backup(
    async_client: AsyncClient,
) -> None:
    """Перевіряє обробку >5000 записів телеметрії у /summary, CSV-експорті та резервному копіюванні."""
    suffix = uuid.uuid4().hex[:8]
    email = f"bulk.5050.{suffix}@nure.ua"

    reg = await async_client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "password": "BulkPassword123!",
            "first_name": "Тест",
            "last_name": "Масовий",
        },
    )
    assert reg.status_code == 201
    headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
    async with TestSessionLocal() as session:
        await session.execute(
            update(User)
            .where(User.email == email)
            .values(role=UserRole.ADMIN, is_superuser=True)
        )
        await session.commit()

    line_resp = await async_client.post(
        "/api/v1/lines",
        headers=headers,
        json={
            "name": "Лінія 5050",
            "device_uid": f"ESP32-BULK-{suffix.upper()}",
            "nominal_voltage": "230.00",
            "max_current_limit": "25.00",
            "spike_threshold_watts": "800.00",
            "sampling_interval_sec": 5,
        },
    )
    assert line_resp.status_code == 201
    line_id = uuid.UUID(line_resp.json()["id"])

    # Масова вставка 5050 записів (>5000) напряму в PostgreSQL
    total_rows = 5050
    t_start = datetime(2026, 11, 1, 0, 0, 0, tzinfo=UTC)
    rows_payload = [
        {
            "id": uuid.uuid4(),
            "power_line_id": line_id,
            "recorded_at": t_start + timedelta(seconds=5 * i),
            "voltage_rms": Decimal("230.00"),
            "current_rms": Decimal("2.174"),
            "active_power": Decimal("500.00"),
            "power_factor": Decimal("1.000"),
            "energy_delta_kwh": Decimal("0.000694"),
            "tariff_zone": "DAY",
            "cost_delta": Decimal("0.0030"),
            "is_buffered": False,
            "is_interpolated": False,
        }
        for i in range(total_rows)
    ]
    async with TestSessionLocal() as session:
        await session.execute(insert(TelemetryReading), rows_payload)
        await session.commit()

    # 1. /summary агрегує всі 5050 записів без ліміту 5000
    summary_resp = await async_client.get(
        "/api/v1/telemetry/summary",
        headers=headers,
        params={"power_line_id": str(line_id)},
    )
    assert summary_resp.status_code == 200
    assert summary_resp.json()["total_readings"] == total_rows

    # 2. CSV-експорт містить усі 5050 рядків телеметрії (+1 рядок заголовка)
    csv_resp = await async_client.get(
        "/api/v1/admin/reports/csv",
        headers=headers,
        params={"power_line_id": str(line_id)},
    )
    assert csv_resp.status_code == 200
    csv_lines = [ln for ln in csv_resp.text.splitlines() if ln.strip()]
    assert len(csv_lines) == total_rows + 1

    # 3. Резервне копіювання зберігає всі >= 5050 записів у знімку
    bkp_resp = await async_client.post("/api/v1/admin/backups", headers=headers)
    assert bkp_resp.status_code == 201
    bkp_path = Path(settings.BACKUP_DIR) / bkp_resp.json()["filename"]
    snapshot = json.loads(bkp_path.read_text(encoding="utf-8"))
    assert snapshot["row_counts"]["telemetry_readings"] >= total_rows
