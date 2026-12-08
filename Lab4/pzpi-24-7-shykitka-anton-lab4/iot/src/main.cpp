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

constexpr std::size_t kMaxSyncBatchSize = 10;

energymon::DeviceConfig g_config;
energymon::RingBuffer<energymon::EnergyMeasurement, energymon::kDefaultRingBufferCapacity>
    g_ring_buffer;

double g_previous_active_power = 0.0;
unsigned long g_last_sample_ms = 0;
std::string g_serial_input_line;

int64_t getSyncedEpochUtcOrZero() {
    time_t now = 0;
    time(&now);
    if (now < energymon::kMinValidEpochUtc) {
        return 0;  // NTP ще не синхронізовано: зберігаємо uptime_sec до отримання точного UTC
    }
    return static_cast<int64_t>(now);
}

void connectWifiAndSyncNtp() {
    WiFi.mode(WIFI_STA);
    WiFi.disconnect(true, true);
    delay(100);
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
        Serial.println("[NTP] Запущено синхронізацію часу UTC.");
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

void sampleHardwareAdcWaveforms(
    std::vector<double>& u_wave, std::vector<double>& i_wave
) {
    u_wave.clear();
    i_wave.clear();
    u_wave.reserve(energymon::kAdcSamplesPerWindow);
    i_wave.reserve(energymon::kAdcSamplesPerWindow);

    // Зчитування 200 пар миттєвих відліків за 40 мс (крок 200 мкс = 2 періоди мережі 50 Гц)
    const unsigned long start_us = micros();
    for (std::size_t k = 0; k < energymon::kAdcSamplesPerWindow; ++k) {
        const unsigned long target_us =
            start_us + static_cast<unsigned long>(k) * energymon::kAdcSamplePeriodUs;
        while (static_cast<long>(micros() - target_us) < 0) {
            // Очікування точного моменту дискретизації
        }
        const int raw_u = analogRead(kPinVoltageAdc);
        const int raw_i = analogRead(kPinCurrentAdc);
        u_wave.push_back(energymon::EnergyMathProcessor::convertAdcCountsToVolts(raw_u));
        i_wave.push_back(energymon::EnergyMathProcessor::convertAdcCountsToVolts(raw_i));
    }
}

void sampleWokwiSimulationWaveforms(
    std::vector<double>& u_wave, std::vector<double>& i_wave
) {
    // Окремий режим симуляції Wokwi: потенціометри задають рівень U_rms (180..260 В) та I_rms (0..30 А)
    const int raw_u_adc = analogRead(kPinVoltageAdc);
    const int raw_i_adc = analogRead(kPinCurrentAdc);

    const double target_u_rms =
        180.0 + (static_cast<double>(raw_u_adc) / energymon::kAdcMaxValue) * 80.0;
    const double target_i_rms =
        (static_cast<double>(raw_i_adc) / energymon::kAdcMaxValue) * 30.0;

    energymon::EnergyMathProcessor::synthesizeAcWaveforms(
        target_u_rms, target_i_rms, 0.20, energymon::kAdcSamplesPerWindow, u_wave, i_wave
    );
}

energymon::EnergyMeasurement sampleAndCompute() {
    std::vector<double> u_wave;
    std::vector<double> i_wave;

    if (g_config.simulation_mode) {
        sampleWokwiSimulationWaveforms(u_wave, i_wave);
    } else {
        sampleHardwareAdcWaveforms(u_wave, i_wave);
    }

    return energymon::EnergyMathProcessor::computeFromWaveforms(
        u_wave,
        i_wave,
        g_config.voltage_calibration,
        g_config.current_calibration,
        g_previous_active_power,
        g_config.spike_threshold_watts,
        g_config.max_current_limit,
        g_config.nominal_voltage,
        getSyncedEpochUtcOrZero(),
        3,  // Ковзне середнє з вікном 3 для цифрової фільтрації
        static_cast<uint32_t>(millis() / 1000UL)
    );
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
        if (res.wifi_changed) {
            Serial.println("[WiFi] Застосування нових параметрів Wi-Fi та повторна ініціалізація NTP...");
            connectWifiAndSyncNtp();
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

    const auto report = energymon::TelemetryDeliveryCoordinator::processMeasurement(
        g_config,
        g_ring_buffer,
        meas,
        network_ready,
        kMaxSyncBatchSize,
        [](const energymon::DeviceConfig& cfg,
           const std::vector<energymon::EnergyMeasurement>& batch,
           std::string& resp) {
            return energymon::TelemetryApiClient::sendBatch(cfg, batch, resp);
        }
    );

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

    switch (report.outcome) {
        case energymon::DeliveryOutcome::DeliveredDirect:
            Serial.printf("[API] Пряма доставка HTTPS успішна (HTTP %d).\n", report.http_code);
            break;
        case energymon::DeliveryOutcome::BufferedAfterDirectFailure:
            Serial.printf(
                "[API] Помилка прямої доставки (код %d) -> запис збережено у RAM-буфер (%u/%u).\n",
                report.http_code,
                static_cast<unsigned>(g_ring_buffer.size()),
                static_cast<unsigned>(g_ring_buffer.capacity())
            );
            break;
        case energymon::DeliveryOutcome::BufferedOffline:
            Serial.printf(
                "[BUF] Офлайн-режим -> запис збережено у RAM-буфер (%u/%u).\n",
                static_cast<unsigned>(g_ring_buffer.size()),
                static_cast<unsigned>(g_ring_buffer.capacity())
            );
            break;
        case energymon::DeliveryOutcome::BufferedAwaitingNtp:
            Serial.printf(
                "[NTP] Час UTC ще не синхронізовано -> запис збережено з uptime=%u с у RAM-буфер (%u/%u).\n",
                static_cast<unsigned>(meas.uptime_sec),
                static_cast<unsigned>(g_ring_buffer.size()),
                static_cast<unsigned>(g_ring_buffer.capacity())
            );
            break;
        case energymon::DeliveryOutcome::SyncedFromBuffer:
            Serial.printf(
                "[SYNC] Доставлено %u буферизованих відліків (HTTP %d). Залишок: %u\n",
                static_cast<unsigned>(report.delivered_count),
                report.http_code,
                static_cast<unsigned>(g_ring_buffer.size())
            );
            break;
        case energymon::DeliveryOutcome::BufferSyncFailed:
            Serial.printf(
                "[SYNC] Помилка досилання буфера (код %d). Записи залишено в черзі (%u/%u).\n",
                report.http_code,
                static_cast<unsigned>(g_ring_buffer.size()),
                static_cast<unsigned>(g_ring_buffer.capacity())
            );
            break;
    }

    updateStatusLeds(meas, is_offline);
}
