/**
 * @file api_client.h
 * @brief Формування JSON-пакетів телеметрії у форматі REST API сервера EnergyMonitor
 *        (POST /api/v1/telemetry/ingest) та HTTPS-транспорт для ESP32.
 */

#ifndef ENERGY_MONITOR_API_CLIENT_H
#define ENERGY_MONITOR_API_CLIENT_H

#include <cstdio>
#include <ctime>
#include <iomanip>
#include <sstream>
#include <string>
#include <vector>

#include "device_config.h"
#include "energy_math.h"
#include "ring_buffer.h"

#ifdef ARDUINO
#include <HTTPClient.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#endif

namespace energymon {

/**
 * @brief Клієнт взаємодії IoT-вузла ESP32 із серверним Web API EnergyMonitor.
 */
class TelemetryApiClient {
public:
    /**
     * @brief Перевіряє, що URL використовує виключно захищений протокол HTTPS.
     */
    static bool isHttpsEndpoint(const std::string& url) {
        return url.rfind("https://", 0) == 0;
    }

    /**
     * @brief Перевіряє коректність TLS-конфігурації перед передачею токена X-Device-Token.
     * @return 0 якщо конфігурація валідна, -3 якщо протокол не HTTPS, -4 якщо відсутній довірений CA.
     */
    static int validateTransportConfig(const DeviceConfig& cfg) {
        if (!isHttpsEndpoint(cfg.api_endpoint)) {
            return -3;
        }
        if (!cfg.allow_insecure_tls && cfg.trusted_ca_pem.empty()) {
            return -4;
        }
        return 0;
    }

    /**
     * @brief Форматує Unix timestamp (UTC) у стандарт ISO-8601 (YYYY-MM-DDTHH:MM:SSZ).
     */
    static std::string formatIso8601Utc(int64_t epoch_utc) {
        std::time_t raw_time = static_cast<std::time_t>(epoch_utc);
        std::tm utc_tm{};
#if defined(_WIN32)
        gmtime_s(&utc_tm, &raw_time);
#else
        gmtime_r(&raw_time, &utc_tm);
#endif
        char buf[32]{};
        std::snprintf(
            buf,
            sizeof(buf),
            "%04d-%02d-%02dT%02d:%02d:%02dZ",
            utc_tm.tm_year + 1900,
            utc_tm.tm_mon + 1,
            utc_tm.tm_mday,
            utc_tm.tm_hour,
            utc_tm.tm_min,
            utc_tm.tm_sec
        );
        return std::string(buf);
    }

    /**
     * @brief Серіалізує пакет вимірювань у JSON, сумісний із TelemetryIngestRequest бекенду.
     */
    static std::string buildIngestPayloadJson(
        const std::vector<EnergyMeasurement>& samples
    ) {
        std::ostringstream oss;
        oss << "{\"samples\":[";
        for (std::size_t i = 0; i < samples.size(); ++i) {
            const auto& s = samples[i];
            if (i > 0) {
                oss << ",";
            }
            oss << "{"
                << "\"recorded_at\":\"" << formatIso8601Utc(s.epoch_utc) << "\","
                << "\"voltage_rms\":" << std::fixed << std::setprecision(2) << s.voltage_rms << ","
                << "\"current_rms\":" << std::fixed << std::setprecision(3) << s.current_rms << ","
                << "\"active_power\":" << std::fixed << std::setprecision(2) << s.active_power << ","
                << "\"power_factor\":" << std::fixed << std::setprecision(3) << s.power_factor << ","
                << "\"is_buffered\":" << (s.is_buffered ? "true" : "false")
                << "}";
        }
        oss << "]}";
        return oss.str();
    }

#ifdef ARDUINO
    /**
     * @brief Надсилає пакет вимірювань на сервер виключно за протоколом HTTPS із перевіркою CA.
     * @return HTTP-код відповіді (200/201 при успішному прийомі) або від'ємне значення при помилці.
     */
    static int sendBatch(
        const DeviceConfig& cfg,
        const std::vector<EnergyMeasurement>& batch,
        std::string& response_body_out
    ) {
        if (cfg.simulate_offline || WiFi.status() != WL_CONNECTED || batch.empty()) {
            return -1;
        }

        const int tls_status = validateTransportConfig(cfg);
        if (tls_status != 0) {
            return tls_status;
        }

        const std::string payload = buildIngestPayloadJson(batch);
        HTTPClient http;
        http.setTimeout(5000);

        WiFiClientSecure client;
        if (cfg.allow_insecure_tls) {
            client.setInsecure();
        } else {
            client.setCACert(cfg.trusted_ca_pem.c_str());
        }

        if (!http.begin(client, cfg.api_endpoint.c_str())) {
            return -2;
        }
        http.addHeader("Content-Type", "application/json");
        http.addHeader("X-Device-Token", cfg.device_api_token.c_str());
        const int code = http.POST(
            reinterpret_cast<uint8_t*>(const_cast<char*>(payload.data())),
            payload.size()
        );
        if (code > 0) {
            response_body_out = http.getString().c_str();
        }
        http.end();
        return code;
    }
#endif
};

/**
 * @brief Підсумок одного циклу доставки телеметрії (пряма передача, буферизація або досилання).
 */
enum class DeliveryOutcome {
    DeliveredDirect,
    BufferedAfterDirectFailure,
    BufferedOffline,
    BufferedAwaitingNtp,
    SyncedFromBuffer,
    BufferSyncFailed,
};

struct DeliveryReport {
    DeliveryOutcome outcome = DeliveryOutcome::BufferedOffline;
    int http_code = 0;
    std::size_t delivered_count = 0;
};

/**
 * @brief Координатор доставки та RAM-буферизації телеметрії (спільний для прошивки та unit-тестів).
 */
class TelemetryDeliveryCoordinator {
public:
    template <std::size_t Capacity, typename SendFn>
    static DeliveryReport processMeasurement(
        const DeviceConfig& cfg,
        RingBuffer<EnergyMeasurement, Capacity>& buffer,
        EnergyMeasurement& meas,
        bool network_ready,
        std::size_t max_batch_size,
        SendFn&& send_fn
    ) {
        DeliveryReport report{};

        // Якщо час ще не синхронізовано через NTP -> зберігаємо з uptime_sec у RAM-буфері без відправки
        if (!meas.time_synced) {
            meas.is_buffered = true;
            buffer.push(meas);
            report.outcome = DeliveryOutcome::BufferedAwaitingNtp;
            return report;
        }

        // Після синхронізації NTP оновлюємо відносні мітки часу всіх очікуючих записів у буфері
        buffer.resolveUnsyncedTimestamps(meas.epoch_utc, meas.uptime_sec);

        // Випадок 1: мережа доступна і буфер порожній -> пряма доставка нового вимірювання
        if (network_ready && buffer.isEmpty()) {
            meas.is_buffered = false;
            std::string response_body;
            const int code = send_fn(cfg, std::vector<EnergyMeasurement>{meas}, response_body);
            report.http_code = code;
            if (code == 200 || code == 201) {
                report.outcome = DeliveryOutcome::DeliveredDirect;
                report.delivered_count = 1;
                return report;
            }
            // Помилка доставки нового вимірювання -> позначаємо is_buffered=true і додаємо в RAM-буфер
            meas.is_buffered = true;
            buffer.push(meas);
            report.outcome = DeliveryOutcome::BufferedAfterDirectFailure;
            return report;
        }

        // Випадок 2: офлайн або в буфері вже є черга -> нове вимірювання стає в буфер з is_buffered=true
        meas.is_buffered = true;
        buffer.push(meas);

        if (!network_ready) {
            report.outcome = DeliveryOutcome::BufferedOffline;
            return report;
        }

        // Спроба дослати батч із початку черги; при помилці записи залишаються в буфері без дублювання
        const auto batch = buffer.peekBatch(max_batch_size);
        std::string response_body;
        const int code = send_fn(cfg, batch, response_body);
        report.http_code = code;
        if (code == 200 || code == 201) {
            buffer.discardFront(batch.size());
            report.outcome = DeliveryOutcome::SyncedFromBuffer;
            report.delivered_count = batch.size();
        } else {
            report.outcome = DeliveryOutcome::BufferSyncFailed;
        }
        return report;
    }
};

}  // namespace energymon

#endif  // ENERGY_MONITOR_API_CLIENT_H
