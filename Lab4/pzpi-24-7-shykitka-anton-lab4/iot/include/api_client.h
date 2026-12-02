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
     * @brief Надсилає пакет вимірювань на сервер за протоколом HTTPS/HTTP із заголовком X-Device-Token.
     * @return HTTP-код відповіді (201 при успішному прийомі) або від'ємне значення при помилці мережі.
     */
    static int sendBatch(
        const DeviceConfig& cfg,
        const std::vector<EnergyMeasurement>& batch,
        std::string& response_body_out
    ) {
        if (cfg.simulate_offline || WiFi.status() != WL_CONNECTED || batch.empty()) {
            return -1;
        }

        const std::string payload = buildIngestPayloadJson(batch);
        HTTPClient http;
        http.setTimeout(5000);

        bool began = false;
        if (cfg.api_endpoint.rfind("https://", 0) == 0) {
            WiFiClientSecure client;
            if (cfg.allow_insecure_tls) {
                client.setInsecure();
            }
            began = http.begin(client, cfg.api_endpoint.c_str());
            if (!began) {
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

        began = http.begin(cfg.api_endpoint.c_str());
        if (!began) {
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

}  // namespace energymon

#endif  // ENERGY_MONITOR_API_CLIENT_H
