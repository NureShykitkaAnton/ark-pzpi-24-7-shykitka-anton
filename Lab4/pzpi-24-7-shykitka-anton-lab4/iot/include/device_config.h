/**
 * @file device_config.h
 * @brief Функції налаштування IoT-клієнта EnergyMonitor: структура параметрів,
 *        валідація, збереження в NVS (Preferences) ESP32 та інтерактивний Serial CLI.
 */

#ifndef ENERGY_MONITOR_DEVICE_CONFIG_H
#define ENERGY_MONITOR_DEVICE_CONFIG_H

#include <cstdint>
#include <iomanip>
#include <sstream>
#include <string>
#include <vector>

#ifdef ARDUINO
#include <Preferences.h>
#endif

namespace energymon {

constexpr int kMinSamplingIntervalSec = 1;
constexpr int kMaxSamplingIntervalSec = 60;
constexpr double kMinCalibrationFactor = 0.01;
constexpr double kMaxCalibrationFactor = 500.0;

/**
 * @brief Конфігурація вимірювального вузла ESP32 (зберігається в NVS-пам'яті).
 */
struct DeviceConfig {
    std::string device_uid = "ESP32-MAIN-01";
    std::string wifi_ssid = "Wokwi-GUEST";
    std::string wifi_password = "";
    std::string api_endpoint = "https://api.energymon.localhost/api/v1/telemetry/ingest";
    std::string device_api_token = "em_iot_demo_token_replace_me";

    int sampling_interval_sec = 5;
    double nominal_voltage = 230.0;
    double max_current_limit = 25.0;
    double spike_threshold_watts = 800.0;
    double voltage_calibration = 1.0;
    double current_calibration = 1.0;
    bool simulate_offline = false;
    bool allow_insecure_tls = true;  // Для локального self-signed сертифіката Traefik / Wokwi
};

/**
 * @brief Результат виконання команди Serial CLI.
 */
struct CliCommandResult {
    bool ok = true;
    bool config_changed = false;
    bool request_status = false;
    bool request_buffer_info = false;
    std::string message;
};

/**
 * @brief Менеджер конфігурації та парсер команд налаштування через Serial-консоль.
 */
class DeviceConfigManager {
public:
    static std::string maskToken(const std::string& token) {
        if (token.size() <= 10) {
            return "***";
        }
        return token.substr(0, 7) + "..." + token.substr(token.size() - 4);
    }

    static std::string formatConfigSummary(const DeviceConfig& cfg) {
        std::ostringstream oss;
        oss << std::fixed << std::setprecision(2);
        oss << "=== Конфігурація IoT-клієнта EnergyMonitor ===\n"
            << "  device_uid:            " << cfg.device_uid << "\n"
            << "  wifi_ssid:             " << cfg.wifi_ssid << "\n"
            << "  api_endpoint:          " << cfg.api_endpoint << "\n"
            << "  device_api_token:      " << maskToken(cfg.device_api_token) << "\n"
            << "  sampling_interval_sec: " << cfg.sampling_interval_sec << " s\n"
            << "  nominal_voltage:       " << cfg.nominal_voltage << " V\n"
            << "  max_current_limit:     " << cfg.max_current_limit << " A\n"
            << "  spike_threshold_watts: " << cfg.spike_threshold_watts << " W\n"
            << "  voltage_calibration:   " << cfg.voltage_calibration << "\n"
            << "  current_calibration:   " << cfg.current_calibration << "\n"
            << "  simulate_offline:      " << (cfg.simulate_offline ? "ON" : "OFF") << "\n";
        return oss.str();
    }

    static std::string helpText() {
        return "Доступні команди налаштування IoT-клієнта:\n"
               "  help                           - показати довідку\n"
               "  config                         - вивести поточні налаштування\n"
               "  status                         - вивести поточний стан датчика і Wi-Fi\n"
               "  buffer                         - стан кільцевого RAM-буфера\n"
               "  set wifi <ssid> [password]     - задати параметри Wi-Fi\n"
               "  set url <https://...>          - задати URL серверного API\n"
               "  set token <em_iot_...>         - задати X-Device-Token\n"
               "  set interval <1..60>           - задати інтервал опитування (сек)\n"
               "  set cal <v_cal> <i_cal>        - калібрувальні коефіцієнти U та I\n"
               "  set limits <i_max> <spike_w>   - ліміт струму (А) та поріг стрибка (Вт)\n"
               "  offline <on|off>               - імітація обриву зв'язку для тесту буфера\n"
               "  reset                          - скинути налаштування за замовчуванням\n";
    }

    /**
     * @brief Обробляє текстову команду налаштування з Serial CLI.
     */
    static CliCommandResult applyCommand(DeviceConfig& cfg, const std::string& raw_line) {
        std::istringstream iss(raw_line);
        std::vector<std::string> tokens;
        std::string tok;
        while (iss >> tok) {
            tokens.push_back(tok);
        }

        if (tokens.empty()) {
            return {true, false, false, false, ""};
        }

        const std::string& cmd = tokens[0];
        if (cmd == "help") {
            return {true, false, false, false, helpText()};
        }
        if (cmd == "config") {
            return {true, false, false, false, formatConfigSummary(cfg)};
        }
        if (cmd == "status") {
            return {true, false, true, false, ""};
        }
        if (cmd == "buffer") {
            return {true, false, false, true, ""};
        }
        if (cmd == "reset") {
            cfg = DeviceConfig{};
            return {true, true, false, false, "Налаштування скинуто до значень за замовчуванням."};
        }
        if (cmd == "offline" && tokens.size() >= 2) {
            if (tokens[1] == "on") {
                cfg.simulate_offline = true;
                return {true, true, false, false, "Режим імітації офлайн увімкнено (дані пишуться в RAM-буфер)."};
            }
            if (tokens[1] == "off") {
                cfg.simulate_offline = false;
                return {true, true, false, false, "Режим імітації офлайн вимкнено (відновлення синхронізації)."};
            }
            return {false, false, false, false, "Помилка: використовуйте 'offline on' або 'offline off'."};
        }

        if (cmd == "set" && tokens.size() >= 3) {
            const std::string& key = tokens[1];
            if (key == "wifi") {
                cfg.wifi_ssid = tokens[2];
                cfg.wifi_password = (tokens.size() >= 4) ? tokens[3] : "";
                return {true, true, false, false, "Оновлено Wi-Fi SSID: " + cfg.wifi_ssid};
            }
            if (key == "url") {
                if (tokens[2].rfind("http://", 0) != 0 && tokens[2].rfind("https://", 0) != 0) {
                    return {false, false, false, false, "Помилка: URL повинен починатися з https:// або http://"};
                }
                cfg.api_endpoint = tokens[2];
                return {true, true, false, false, "Оновлено URL API: " + cfg.api_endpoint};
            }
            if (key == "token") {
                if (tokens[2].size() < 8) {
                    return {false, false, false, false, "Помилка: занадто короткий X-Device-Token."};
                }
                cfg.device_api_token = tokens[2];
                return {true, true, false, false, "Оновлено X-Device-Token: " + maskToken(cfg.device_api_token)};
            }
            if (key == "interval") {
                try {
                    const int sec = std::stoi(tokens[2]);
                    if (sec < kMinSamplingIntervalSec || sec > kMaxSamplingIntervalSec) {
                        return {false, false, false, false, "Помилка: інтервал має бути від 1 до 60 сек."};
                    }
                    cfg.sampling_interval_sec = sec;
                    return {true, true, false, false, "Оновлено інтервал опитування: " + std::to_string(sec) + " с."};
                } catch (...) {
                    return {false, false, false, false, "Помилка: некоректне ціле число для інтервалу."};
                }
            }
            if (key == "cal" && tokens.size() >= 4) {
                try {
                    const double v_cal = std::stod(tokens[2]);
                    const double i_cal = std::stod(tokens[3]);
                    if (v_cal < kMinCalibrationFactor || v_cal > kMaxCalibrationFactor ||
                        i_cal < kMinCalibrationFactor || i_cal > kMaxCalibrationFactor) {
                        return {false, false, false, false, "Помилка: коефіцієнти калібрування поза допустимим діапазоном."};
                    }
                    cfg.voltage_calibration = v_cal;
                    cfg.current_calibration = i_cal;
                    return {true, true, false, false, "Оновлено калібрувальні коефіцієнти U та I."};
                } catch (...) {
                    return {false, false, false, false, "Помилка: некоректні числа для калібрування."};
                }
            }
            if (key == "limits" && tokens.size() >= 4) {
                try {
                    const double i_max = std::stod(tokens[2]);
                    const double spike_w = std::stod(tokens[3]);
                    if (i_max <= 0.0 || spike_w <= 0.0) {
                        return {false, false, false, false, "Помилка: ліміти мають бути додатними числами."};
                    }
                    cfg.max_current_limit = i_max;
                    cfg.spike_threshold_watts = spike_w;
                    return {true, true, false, false, "Оновлено граничні пороги струму та стрибка потужності."};
                } catch (...) {
                    return {false, false, false, false, "Помилка: некоректні числа для лімітів."};
                }
            }
        }

        return {false, false, false, false, "Невідома команда. Введіть 'help' для перегляду списку команд."};
    }

#ifdef ARDUINO
    static void loadFromNvs(DeviceConfig& cfg) {
        Preferences prefs;
        if (!prefs.begin("energymon", true)) {
            return;
        }
        cfg.device_uid = prefs.getString("uid", cfg.device_uid.c_str()).c_str();
        cfg.wifi_ssid = prefs.getString("ssid", cfg.wifi_ssid.c_str()).c_str();
        cfg.wifi_password = prefs.getString("pass", cfg.wifi_password.c_str()).c_str();
        cfg.api_endpoint = prefs.getString("url", cfg.api_endpoint.c_str()).c_str();
        cfg.device_api_token = prefs.getString("token", cfg.device_api_token.c_str()).c_str();
        cfg.sampling_interval_sec = prefs.getInt("interval", cfg.sampling_interval_sec);
        cfg.nominal_voltage = prefs.getDouble("nom_v", cfg.nominal_voltage);
        cfg.max_current_limit = prefs.getDouble("max_i", cfg.max_current_limit);
        cfg.spike_threshold_watts = prefs.getDouble("spike_w", cfg.spike_threshold_watts);
        cfg.voltage_calibration = prefs.getDouble("v_cal", cfg.voltage_calibration);
        cfg.current_calibration = prefs.getDouble("i_cal", cfg.current_calibration);
        prefs.end();
    }

    static void saveToNvs(const DeviceConfig& cfg) {
        Preferences prefs;
        if (!prefs.begin("energymon", false)) {
            return;
        }
        prefs.putString("uid", cfg.device_uid.c_str());
        prefs.putString("ssid", cfg.wifi_ssid.c_str());
        prefs.putString("pass", cfg.wifi_password.c_str());
        prefs.putString("url", cfg.api_endpoint.c_str());
        prefs.putString("token", cfg.device_api_token.c_str());
        prefs.putInt("interval", cfg.sampling_interval_sec);
        prefs.putDouble("nom_v", cfg.nominal_voltage);
        prefs.putDouble("max_i", cfg.max_current_limit);
        prefs.putDouble("spike_w", cfg.spike_threshold_watts);
        prefs.putDouble("v_cal", cfg.voltage_calibration);
        prefs.putDouble("i_cal", cfg.current_calibration);
        prefs.end();
    }
#endif
};

}  // namespace energymon

#endif  // ENERGY_MONITOR_DEVICE_CONFIG_H
