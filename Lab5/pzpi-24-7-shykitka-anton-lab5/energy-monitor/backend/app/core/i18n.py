"""Модуль інтернаціоналізації (i18n), локалізації (uk/en), часових поясів та одиниць вимірювання."""

from datetime import UTC, datetime, timedelta, timezone, tzinfo
from decimal import Decimal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.modules.users.enums import MeasurementSystem

# Конверсійні константи між метричною системою (SI) та імперською (BTU)
WATTS_TO_BTU_PER_HOUR = Decimal("3.412141633")
KWH_TO_KBTU = Decimal("3.412141633")

# Резервні зміщення для поширених часових поясів (на випадок відсутності пакета tzdata в ОС)
_FALLBACK_TZ_OFFSETS: dict[str, int] = {
    "UTC": 0,
    "Etc/UTC": 0,
    "Europe/Kyiv": 2,
    "Europe/Kiev": 2,
    "Europe/Warsaw": 1,
    "Europe/London": 0,
    "America/New_York": -5,
}


def resolve_timezone(tz_name: str | None) -> tzinfo:
    """Повертає об'єкт часового поясу за IANA-назвою з безпечним fallback."""
    if not tz_name or tz_name.upper() == "UTC":
        return UTC
    try:
        return ZoneInfo(tz_name)
    except ZoneInfoNotFoundError, KeyError, ValueError:
        offset_hours = _FALLBACK_TZ_OFFSETS.get(tz_name)
        if offset_hours is not None:
            return timezone(timedelta(hours=offset_hours), name=tz_name)
        return UTC


def to_user_local_time(dt: datetime, tz_name: str | None) -> datetime:
    """Конвертує часову мітку (UTC) у локальний часовий пояс користувача."""
    aware_dt = dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    return aware_dt.astimezone(resolve_timezone(tz_name))


def convert_power(
    watts: Decimal, unit_system: MeasurementSystem = MeasurementSystem.METRIC
) -> tuple[Decimal, str]:
    """Конвертує активну потужність із Вт у цільову систему мір (W або BTU/h)."""
    if unit_system == MeasurementSystem.IMPERIAL:
        return (watts * WATTS_TO_BTU_PER_HOUR).quantize(Decimal("0.01")), "BTU/h"
    return watts.quantize(Decimal("0.01")), "W"


def convert_energy(
    kwh: Decimal, unit_system: MeasurementSystem = MeasurementSystem.METRIC
) -> tuple[Decimal, str]:
    """Конвертує спожиту енергію з кВт·год у цільову систему мір (kWh або kBTU)."""
    if unit_system == MeasurementSystem.IMPERIAL:
        return (kwh * KWH_TO_KBTU).quantize(Decimal("0.0001")), "kBTU"
    return kwh.quantize(Decimal("0.0001")), "kWh"


def format_datetime_localized(
    dt: datetime, tz_name: str | None = "UTC", locale: str = "uk"
) -> str:
    """Форматує дату й час відповідно до локалі користувача (uk: DD.MM.YYYY HH:MM, en: YYYY-MM-DD HH:MM)."""
    local_dt = to_user_local_time(dt, tz_name)
    if locale == "en":
        return local_dt.strftime("%Y-%m-%d %H:%M:%S %Z").strip()
    return local_dt.strftime("%d.%m.%Y %H:%M:%S %Z").strip()


def build_budget_warning_message(
    *,
    locale: str,
    line_name: str,
    utilization_pct: Decimal,
    accumulated_cost: Decimal,
    limit_amount: Decimal,
    forecasted_cost: Decimal,
    currency: str,
    is_exceeded: bool,
) -> tuple[str, str]:
    """Формує локалізований заголовок і текст сповіщення про досягнення 80% або 100% бюджету."""
    pct_str = f"{utilization_pct.quantize(Decimal('0.1'))}%"
    if locale == "en":
        if is_exceeded:
            title = f"Monthly budget exceeded ({pct_str}) — {line_name}"
            body = (
                f"Line '{line_name}' reached {accumulated_cost} {currency} out of "
                f"{limit_amount} {currency} ({pct_str}). Forecasted end-of-month bill: "
                f"{forecasted_cost} {currency}."
            )
        else:
            title = f"Budget warning ({pct_str}) — {line_name}"
            body = (
                f"Line '{line_name}' has used {accumulated_cost} {currency} of "
                f"{limit_amount} {currency} ({pct_str}). Forecasted bill: "
                f"{forecasted_cost} {currency}. Consider shifting heavy loads to night tariff."
            )
        return title, body

    if is_exceeded:
        title = f"Перевищено місячний бюджет ({pct_str}) — {line_name}"
        body = (
            f"На лінії «{line_name}» витрачено {accumulated_cost} {currency} із "
            f"{limit_amount} {currency} ({pct_str}). Прогноз рахунку на кінець місяця: "
            f"{forecasted_cost} {currency}."
        )
    else:
        title = f"Наближення до ліміту бюджету ({pct_str}) — {line_name}"
        body = (
            f"На лінії «{line_name}» використано {accumulated_cost} {currency} із "
            f"{limit_amount} {currency} ({pct_str}). Прогноз до кінця місяця: "
            f"{forecasted_cost} {currency}. Рекомендуємо перенести роботу потужних приладів у нічну зону."
        )
    return title, body


def build_anomaly_notification_message(
    *,
    locale: str,
    line_name: str,
    anomaly_type: str,
    delta_power: Decimal,
    peak_power: Decimal,
    unit_system: MeasurementSystem = MeasurementSystem.METRIC,
    extra_detail: str = "",
) -> tuple[str, str]:
    """Формує локалізоване сповіщення про аномалію мережі (стрибок, перевантаження, напруга, офлайн)."""
    delta_val, power_unit = convert_power(delta_power, unit_system)
    peak_val, _ = convert_power(peak_power, unit_system)

    if locale == "en":
        if anomaly_type == "OVERLOAD":
            title = f"Network overload detected — {line_name}"
            body = (
                f"Current limit exceeded on '{line_name}' (peak load: {peak_val} {power_unit}). "
                f"{extra_detail}".strip()
            )
        elif anomaly_type == "VOLTAGE_OUT_OF_RANGE":
            title = f"Abnormal voltage detected — {line_name}"
            body = (
                f"Voltage deviated outside safe bounds on '{line_name}' "
                f"(load: {peak_val} {power_unit}). {extra_detail}".strip()
            )
        elif anomaly_type == "SENSOR_OFFLINE":
            title = f"Sensor offline — {line_name}"
            body = f"No telemetry received from '{line_name}'. {extra_detail}".strip()
        else:
            title = f"Power spike (+{delta_val} {power_unit}) — {line_name}"
            body = (
                f"Sudden load jump of +{delta_val} {power_unit} (peak {peak_val} {power_unit}) "
                f"on '{line_name}'. Tap 'Label appliance' to tag this event."
            )
        return title, body

    unit_uk = "Вт" if power_unit == "W" else "BTU/год"
    if anomaly_type == "OVERLOAD":
        title = f"Аварійне перевантаження мережі — {line_name}"
        body = (
            f"Перевищено допустимий струм на лінії «{line_name}» "
            f"(пікове навантаження: {peak_val} {unit_uk}). {extra_detail}".strip()
        )
    elif anomaly_type == "VOLTAGE_OUT_OF_RANGE":
        title = f"Відхилення напруги в мережі — {line_name}"
        body = (
            f"Зафіксовано вихід напруги за допустимі межі на лінії «{line_name}» "
            f"(потужність: {peak_val} {unit_uk}). {extra_detail}".strip()
        )
    elif anomaly_type == "SENSOR_OFFLINE":
        title = f"Втрачено зв'язок із датчиком — {line_name}"
        body = (
            f"Датчик на лінії «{line_name}» тривалий час не передає телеметрію. "
            f"{extra_detail}".strip()
        )
    else:
        title = f"Стрибок потужності (+{delta_val} {unit_uk}) — {line_name}"
        body = (
            f"Зафіксовано різкий стрибок навантаження +{delta_val} {unit_uk} "
            f"(пік {peak_val} {unit_uk}) на лінії «{line_name}». "
            "Використайте кнопку «Позначити прилад», щоб прив'язати подію."
        )
    return title, body
