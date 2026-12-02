/**
 * @file main.cpp
 * @brief Програмне забезпечення IoT-клієнта EnergyMonitor для мікроконтролера ESP32
 *        (симуляція у Wokwi та фізичний низьковольтний стенд).
 */

#include <Arduino.h>
#include <WiFi.h>
#include <time.h>

#include <cmath>
#include <string>
#include <vector>

#include "api_client.h"
#include "device_config.h"
#include "energy_math.h"
#include "ring_buffer.h"

namespace {

// Призначення пінів ESP32 (узгоджено з diagram.json у Wokwi)
constexpr int kPinVoltageAdc = 34;     // Датчик напруги ZMPT101B / потенціометр
constexpr int kPinCurrentAdc = 35;     // Трансформатор струму SCT-013 / потенціометр
constexpr int kPinOfflineSwitch = 25;  // Перемикач імітації втрати зв'язку (LOW = офлайн)
constexpr int kPinLedWifi = 2;         // Зелений LED: підключення Wi-Fi активне
constexpr int kPinLedBuffer = 4;       // Жовтий LED: у RAM-буфері є несинхронізовані відліки
constexpr int kPinLedAlert = 5;        // Червоний LED: стрибок потужності, перевантаження або напруга

constexpr std::size_t kWaveformSamples = 200;
constexpr std::size_t kMaxSyncBatchSize = 10;
constexpr int64_t kFallbackEpochUtc = 1795996800;  // 2026-11-30T00:00:00Z

energymon::DeviceConfig g_config;
energymon::RingBuffer<energymon::EnergyMeasurement, energymon::kDefaultRingBufferCapacity>
    g_ring_buffer;

double g_previous_active_power = 0.0;
unsigned long g_last_sample_ms = 0;
std::string g_serial_input_line;

int64_t getCurrentEpochUtc() {
    time_t now = 0;
    time(&now);
    if (now < 1700000000) {
        return kFallbackEpochUtc + static_cast<int64_t>(millis() / 1000UL);
    }
    return static_cast<int64_t>(now);
}

void connectWifiAndSyncNtp() {
    WiFi.mode(WIFI_STA);
    WiFi.begin(g_config.wifi_ssid.c_str(), g_config.wifi_password.c_str());
    Serial.printf("[WiFi] Підключення до %s", g_config.wifi_ssid.c_str());

    unsigned long start_ms = millis();
    while (WiFi.status() != WL_CONNECTED && (millis() - start_ms) < 8000UL) {
        delay(250);
        Serial.print(".");
    }
    Serial.println();

    if (WiFi.status() == WL_CONNECTED) {
        Serial.printf("[WiFi] Підключено, IP: %s\n", WiFi.localIP().toString().c_str());
        configTime(0, 0, "pool.ntp.org", "time.nist.gov");
    } else {
        Serial.println("[WiFi] Не вдалося підключитися. Активовано автономну буферизацію в RAM.");
    }
}

void updateStatusLeds(const energymon::EnergyMeasurement& last_meas, bool is_offline) {
    const bool wifi_ok = (!is_offline) && (WiFi.status() == WL_CONNECTED);
    digitalWrite(kPinLedWifi, wifi_ok ? HIGH : LOW);
    digitalWrite(kPinLedBuffer, g_ring_buffer.isEmpty() ? LOW : HIGH);
    const bool has_alert =
        last_meas.is_spike || last_meas.is_overload || last_meas.is_voltage_alert;
    digitalWrite(kPinLedAlert, has_alert ? HIGH : LOW);
}

energymon::EnergyMeasurement sampleAndCompute() {
    // Зчитуємо аналогові входи АЦП (у Wokwi потенціометри задають рівень напруги 180..260 В та струму 0..30 А)
    const int raw_u_adc = analogRead(kPinVoltageAdc);
    const int raw_i_adc = analogRead(kPinCurrentAdc);

    const double target_u_rms =
        180.0 + (static_cast<double>(raw_u_adc) / energymon::kAdcMaxValue) * 80.0;
    const double target_i_rms =
        (static_cast<double>(raw_i_adc) / energymon::kAdcMaxValue) * 30.0;

    // Імітуємо 2 повних періоди 50 Гц із типовим побутовим cos(phi) ≈ 0.98 (фазовий зсув 0.2 рад)
    std::vector<double> u_wave;
    std::vector<double> i_wave;
    energymon::EnergyMathProcessor::synthesizeAcWaveforms(
        target_u_rms, target_i_rms, 0.20, kWaveformSamples, u_wave, i_wave
    );

    return energymon::EnergyMathProcessor::computeFromWaveforms(
        u_wave,
        i_wave,
        g_config.voltage_calibration,
        g_config.current_calibration,
        g_previous_active_power,
        g_config.spike_threshold_watts,
        g_config.max_current_limit,
        g_config.nominal_voltage,
        getCurrentEpochUtc(),
        3  // Ковзне середнє з вікном 3 для цифрової фільтрації
    );
}

void syncBufferedMeasurements(bool is_offline) {
    if (is_offline || WiFi.status() != WL_CONNECTED || g_ring_buffer.isEmpty()) {
        return;
    }

    auto batch = g_ring_buffer.peekBatch(kMaxSyncBatchSize);
    std::string response_body;
    const int http_code =
        energymon::TelemetryApiClient::sendBatch(g_config, batch, response_body);

    if (http_code == 200 || http_code == 201) {
        g_ring_buffer.discardFront(batch.size());
        Serial.printf(
            "[SYNC] Успішно доставлено %u відліків (HTTP %d). Залишок у RAM-буфері: %u\n",
            static_cast<unsigned>(batch.size()),
            http_code,
            static_cast<unsigned>(g_ring_buffer.size())
        );
    } else {
        Serial.printf(
            "[SYNC] Помилка доставки (код %d). Записи збережено у RAM-буфері (%u/%u).\n",
            http_code,
            static_cast<unsigned>(g_ring_buffer.size()),
            static_cast<unsigned>(g_ring_buffer.capacity())
        );
    }
}

void handleSerialCli() {
    while (Serial.available() > 0) {
        const char ch = static_cast<char>(Serial.read());
        if (ch == '\r') {
            continue;
        }
        if (ch != '\n') {
            g_serial_input_line.push_back(ch);
            continue;
        }

        const auto res =
            energymon::DeviceConfigManager::applyCommand(g_config, g_serial_input_line);
        g_serial_input_line.clear();

        if (!res.message.empty()) {
            Serial.println(res.message.c_str());
        }
        if (res.config_changed) {
            energymon::DeviceConfigManager::saveToNvs(g_config);
            Serial.println("[NVS] Налаштування збережено в енергонезалежну пам'ять.");
        }
        if (res.request_status) {
            Serial.printf(
                "[STATUS] WiFi=%s | OfflineSim=%s | LastPower=%.2f W | Buffer=%u/%u (overflow=%u)\n",
                (WiFi.status() == WL_CONNECTED ? "CONNECTED" : "DISCONNECTED"),
                (g_config.simulate_offline ? "ON" : "OFF"),
                g_previous_active_power,
                static_cast<unsigned>(g_ring_buffer.size()),
                static_cast<unsigned>(g_ring_buffer.capacity()),
                static_cast<unsigned>(g_ring_buffer.overflowCount())
            );
        }
        if (res.request_buffer_info) {
            Serial.printf(
                "[BUFFER] Заповнення RAM-буфера: %u / %u записів (перезаписів: %u)\n",
                static_cast<unsigned>(g_ring_buffer.size()),
                static_cast<unsigned>(g_ring_buffer.capacity()),
                static_cast<unsigned>(g_ring_buffer.overflowCount())
            );
        }
    }
}

}  // namespace

void setup() {
    Serial.begin(115200);
    delay(200);

    pinMode(kPinOfflineSwitch, INPUT_PULLUP);
    pinMode(kPinLedWifi, OUTPUT);
    pinMode(kPinLedBuffer, OUTPUT);
    pinMode(kPinLedAlert, OUTPUT);

    analogReadResolution(12);

    energymon::DeviceConfigManager::loadFromNvs(g_config);
    Serial.println("\n====================================================");
    Serial.println("  EnergyMonitor IoT Client (ESP32) — Lab 4 Firmware ");
    Serial.println("====================================================");
    Serial.print(energymon::DeviceConfigManager::formatConfigSummary(g_config).c_str());
    Serial.println("Введіть 'help' у Serial-консолі для налаштування пристрою.");

    connectWifiAndSyncNtp();
}

void loop() {
    handleSerialCli();

    const unsigned long now_ms = millis();
    const unsigned long interval_ms =
        static_cast<unsigned long>(g_config.sampling_interval_sec) * 1000UL;

    if (now_ms - g_last_sample_ms < interval_ms) {
        delay(20);
        return;
    }
    g_last_sample_ms = now_ms;

    const bool hardware_offline = (digitalRead(kPinOfflineSwitch) == LOW);
    const bool is_offline = g_config.simulate_offline || hardware_offline;

    energymon::EnergyMeasurement meas = sampleAndCompute();
    g_previous_active_power = meas.active_power;

    const bool network_ready = (!is_offline) && (WiFi.status() == WL_CONNECTED);
    meas.is_buffered = !network_ready;

    Serial.printf(
        "[MEAS] %s | U=%.2f V | I=%.3f A | P=%.2f W | cos(phi)=%.3f | buf=%s%s%s%s\n",
        energymon::TelemetryApiClient::formatIso8601Utc(meas.epoch_utc).c_str(),
        meas.voltage_rms,
        meas.current_rms,
        meas.active_power,
        meas.power_factor,
        meas.is_buffered ? "true" : "false",
        meas.is_spike ? " [SPIKE]" : "",
        meas.is_overload ? " [OVERLOAD]" : "",
        meas.is_voltage_alert ? " [VOLTAGE_ALERT]" : ""
    );

    if (network_ready && g_ring_buffer.isEmpty()) {
        std::string resp;
        const int code = energymon::TelemetryApiClient::sendBatch(g_config, {meas}, resp);
        if (code != 200 && code != 201) {
            meas.is_buffered = true;
            g_ring_buffer.push(meas);
            Serial.printf("[API] Сервер недоступний (код %d) -> збережено у RAM-буфер.\n", code);
        }
    } else {
        g_ring_buffer.push(meas);
        syncBufferedMeasurements(is_offline);
    }

    updateStatusLeds(meas, is_offline);
}
