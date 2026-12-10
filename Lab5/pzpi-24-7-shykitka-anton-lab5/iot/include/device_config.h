/**
 * @file device_config.h
 * @brief Функції налаштування IoT-клієнта EnergyMonitor: структура параметрів,
 *        валідація, збереження в NVS (Preferences) ESP32 та інтерактивний Serial CLI.
 */

#ifndef ENERGY_MONITOR_DEVICE_CONFIG_H
#define ENERGY_MONITOR_DEVICE_CONFIG_H

#include <cmath>
#include <cstdint>
#include <iomanip>
#include <map>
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

// Довірений кореневий CA (ISRG Root X1) для перевірки TLS-сертифіката сервера за замовчуванням
constexpr const char* kDefaultTrustedRootCaPem =
    "-----BEGIN CERTIFICATE-----\n"
    "MIIFazCCA1OgAwIBAgIRAIIQz7DSQONZRGPgu2OCiwAwDQYJKoZIhvcNAQELBQAw\n"
    "TzELMAkGA1UEBhMCVVMxKTAnBgNVBAoTIEludGVybmV0IFNlY3VyaXR5IFJlc2Vh\n"
    "cmNoIEdyb3VwMRUwEwYDVQQDEwxJU1JHIFJvb3QgWDEwHhcNMTUwNjA0MTEwNDM4\n"
    "WhcNMzUwNjA0MTEwNDM4WjBPMQswCQYDVQQGEwJVUzEpMCcGA1UEChMgSW50ZXJu\n"
    "ZXQgU2VjdXJpdHkgUmVzZWFyY2ggR3JvdXAxFTATBgNVBAMTDElTUkcgUm9vdCBY\n"
    "MTCCAiIwDQYJKoZIhvcNAQEBBQADggIPADCCAgoCggIBAK3oJHP0FDfzm54rVygc\n"
    "h77ct984kIxuPOZXoHj3dcKi/vVqbvYATyjb3miGbESTtrFj/RQSa78f0uoxmyF+\n"
    "0TM8ukj13Xnfs7j/EvEhmkvBioZxaUpmZmyPfjxwv60pIgbz5MDmgK7iS4+3mX6U\n"
    "A5/TR5d8mUgjU+g4rk8Kb4Mu0UlXjIB0ttov0DiNewNwIRt18jA8+o+u3dpjq+sW\n"
    "T8KOEUt+zwvo/7V3LvSye0rgTBIlDHCNAymg4VMk7BPZ7hm/ELNKjD+Jo2FR3qyH\n"
    "B5T0Y3HsLuJvW5iB4YlcNHlsdu87kGJ55tukmi8mxdAQ4Q7e2RCOFvu396j3x+UC\n"
    "B5iPNgiV5+I3lg02dZ77DnKxHZu8A/lJBdiB3QW0KtZB6awBdpUKD9jf1b0SHzUv\n"
    "KBds0pjBqAlkd25HN7rOrFleaJ1/ctaJxQZBKT5ZPt0m9STJEadao0xAH0ahmbWn\n"
    "OlFuhjuefXKnEgV4We0+UXgVCwOPjdAvBbI+e0ocS3MFEvzG6uBQE3xDk3SzynTn\n"
    "jh8BCNAw1FtxNrQHusEwMFxIt4I7mKZ9YIqioymCzLq9gwQbooMDQaHWBfEbwrbw\n"
    "qHyGO0aoSCqI3Haadr8faqU9GY/rOPNk3sgrDQoo//fb4hVC1CLQJ13hef4Y53CI\n"
    "rU7m2Ys6xt0nUW7/vGT1M0NPAgMBAAGjQjBAMA4GA1UdDwEB/wQEAwIBBjAPBgNV\n"
    "HRMBAf8EBTADAQH/MB0GA1UdDgQWBBR5tFnme7bl5AFzgAiIyBpY9umbbjANBgkq\n"
    "hkiG9w0BAQsFAAOCAgEAVR9YqbyyqFDQDLHYGmkgJykIrGF1XIpu+ILlaS/V9lZL\n"
    "ubhzEFnTIZd+50xx+7LSYK05qAvqFyFWhfFQDlnrzuBZ6brJFe+GnY+EgPbk6ZGQ\n"
    "3BebYhtF8GaV0nxvwuo77x/Py9auJ/GpsMiu/X1+mvoiBOv/2X/qkSsisRcOj/KK\n"
    "NFtY2PwByVS5uCbMiogziUwthDyC3+6WVwW6LLv3xLfHTjuCvjHIInNzktHCgKQ5\n"
    "ORAzI4JMPJ+GslWYHb4phowim57iaztXOoJwTdwJx4nLCgdNbOhdjsnvzqvHu7Ur\n"
    "TkXWStAmzOVyyghqpZXjFaH3pO3JLF+l+/+sKAIuvtd7u+Nxe5AW0wdeRlN8NwdC\n"
    "jNPElpzVmbUq4JUagEiuTDkHzsxHpFKVK7q4+63SM1N95R1NbdWhscdCb+ZAJzVc\n"
    "oyi3B43njTOQ5yOf+1CceWxG1bQVs5ZufpsMljq4Ui0/1lvh+wjChP4kqKOJ2qxq\n"
    "4RgqsahDYVvTH9w7jXbyLeiNdd8XM2w9U/t7y0Ff/9yi0GE44Za4rF2LN9d11TPA\n"
    "mRGunUHBcnWEvgJBQl9nJEiU0Zsnvgc/ubhPgXRR4Xq37Z0j4r7g1SgEEzwxA57d\n"
    "emyPxgcYxn/eR44/KJ4EBs+lVDR3veyJm+kXQ99b21/+jh5Xos1AnX5iItreGCc=\n"
    "-----END CERTIFICATE-----\n";

/**
 * @brief Конфігурація вимірювального вузла ESP32 (зберігається в NVS-пам'яті).
 */
struct DeviceConfig {
    std::string device_uid = "ESP32-MAIN-01";
    std::string wifi_ssid = "Wokwi-GUEST";
    std::string wifi_password = "";
    std::string api_endpoint = "https://api.energymon.localhost/api/v1/telemetry/ingest";
    std::string device_api_token = "em_iot_demo_token_replace_me";
    std::string trusted_ca_pem = kDefaultTrustedRootCaPem;

    int sampling_interval_sec = 5;
    double nominal_voltage = 230.0;
    double max_current_limit = 25.0;
    double spike_threshold_watts = 800.0;
    double voltage_calibration = 1.0;
    double current_calibration = 1.0;
    bool simulate_offline = false;
    bool allow_insecure_tls = false;  // Перевірка TLS-сертифіката увімкнена за замовчуванням
#ifdef ENERGYMON_WOKWI_SIM
    bool simulation_mode = true;      // Режим програмного генератора Wokwi
#else
    bool simulation_mode = false;     // Режим реальних давачів АЦП (200 пар за 40 мс)
#endif
};

/**
 * @brief Результат виконання команди Serial CLI.
 */
struct CliCommandResult {
    bool ok = true;
    bool config_changed = false;
    bool wifi_changed = false;
    bool request_status = false;
    bool request_buffer_info = false;
    std::string message;
};

/**
 * @brief Менеджер конфігурації та парсер команд налаштування через Serial-консоль.
 */
class DeviceConfigManager {
public:
    /**
     * @brief Строгий парсинг цілого числа без допущення хвостових символів (відхиляє '10abc').
     */
    static bool parseStrictInt(const std::string& raw, int& out_value) {
        if (raw.empty()) {
            return false;
        }
        try {
            std::size_t pos = 0;
            const int val = std::stoi(raw, &pos);
            if (pos != raw.size()) {
                return false;
            }
            out_value = val;
            return true;
        } catch (...) {
            return false;
        }
    }

    /**
     * @brief Строгий парсинг дійсного числа без хвостових символів (відхиляє '1.2xyz', NaN/Inf).
     */
    static bool parseStrictDouble(const std::string& raw, double& out_value) {
        if (raw.empty()) {
            return false;
        }
        try {
            std::size_t pos = 0;
            const double val = std::stod(raw, &pos);
            if (pos != raw.size() || !std::isfinite(val)) {
                return false;
            }
            out_value = val;
            return true;
        } catch (...) {
            return false;
        }
    }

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
            << "  simulate_offline:      " << (cfg.simulate_offline ? "ON" : "OFF") << "\n"
            << "  tls_verify:            " << (cfg.allow_insecure_tls ? "INSECURE" : "CA_VERIFIED") << "\n"
            << "  acquisition_mode:      " << (cfg.simulation_mode ? "WOKWI_SIM" : "HARDWARE_ADC") << "\n";
        return oss.str();
    }

    static std::string helpText() {
        return "Доступні команди налаштування IoT-клієнта:\n"
               "  help                           - показати довідку\n"
               "  config                         - вивести поточні налаштування\n"
               "  status                         - вивести поточний стан датчика і Wi-Fi\n"
               "  buffer                         - стан кільцевого RAM-буфера\n"
               "  set wifi <ssid> [password]     - задати параметри Wi-Fi\n"
               "  set url <https://...>          - задати HTTPS URL серверного API\n"
               "  set token <em_iot_...>         - задати X-Device-Token\n"
               "  set interval <1..60>           - задати інтервал опитування (сек)\n"
               "  set cal <v_cal> <i_cal>        - калібрувальні коефіцієнти U та I\n"
               "  set limits <i_max> <spike_w>   - ліміт струму (А) та поріг стрибка (Вт)\n"
               "  set mode <hw|sim>              - режим АЦП давачів (hw) або симуляції Wokwi (sim)\n"
               "  offline <on|off>               - імітація обриву зв'язку для тесту буфера\n"
               "  reset                          - скинути налаштування та перепідключити Wi-Fi\n";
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
            return {true, false, false, false, false, ""};
        }

        const std::string& cmd = tokens[0];
        if (cmd == "help") {
            return {true, false, false, false, false, helpText()};
        }
        if (cmd == "config") {
            return {true, false, false, false, false, formatConfigSummary(cfg)};
        }
        if (cmd == "status") {
            return {true, false, false, true, false, ""};
        }
        if (cmd == "buffer") {
            return {true, false, false, false, true, ""};
        }
        if (cmd == "reset") {
            cfg = DeviceConfig{};
            return {true, true, true, false, false, "Налаштування скинуто до значень за замовчуванням."};
        }
        if (cmd == "offline" && tokens.size() >= 2) {
            if (tokens[1] == "on") {
                cfg.simulate_offline = true;
                return {true, true, false, false, false, "Режим імітації офлайн увімкнено (дані пишуться в RAM-буфер)."};
            }
            if (tokens[1] == "off") {
                cfg.simulate_offline = false;
                return {true, true, false, false, false, "Режим імітації офлайн вимкнено (відновлення синхронізації)."};
            }
            return {false, false, false, false, false, "Помилка: використовуйте 'offline on' або 'offline off'."};
        }

        if (cmd == "set" && tokens.size() >= 3) {
            const std::string& key = tokens[1];
            if (key == "wifi") {
                cfg.wifi_ssid = tokens[2];
                cfg.wifi_password = (tokens.size() >= 4) ? tokens[3] : "";
                return {true, true, true, false, false, "Оновлено Wi-Fi SSID: " + cfg.wifi_ssid};
            }
            if (key == "url") {
                if (tokens[2].rfind("https://", 0) != 0) {
                    return {false, false, false, false, false, "Помилка: дозволено лише захищений HTTPS URL (https://...)."};
                }
                cfg.api_endpoint = tokens[2];
                return {true, true, false, false, false, "Оновлено URL API: " + cfg.api_endpoint};
            }
            if (key == "token") {
                if (tokens[2].size() < 8) {
                    return {false, false, false, false, false, "Помилка: занадто короткий X-Device-Token."};
                }
                cfg.device_api_token = tokens[2];
                return {true, true, false, false, false, "Оновлено X-Device-Token: " + maskToken(cfg.device_api_token)};
            }
            if (key == "interval") {
                int sec = 0;
                if (!parseStrictInt(tokens[2], sec)) {
                    return {false, false, false, false, false, "Помилка: некоректне ціле число для інтервалу."};
                }
                if (sec < kMinSamplingIntervalSec || sec > kMaxSamplingIntervalSec) {
                    return {false, false, false, false, false, "Помилка: інтервал має бути від 1 до 60 сек."};
                }
                cfg.sampling_interval_sec = sec;
                return {true, true, false, false, false, "Оновлено інтервал опитування: " + std::to_string(sec) + " с."};
            }
            if (key == "cal" && tokens.size() >= 4) {
                double v_cal = 0.0;
                double i_cal = 0.0;
                if (!parseStrictDouble(tokens[2], v_cal) || !parseStrictDouble(tokens[3], i_cal)) {
                    return {false, false, false, false, false, "Помилка: некоректні числа для калібрування."};
                }
                if (v_cal < kMinCalibrationFactor || v_cal > kMaxCalibrationFactor ||
                    i_cal < kMinCalibrationFactor || i_cal > kMaxCalibrationFactor) {
                    return {false, false, false, false, false, "Помилка: коефіцієнти калібрування поза допустимим діапазоном."};
                }
                cfg.voltage_calibration = v_cal;
                cfg.current_calibration = i_cal;
                return {true, true, false, false, false, "Оновлено калібрувальні коефіцієнти U та I."};
            }
            if (key == "limits" && tokens.size() >= 4) {
                double i_max = 0.0;
                double spike_w = 0.0;
                if (!parseStrictDouble(tokens[2], i_max) || !parseStrictDouble(tokens[3], spike_w)) {
                    return {false, false, false, false, false, "Помилка: некоректні числа для лімітів."};
                }
                if (i_max <= 0.0 || spike_w <= 0.0) {
                    return {false, false, false, false, false, "Помилка: ліміти мають бути додатними числами."};
                }
                cfg.max_current_limit = i_max;
                cfg.spike_threshold_watts = spike_w;
                return {true, true, false, false, false, "Оновлено граничні пороги струму та стрибка потужності."};
            }
            if (key == "mode") {
                if (tokens[2] == "hw") {
                    cfg.simulation_mode = false;
                    return {true, true, false, false, false, "Активовано режим реальних давачів АЦП (200 пар за 40 мс)."};
                }
                if (tokens[2] == "sim") {
                    cfg.simulation_mode = true;
                    return {true, true, false, false, false, "Активовано режим програмної симуляції Wokwi."};
                }
                return {false, false, false, false, false, "Помилка: використовуйте 'set mode hw' або 'set mode sim'."};
            }
        }

        return {false, false, false, false, false, "Невідома команда. Введіть 'help' для перегляду списку команд."};
    }

    /**
     * @brief Експортує параметри конфігурації у словник ключ-значення (еквівалент NVS-сховища для тестів).
     */
    static std::map<std::string, std::string> saveToKeyValueStore(const DeviceConfig& cfg) {
        return {
            {"uid", cfg.device_uid},
            {"ssid", cfg.wifi_ssid},
            {"pass", cfg.wifi_password},
            {"url", cfg.api_endpoint},
            {"token", cfg.device_api_token},
            {"interval", std::to_string(cfg.sampling_interval_sec)},
            {"nom_v", std::to_string(cfg.nominal_voltage)},
            {"max_i", std::to_string(cfg.max_current_limit)},
            {"spike_w", std::to_string(cfg.spike_threshold_watts)},
            {"v_cal", std::to_string(cfg.voltage_calibration)},
            {"i_cal", std::to_string(cfg.current_calibration)},
            {"sim_mode", cfg.simulation_mode ? "1" : "0"},
        };
    }

    /**
     * @brief Завантажує збережені параметри конфігурації зі словника (симуляція перезапуску пристрою).
     */
    static void loadFromKeyValueStore(
        DeviceConfig& cfg, const std::map<std::string, std::string>& store
    ) {
        auto get_str = [&](const std::string& k, std::string& target) {
            auto it = store.find(k);
            if (it != store.end()) {
                target = it->second;
            }
        };
        get_str("uid", cfg.device_uid);
        get_str("ssid", cfg.wifi_ssid);
        get_str("pass", cfg.wifi_password);
        get_str("url", cfg.api_endpoint);
        get_str("token", cfg.device_api_token);

        int int_val = 0;
        if (store.count("interval") && parseStrictInt(store.at("interval"), int_val)) {
            cfg.sampling_interval_sec = int_val;
        }
        double dbl_val = 0.0;
        if (store.count("nom_v") && parseStrictDouble(store.at("nom_v"), dbl_val)) {
            cfg.nominal_voltage = dbl_val;
        }
        if (store.count("max_i") && parseStrictDouble(store.at("max_i"), dbl_val)) {
            cfg.max_current_limit = dbl_val;
        }
        if (store.count("spike_w") && parseStrictDouble(store.at("spike_w"), dbl_val)) {
            cfg.spike_threshold_watts = dbl_val;
        }
        if (store.count("v_cal") && parseStrictDouble(store.at("v_cal"), dbl_val)) {
            cfg.voltage_calibration = dbl_val;
        }
        if (store.count("i_cal") && parseStrictDouble(store.at("i_cal"), dbl_val)) {
            cfg.current_calibration = dbl_val;
        }
        if (store.count("sim_mode")) {
            cfg.simulation_mode = (store.at("sim_mode") == "1");
        }
    }

    /**
     * @brief Виконує CLI-команду із викликом колбеків збереження NVS та перепідключення Wi-Fi + NTP.
     */
    template <typename SaveFn, typename ReconnectFn>
    static CliCommandResult executeCommandLifecycle(
        DeviceConfig& cfg,
        const std::string& raw_line,
        SaveFn&& save_fn,
        ReconnectFn&& reconnect_fn
    ) {
        const auto res = applyCommand(cfg, raw_line);
        if (res.config_changed) {
            save_fn(cfg);
        }
        if (res.wifi_changed) {
            reconnect_fn(cfg);
        }
        return res;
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
        cfg.simulation_mode = prefs.getBool("sim_mode", cfg.simulation_mode);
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
        prefs.putBool("sim_mode", cfg.simulation_mode);
        prefs.end();
    }
#endif
};

}  // namespace energymon

#endif  // ENERGY_MONITOR_DEVICE_CONFIG_H
