# EnergyMonitor — Розгортання та перевірка програмної системи (ЛР № 5)

Інтегрований комплект розгортання програмної системи для контролю енергоспоживання будинку **«EnergyMonitor»** (серверна частина `energy-monitor/` + IoT-клієнт `iot/` + скрипти автоматизованої перевірки `scripts/`).

---

## 1. Структура каталогу

- `energy-monitor/` — серверна частина (FastAPI, Python 3.14, PostgreSQL 18, Traefik TLS, Alembic, `backend/Dockerfile`, `compose.yml`, `compose.dev.yml`).
- `iot/` — прошивка IoT-клієнта ESP32 на C++17 (PlatformIO, схема Wokwi `diagram.json`, `wokwi.toml`, модульні тести `tests/test_iot_logic.cpp`).
- `deploy.ps1` — скрипт автоматизованого розгортання через Docker Compose (`docker compose up -d --build`).
- `scripts/verify_all.ps1` — повна автоматична перевірка всієї системи однією командою (`pnpm verify:all`).
- `scripts/demo_e2e_deployment.py` — наскрізна демонстрація взаємодії IoT-клієнта із сервером, бізнес-логіки та функцій адміністрування.

---

## 2. Швидка автоматична перевірка всієї системи (1 команда)

Переконайтесь, що запущено **Docker Desktop**, і виконайте:

```powershell
cd energy-monitor
pnpm verify:all
```

Команда послідовно виконує **5 етапів перевірки**:
1. Перевіряє `.env` (створює з `.env.example` за відсутності) та запускає контейнери `energymon-db` (PostgreSQL 18), `energymon-traefik`, `energymon-mailpit`, `energymon-pgweb`.
2. Застосовує міграції бази даних (`alembic upgrade head`).
3. Запускає **13 модульних та інтеграційних тестів** серверної частини (`pytest` проти PostgreSQL 18, включно з HTTP 503 при стані `/health` `degraded`, точністю 500 Вт × 5 с = 2,16 грн, `>5000` записів, `SHA-256` імпортом, повним `restore` та CLI-відновленням видаленого користувача).
4. Піднімає живий сервер FastAPI та виконує **наскрізний сценарій `demo_e2e_deployment.py`** (реєстрація, двозонний тариф, IoT-лінія з `X-Device-Token`, передача телеметрії на `POST /api/v1/telemetry/ingest`, аналітика, бюджет, LLM-інсайт, експорт SHA-256, CSV, GDPR).
5. Компілює (`MSVC /std:c++17 /W4`) та запускає **6 груп модульних тестів IoT-клієнта** (`test_iot_logic.cpp`).

---

## 3. Повне контейнеризоване розгортання (`deploy.ps1`)

Для збірки та запуску всіх 5 контейнерів (включно з `energymon-backend`):

```powershell
.\deploy.ps1
```

Після запуску доступні інтерфейси:
- **REST API / Swagger UI:** `http://127.0.0.1:8000/docs` (або через Traefik `https://api.energymon.localhost:8443/docs`)
- **Health check:** `http://127.0.0.1:8000/api/v1/health`
- **PgWeb (перегляд БД):** `http://127.0.0.1:8082`
- **Mailpit (перевірка email-сповіщень):** `http://127.0.0.1:8026`

### Аварійне CLI-відновлення БД із JSON-файлу (на порожній БД)

```powershell
cd energy-monitor\backend
uv run python -m app.cli.restore_backup --file <шлях_до_файлу.dump.json> --sha256 <очікуваний_sha256>
```

---

## 4. Тестування IoT-клієнта та симуляція у Wokwi

### 4.1 Нативні модульні тести C++17
Запускаються автоматично в межах `pnpm verify:all` (етап `[5/5]`) або окремо компіляцією `iot/tests/test_iot_logic.cpp` стандартом C++17 (`/W4`).

### 4.2 Симуляція мікроконтролера ESP32 у Wokwi
1. Відкрийте каталог `iot/` у VS Code із встановленими розширеннями **PlatformIO** та **Wokwi for VS Code**.
2. Зберіть прошивку для середовища симуляції (у `wokwi.toml` уже налаштовано `.pio/build/wokwi/firmware.bin`):
   ```powershell
   cd iot
   pio run -e wokwi
   ```
3. Запустіть симуляцію `diagram.json` у Wokwi:
   - Потенціометри на **GPIO 34** та **GPIO 35** емулюють сигнали напруги (`180..260 В`) та струму (`0..30 А`).
   - Перемикач на **GPIO 25** імітує обрив Wi-Fi для перевірки кільцевого RAM-буфера.
   - Світлодіоди (**GPIO 2, 4, 5**) відображають стан Wi-Fi, наявність записів у буфері та локальні тривоги.
4. У **Serial Monitor (115200 бод)** доступні команди налаштування:
   `help`, `config`, `status`, `buffer`, `set wifi <ssid> [pass]`, `set url <https://...>`, `set token <token>`, `set interval <1..60>`, `set cal <v> <i>`, `set limits <i_max> <spike_w>`, `set mode <hw|sim>`, `offline <on|off>`, `reset`.

### 4.3 Доступ Wokwi до локального API через Wokwi Private IoT Gateway
Для реального HTTPS-надсилання телеметрії з прошивки Wokwi на локальний Docker-сервер:
1. Встановіть та запустіть `wokwigw` (Wokwi Private IoT Gateway) на хості — він прокидає локальний хост у мережу симулятора під іменем `host.wokwi.internal`.
2. Додайте кореневий CA сертифіката з каталогу `energy-monitor/certs/` у `trusted_ca_pem` прошивки (`iot/include/device_config.h`) та перезберіть `pio run -e wokwi`.
3. У Serial Monitor Wokwi налаштуйте адресу й токен лінії:
   ```text
   set url https://host.wokwi.internal:8443/api/v1/telemetry/ingest
   set token <X-Device-Token>
   ```
   *(Примітка: гарантія буферизації без втрат діє в межах ємності `RingBuffer<180>` — 15 хвилин при інтервалі 5 с; при переповненні найстаріші записи перезаписуються.)*
