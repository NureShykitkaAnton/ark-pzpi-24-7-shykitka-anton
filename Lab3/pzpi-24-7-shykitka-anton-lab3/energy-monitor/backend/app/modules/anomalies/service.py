"""Сервіс аналізу аномалій, маркування приладів та формування пояснень на базі LLM (з fallback)."""

import logging
import uuid
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal

import httpx

from app.core.config import settings
from app.core.exceptions import NotFoundException
from app.core.i18n import format_datetime_localized
from app.modules.anomalies.enums import AnomalyType
from app.modules.anomalies.models import AnomalyEvent
from app.modules.anomalies.repository import AnomalyRepository
from app.modules.anomalies.schemas import (
    AnomalyLabelUpdate,
    ConsumptionInsightResponse,
)
from app.modules.lines.service import PowerLineService
from app.modules.telemetry.repository import TelemetryRepository

logger = logging.getLogger(__name__)

HIGH_POWER_SPIKE_THRESHOLD_W = Decimal(1800)
MEDIUM_POWER_SPIKE_THRESHOLD_W = Decimal(800)
LLM_REQUEST_TIMEOUT_SEC = 10.0

DISCLAIMER_UK = (
    "Аналітичне застереження (LE-2): система формує ймовірнісні припущення за агрегованими "
    "показниками часового ряду і не гарантує однозначної ідентифікації конкретного "
    "електроприладу виключно за амперметрією одиничного стрибка."
)
DISCLAIMER_EN = (
    "Analytical disclaimer (LE-2): single-point ammeter/wattmeter jump analysis provides "
    "probabilistic hypotheses only and does not guarantee exact appliance identification."
)


class AnomalyService:
    """Сервіс управління аномаліями та інтелектуального пояснення динаміки навантаження."""

    def __init__(
        self,
        repo: AnomalyRepository,
        line_service: PowerLineService,
        telemetry_repo: TelemetryRepository | None = None,
    ) -> None:
        self.repo = repo
        self.line_service = line_service
        self.telemetry_repo = telemetry_repo

    async def list_anomalies(
        self,
        user_id: uuid.UUID,
        power_line_id: uuid.UUID | None = None,
        anomaly_type: AnomalyType | None = None,
        skip: int = 0,
        limit: int = 100,
    ) -> Sequence[AnomalyEvent]:
        """Повертає список аномальних подій користувача."""
        return await self.repo.get_by_user(
            user_id=user_id,
            power_line_id=power_line_id,
            anomaly_type=anomaly_type,
            skip=skip,
            limit=limit,
        )

    async def get_user_anomaly(
        self, anomaly_id: uuid.UUID, user_id: uuid.UUID
    ) -> AnomalyEvent:
        """Отримує аномалію за UUID і перевіряє право доступу до лінії."""
        anomaly = await self.repo.get_by_id(anomaly_id)
        if not anomaly:
            raise NotFoundException("Anomaly event not found")
        await self.line_service.get_user_line(anomaly.power_line_id, user_id)
        return anomaly

    async def label_appliance(
        self, anomaly_id: uuid.UUID, user_id: uuid.UUID, data: AnomalyLabelUpdate
    ) -> AnomalyEvent:
        """Зберігає позначку побутового приладу, вказану користувачем."""
        anomaly = await self.get_user_anomaly(anomaly_id, user_id)
        return await self.repo.update(
            anomaly,
            user_appliance_label=data.user_appliance_label.strip(),
            is_acknowledged=data.is_acknowledged,
        )

    async def _call_gemini_llm(self, prompt: str) -> str | None:
        """Виконує асинхронний запит до Google Gemini API; при помилці або відсутності ключа повертає None."""
        if not settings.LLM_API_KEY:
            return None

        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{settings.LLM_MODEL}:generateContent"
        )
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.3, "maxOutputTokens": 300},
        }
        try:
            async with httpx.AsyncClient(timeout=LLM_REQUEST_TIMEOUT_SEC) as client:
                response = await client.post(
                    url,
                    params={"key": settings.LLM_API_KEY},
                    json=payload,
                )
                response.raise_for_status()
                body = response.json()
                candidates = body.get("candidates", [])
                if not candidates:
                    return None
                parts = candidates[0].get("content", {}).get("parts", [])
                text = "".join(str(part.get("text", "")) for part in parts).strip()
                return text or None
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            logger.warning("LLM API fallback triggered due to error: %s", exc)
            return None

    async def generate_llm_explanation(
        self,
        anomaly_id: uuid.UUID,
        user_id: uuid.UUID,
        locale: str = "uk",
        force_refresh: bool = False,
    ) -> AnomalyEvent:
        """Формує контекстне текстове пояснення стрибка навантаження (з кешуванням у БД та fallback)."""
        anomaly = await self.get_user_anomaly(anomaly_id, user_id)
        if anomaly.llm_explanation and not force_refresh:
            return anomaly

        line = await self.line_service.get_user_line(anomaly.power_line_id, user_id)
        user_tz = line.user.timezone if line.user is not None else "UTC"
        ts_str = format_datetime_localized(anomaly.detected_at, user_tz, locale)

        delta_w = anomaly.delta_power_watts
        peak_w = anomaly.peak_power_watts
        label_note = (
            f" User label: {anomaly.user_appliance_label}."
            if anomaly.user_appliance_label
            else ""
        )

        # Передаємо до LLM лише агреговані метадані події (вимога BR-4)
        lang_instruction = (
            "Respond concisely in English (2-3 sentences)."
            if locale == "en"
            else "Відповідай стисло українською мовою (2-3 речення)."
        )
        prompt = (
            f"{lang_instruction} Explain a household electricity anomaly event: "
            f"type={anomaly.anomaly_type.value}, timestamp={ts_str}, "
            f"delta_power={delta_w} W, peak_power={peak_w} W.{label_note} "
            "Always mention ΔP = <value> W and state that this is a probabilistic hypothesis."
        )
        llm_text = await self._call_gemini_llm(prompt)

        disclaimer = DISCLAIMER_EN if locale == "en" else DISCLAIMER_UK
        if llm_text:
            explanation = f"{llm_text} {disclaimer}"
        elif locale == "en":
            hypothesis = self._infer_hypothesis_en(delta_w)
            explanation = (
                f"At {ts_str}, an event of type '{anomaly.anomaly_type.value}' was recorded "
                f"with a power jump ΔP = {delta_w} W (peak load: {peak_w} W). "
                f"Probabilistic hypothesis: {hypothesis}. {disclaimer}"
            )
        else:
            hypothesis = self._infer_hypothesis_uk(delta_w)
            explanation = (
                f"О {ts_str} зафіксовано подію типу «{anomaly.anomaly_type.value}» "
                f"зі стрибком активної потужності ΔP = {delta_w} Вт (пікове навантаження: {peak_w} Вт). "
                f"Ймовірнісна гіпотеза: {hypothesis}. {disclaimer}"
            )

        return await self.repo.update(anomaly, llm_explanation=explanation)

    async def generate_consumption_insight(
        self,
        *,
        user_id: uuid.UUID,
        power_line_id: uuid.UUID,
        locale: str = "uk",
        start_time: datetime | None = None,
        end_time: datetime | None = None,
    ) -> ConsumptionInsightResponse:
        """Формує текстове пояснення динаміки витрат за період на основі агрегованої статистики (MF-5, BR-4)."""
        line = await self.line_service.get_user_line(power_line_id, user_id)
        currency = line.tariff.currency if line.tariff is not None else "UAH"

        readings = (
            await self.telemetry_repo.get_range_for_line(
                power_line_id=power_line_id,
                start_time=start_time,
                end_time=end_time,
                limit=5000,
            )
            if self.telemetry_repo is not None
            else []
        )
        anomalies = await self.repo.get_by_user(
            user_id=user_id, power_line_id=power_line_id, limit=100
        )

        total_kwh = sum(
            (r.energy_delta_kwh for r in readings), Decimal("0.000000")
        ).quantize(Decimal("0.0001"))
        day_kwh = sum(
            (r.energy_delta_kwh for r in readings if r.tariff_zone == "DAY"),
            Decimal("0.000000"),
        ).quantize(Decimal("0.0001"))
        night_kwh = sum(
            (r.energy_delta_kwh for r in readings if r.tariff_zone == "NIGHT"),
            Decimal("0.000000"),
        ).quantize(Decimal("0.0001"))
        total_cost = sum((r.cost_delta for r in readings), Decimal("0.0000")).quantize(
            Decimal("0.01")
        )
        peak_power = (
            max(r.active_power for r in readings).quantize(Decimal("0.01"))
            if readings
            else Decimal("0.00")
        )
        night_pct = (
            ((night_kwh / total_kwh) * Decimal(100)).quantize(Decimal("0.1"))
            if total_kwh > 0
            else Decimal("0.0")
        )

        lang_instruction = (
            "Respond concisely in English (3-4 sentences)."
            if locale == "en"
            else "Відповідай стисло українською мовою (3-4 речення)."
        )
        prompt = (
            f"{lang_instruction} Summarize household energy usage on line '{line.name}': "
            f"total={total_kwh} kWh (day={day_kwh} kWh, night={night_kwh} kWh, night_share={night_pct}%), "
            f"cost={total_cost} {currency}, peak_power={peak_power} W, anomalies={len(anomalies)}. "
            "Provide practical advice on optimizing day/night tariff usage."
        )
        llm_text = await self._call_gemini_llm(prompt)
        disclaimer = DISCLAIMER_EN if locale == "en" else DISCLAIMER_UK

        if llm_text:
            source: str = "llm"
            explanation = llm_text
        else:
            source = "heuristic"
            if locale == "en":
                explanation = (
                    f"For line '{line.name}', total consumption reached {total_kwh} kWh "
                    f"({total_cost} {currency}), including {day_kwh} kWh in daytime and "
                    f"{night_kwh} kWh ({night_pct}%) in the night tariff zone. "
                    f"Peak load was {peak_power} W with {len(anomalies)} recorded anomalies. "
                    "Shifting high-power heating cycles (boiler, washing machine) to 23:00–07:00 "
                    "will reduce the monthly bill."
                )
            else:
                explanation = (
                    f"На лінії «{line.name}» загальне споживання склало {total_kwh} кВт·год "
                    f"на суму {total_cost} {currency}, з яких {day_kwh} кВт·год у денній та "
                    f"{night_kwh} кВт·год ({night_pct}%) у нічній тарифній зоні. "
                    f"Пікове навантаження досягало {peak_power} Вт, зафіксовано {len(anomalies)} аномалій. "
                    "Перенесення роботи енергоємних приладів (бойлер, пральна машина) на 23:00–07:00 "
                    "дозволить знизити щомісячні витрати."
                )

        return ConsumptionInsightResponse(
            power_line_id=power_line_id,
            locale=locale,
            source="llm" if source == "llm" else "heuristic",
            total_energy_kwh=total_kwh,
            day_energy_kwh=day_kwh,
            night_energy_kwh=night_kwh,
            total_cost=total_cost,
            currency=currency,
            anomalies_count=len(anomalies),
            explanation=explanation,
            disclaimer=disclaimer,
        )

    @staticmethod
    def _infer_hypothesis_uk(delta_w: Decimal) -> str:
        if delta_w >= HIGH_POWER_SPIKE_THRESHOLD_W:
            return (
                "увімкнення потужного резистивного нагрівача (електрочайник, бойлер, "
                "пральна машина у режимі нагріву або духова шафа)"
            )
        if delta_w >= MEDIUM_POWER_SPIKE_THRESHOLD_W:
            return (
                "запуск середньопотужного побутового споживача (мікрохвильова піч, "
                "пилосос, кондиціонер або обігрівач)"
            )
        return "зміна режиму навантаження або часовий розрив у потоці телеметрії"

    @staticmethod
    def _infer_hypothesis_en(delta_w: Decimal) -> str:
        if delta_w >= HIGH_POWER_SPIKE_THRESHOLD_W:
            return (
                "activation of a high-power resistive heating appliance (electric kettle, "
                "water heater, washing machine heating cycle, or oven)"
            )
        if delta_w >= MEDIUM_POWER_SPIKE_THRESHOLD_W:
            return (
                "startup of a medium-power household load (microwave, vacuum cleaner, "
                "air conditioner, or space heater)"
            )
        return "load state transition or telemetry time-series discontinuity"
