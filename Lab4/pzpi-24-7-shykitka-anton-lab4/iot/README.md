# EnergyMonitor IoT Client (ESP32 / C++17 / Wokwi)

Програмне забезпечення мікроконтролерного IoT-вузла на базі **ESP32** для «Програмної системи контролю енергоспоживання будинку» (ЛР №4).

## Структура проєкту
- `include/energy_math.h` — цифрова фільтрація (видалення DC-offset, ковзне середнє), обчислення $U_{\text{rms}}$, $I_{\text{rms}}$, активної потужності $P = \frac{1}{N}\sum(u_k \cdot i_k)$, $\cos\varphi$ та локальної діагностики аномалій.
- `include/ring_buffer.h` — шаблонний кільцевий буфер у RAM (`180` записів ≈ 15 хв автономної роботи при кроці 5 с).
- `include/device_config.h` — налаштування пристрою, збереження в енергонезалежній пам'яті NVS (`Preferences`) та інтерактивний Serial CLI.
- `include/api_client.h` — формування UTC ISO-8601 JSON-пакетів у форматі `POST /api/v1/telemetry/ingest` та HTTPS-транспорт із заголовком `X-Device-Token`.
- `src/main.cpp` — основна прошивка ESP32 (зчитування АЦП, світлодіодна індикація, NTP, буферизація та пакетна синхронізація).
- `diagram.json`, `wokwi.toml`, `platformio.ini` — схема підключення та конфігурація симуляції у **Wokwi** / **PlatformIO**.
- `tests/test_iot_logic.cpp` — модульні тести C++17.
