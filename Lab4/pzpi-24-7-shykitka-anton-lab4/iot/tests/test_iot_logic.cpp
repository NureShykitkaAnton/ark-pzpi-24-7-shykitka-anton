/**
 * @file test_iot_logic.cpp
 * @brief Автоматизовані модульні тести бізнес-логіки та функцій налаштування
 *        IoT-клієнта EnergyMonitor (C++17).
 */

#include <cassert>
#include <cmath>
#include <iostream>
#include <string>
#include <vector>

#include "../include/api_client.h"
#include "../include/device_config.h"
#include "../include/energy_math.h"
#include "../include/ring_buffer.h"

using namespace energymon;

static bool approxEqual(double a, double b, double eps = 0.05) {
    return std::fabs(a - b) <= eps;
}

static void testRmsAndActivePowerMath() {
    std::vector<double> u_wave;
    std::vector<double> i_wave;

    // 1. Активне навантаження (cos(phi) = 1.0): 230 В * 10 А = 2300 Вт
    EnergyMathProcessor::synthesizeAcWaveforms(230.0, 10.0, 0.0, 200, u_wave, i_wave);
    auto m1 = EnergyMathProcessor::computeFromWaveforms(
        u_wave, i_wave, 1.0, 1.0, 200.0, 800.0, 25.0, 230.0, 1795996800
    );
    assert(approxEqual(m1.voltage_rms, 230.0, 0.5));
    assert(approxEqual(m1.current_rms, 10.0, 0.05));
    assert(approxEqual(m1.active_power, 2300.0, 5.0));
    assert(approxEqual(m1.power_factor, 1.0, 0.01));
    assert(m1.is_spike == true);
    assert(m1.is_overload == false);
    assert(m1.is_voltage_alert == false);

    // 2. Реактивне навантаження (зсув фази pi/3 -> cos(phi) = 0.5): 230 * 10 * 0.5 = 1150 Вт
    EnergyMathProcessor::synthesizeAcWaveforms(
        230.0, 10.0, kPi / 3.0, 200, u_wave, i_wave
    );
    auto m2 = EnergyMathProcessor::computeFromWaveforms(
        u_wave, i_wave, 1.0, 1.0, 1100.0, 800.0, 25.0, 230.0, 1795996805
    );
    assert(approxEqual(m2.active_power, 1150.0, 5.0));
    assert(approxEqual(m2.power_factor, 0.5, 0.01));
    assert(m2.is_spike == false);

    // 3. Перевантаження струмом (> 25 А) та знижена напруга (< 207 В за ДСТУ EN 50160)
    EnergyMathProcessor::synthesizeAcWaveforms(195.0, 28.0, 0.0, 200, u_wave, i_wave);
    auto m3 = EnergyMathProcessor::computeFromWaveforms(
        u_wave, i_wave, 1.0, 1.0, 1000.0, 800.0, 25.0, 230.0, 1795996810, 3
    );
    assert(m3.is_overload == true);
    assert(m3.is_voltage_alert == true);

    // 4. Перевірка цифрової фільтрації ковзним середнім із вікном 3 на зашумленому сигналі
    const std::vector<double> noisy = {0.0, 9.0, 0.0, 9.0, 0.0, 9.0};
    const auto smoothed = EnergyMathProcessor::applyMovingAverage(noisy, 3);
    assert(smoothed.size() == noisy.size());
    assert(approxEqual(smoothed[2], 3.0, 0.001));
    assert(approxEqual(smoothed[3], 6.0, 0.001));
    assert(approxEqual(smoothed[4], 3.0, 0.001));

    // Згладжування з вікном 3 зменшує високочастотні викиди АЦП у розрахунку RMS
    EnergyMathProcessor::synthesizeAcWaveforms(230.0, 10.0, 0.0, 200, u_wave, i_wave);
    std::vector<double> u_noisy = u_wave;
    for (std::size_t k = 0; k < u_noisy.size(); ++k) {
        u_noisy[k] += (k % 2 == 0) ? 30.0 : -30.0;
    }
    auto m_raw = EnergyMathProcessor::computeFromWaveforms(
        u_noisy, i_wave, 1.0, 1.0, 0.0, 800.0, 25.0, 230.0, 1795996815, 1
    );
    auto m_filt = EnergyMathProcessor::computeFromWaveforms(
        u_noisy, i_wave, 1.0, 1.0, 0.0, 800.0, 25.0, 230.0, 1795996815, 3
    );
    assert(std::fabs(m_filt.voltage_rms - 230.0) < std::fabs(m_raw.voltage_rms - 230.0));

    // 5. Перевірка перетворення 200 пар сирих 12-бітних відліків АЦП та калібрування
    std::vector<double> adc_u;
    std::vector<double> adc_i;
    adc_u.reserve(kAdcSamplesPerWindow);
    adc_i.reserve(kAdcSamplesPerWindow);
    for (std::size_t k = 0; k < kAdcSamplesPerWindow; ++k) {
        const double angle = (4.0 * kPi * static_cast<double>(k)) / static_cast<double>(kAdcSamplesPerWindow);
        const int raw_u = static_cast<int>(std::lround(2048.0 + 1000.0 * std::sin(angle)));
        const int raw_i = static_cast<int>(std::lround(2048.0 + 500.0 * std::sin(angle)));
        adc_u.push_back(EnergyMathProcessor::convertAdcCountsToVolts(raw_u));
        adc_i.push_back(EnergyMathProcessor::convertAdcCountsToVolts(raw_i));
    }
    auto m_hw = EnergyMathProcessor::computeFromWaveforms(
        adc_u, adc_i, 403.5, 35.1, 0.0, 800.0, 25.0, 230.0, 1795996820, 3
    );
    assert(m_hw.voltage_rms > 220.0 && m_hw.voltage_rms < 240.0);
    assert(m_hw.current_rms > 9.5 && m_hw.current_rms < 10.5);
    assert(approxEqual(m_hw.power_factor, 1.0, 0.02));

    std::cout << "[PASS] testRmsAndActivePowerMath\n";
}

static void testRingBufferOfflineStorageAndWrapAround() {
    RingBuffer<EnergyMeasurement, 3> buf;
    assert(buf.isEmpty());
    assert(buf.capacity() == 3);

    EnergyMeasurement e1{};
    e1.epoch_utc = 100;
    e1.active_power = 500.0;
    e1.is_buffered = true;

    EnergyMeasurement e2{};
    e2.epoch_utc = 105;
    e2.active_power = 1500.0;
    e2.is_buffered = true;

    EnergyMeasurement e3{};
    e3.epoch_utc = 110;
    e3.active_power = 2200.0;
    e3.is_buffered = true;

    EnergyMeasurement e4{};
    e4.epoch_utc = 115;
    e4.active_power = 800.0;
    e4.is_buffered = true;

    assert(buf.push(e1) == false);
    assert(buf.push(e2) == false);
    assert(buf.push(e3) == false);
    assert(buf.isFull());

    // 4-й запис має перезаписати найстаріший (e1) та збільшити overflowCount
    assert(buf.push(e4) == true);
    assert(buf.size() == 3);
    assert(buf.overflowCount() == 1);

    auto batch = buf.peekBatch(2);
    assert(batch.size() == 2);
    assert(batch[0].epoch_utc == 105);
    assert(batch[1].epoch_utc == 110);

    // Після підтвердження HTTP 201 видаляємо доставлені 2 записи
    assert(buf.discardFront(2) == 2);
    assert(buf.size() == 1);

    EnergyMeasurement last{};
    assert(buf.pop(last) == true);
    assert(last.epoch_utc == 115);
    assert(buf.isEmpty());

    std::cout << "[PASS] testRingBufferOfflineStorageAndWrapAround\n";
}

static void testDeviceConfigCliAndValidation() {
    DeviceConfig cfg;
    assert(cfg.allow_insecure_tls == false);
    assert(!cfg.trusted_ca_pem.empty());

    auto r1 = DeviceConfigManager::applyCommand(cfg, "set wifi HomeNet SecretPass");
    assert(r1.ok && r1.config_changed && r1.wifi_changed);
    assert(cfg.wifi_ssid == "HomeNet");
    assert(cfg.wifi_password == "SecretPass");

    // HTTP заборонено для передачі X-Device-Token
    auto r_http = DeviceConfigManager::applyCommand(
        cfg, "set url http://insecure.example.com/api/v1/telemetry/ingest"
    );
    assert(!r_http.ok && !r_http.config_changed);

    auto r2 = DeviceConfigManager::applyCommand(
        cfg, "set url https://api.energymon.localhost/api/v1/telemetry/ingest"
    );
    assert(r2.ok && r2.config_changed && !r2.wifi_changed);

    auto r3 = DeviceConfigManager::applyCommand(cfg, "set interval 10");
    assert(r3.ok && !r3.wifi_changed && cfg.sampling_interval_sec == 10);

    auto r_bad_interval = DeviceConfigManager::applyCommand(cfg, "set interval 500");
    assert(!r_bad_interval.ok);
    assert(cfg.sampling_interval_sec == 10);

    // Строга перевірка числових параметрів: хвостові символи мають відхилятися
    auto r_garbage_interval = DeviceConfigManager::applyCommand(cfg, "set interval 10abc");
    assert(!r_garbage_interval.ok && !r_garbage_interval.config_changed);
    assert(cfg.sampling_interval_sec == 10);

    auto r_garbage_cal = DeviceConfigManager::applyCommand(cfg, "set cal 1.2xyz 0.98");
    assert(!r_garbage_cal.ok && !r_garbage_cal.config_changed);

    auto r_garbage_limits = DeviceConfigManager::applyCommand(cfg, "set limits 25a 800");
    assert(!r_garbage_limits.ok && !r_garbage_limits.config_changed);

    auto r_cal = DeviceConfigManager::applyCommand(cfg, "set cal 1.02 0.98");
    assert(r_cal.ok && approxEqual(cfg.voltage_calibration, 1.02, 0.001));

    auto r_mode_sim = DeviceConfigManager::applyCommand(cfg, "set mode sim");
    assert(r_mode_sim.ok && cfg.simulation_mode == true);
    auto r_mode_hw = DeviceConfigManager::applyCommand(cfg, "set mode hw");
    assert(r_mode_hw.ok && cfg.simulation_mode == false);

    auto r_off = DeviceConfigManager::applyCommand(cfg, "offline on");
    assert(r_off.ok && cfg.simulate_offline == true);

    auto r_reset = DeviceConfigManager::applyCommand(cfg, "reset");
    assert(r_reset.ok && r_reset.wifi_changed && cfg.sampling_interval_sec == 5 && !cfg.simulate_offline);

    std::cout << "[PASS] testDeviceConfigCliAndValidation\n";
}

static void testTlsTransportValidationAndJsonPayload() {
    DeviceConfig cfg;
    assert(TelemetryApiClient::isHttpsEndpoint(cfg.api_endpoint) == true);
    assert(TelemetryApiClient::validateTransportConfig(cfg) == 0);

    cfg.api_endpoint = "http://plain.example.com/api/v1/telemetry/ingest";
    assert(TelemetryApiClient::isHttpsEndpoint(cfg.api_endpoint) == false);
    assert(TelemetryApiClient::validateTransportConfig(cfg) == -3);

    cfg.api_endpoint = "https://api.energymon.localhost/api/v1/telemetry/ingest";
    cfg.trusted_ca_pem.clear();
    assert(TelemetryApiClient::validateTransportConfig(cfg) == -4);

    EnergyMeasurement s{};
    s.epoch_utc = 1795996800;  // 2026-11-30T00:00:00Z
    s.voltage_rms = 229.50;
    s.current_rms = 10.250;
    s.active_power = 2305.45;
    s.power_factor = 0.980;
    s.is_buffered = true;

    const std::string iso = TelemetryApiClient::formatIso8601Utc(s.epoch_utc);
    assert(iso == "2026-11-30T00:00:00Z");

    const std::string json = TelemetryApiClient::buildIngestPayloadJson({s});
    assert(json.find("\"samples\":[{") != std::string::npos);
    assert(json.find("\"recorded_at\":\"2026-11-30T00:00:00Z\"") != std::string::npos);
    assert(json.find("\"voltage_rms\":229.50") != std::string::npos);
    assert(json.find("\"current_rms\":10.250") != std::string::npos);
    assert(json.find("\"active_power\":2305.45") != std::string::npos);
    assert(json.find("\"power_factor\":0.980") != std::string::npos);
    assert(json.find("\"is_buffered\":true") != std::string::npos);

    std::cout << "[PASS] testTlsTransportValidationAndJsonPayload\n";
}

static void testDeliveryErrorsRetryAndBufferedFlag() {
    DeviceConfig cfg;
    RingBuffer<EnergyMeasurement, 10> buf;
    std::vector<EnergyMeasurement> delivered_on_server;
    int next_http_code = 201;

    auto mock_send = [&](const DeviceConfig&,
                         const std::vector<EnergyMeasurement>& batch,
                         std::string&) -> int {
        if (next_http_code == 200 || next_http_code == 201) {
            for (const auto& item : batch) {
                delivered_on_server.push_back(item);
            }
        }
        return next_http_code;
    };

    // 1. Пряма доставка при порожньому буфері -> is_buffered == false
    EnergyMeasurement m1{};
    m1.epoch_utc = 1796000000;
    m1.uptime_sec = 5;
    m1.time_synced = true;
    m1.active_power = 500.0;
    auto rep1 = TelemetryDeliveryCoordinator::processMeasurement(cfg, buf, m1, true, 5, mock_send);
    assert(rep1.outcome == DeliveryOutcome::DeliveredDirect);
    assert(buf.isEmpty());
    assert(delivered_on_server.size() == 1);
    assert(delivered_on_server[0].is_buffered == false);

    // 2. Помилка HTTP 500 при прямій доставці -> збереження в буфер із is_buffered == true
    next_http_code = 500;
    EnergyMeasurement m2{};
    m2.epoch_utc = 1796000005;
    m2.uptime_sec = 10;
    m2.time_synced = true;
    m2.active_power = 600.0;
    auto rep2 = TelemetryDeliveryCoordinator::processMeasurement(cfg, buf, m2, true, 5, mock_send);
    assert(rep2.outcome == DeliveryOutcome::BufferedAfterDirectFailure);
    assert(rep2.http_code == 500);
    assert(m2.is_buffered == true);
    assert(buf.size() == 1);

    // 3. Офлайн-вимірювання -> додається в буфер із is_buffered == true
    EnergyMeasurement m3{};
    m3.epoch_utc = 1796000010;
    m3.uptime_sec = 15;
    m3.time_synced = true;
    m3.active_power = 700.0;
    auto rep3 = TelemetryDeliveryCoordinator::processMeasurement(cfg, buf, m3, false, 5, mock_send);
    assert(rep3.outcome == DeliveryOutcome::BufferedOffline);
    assert(m3.is_buffered == true);
    assert(buf.size() == 2);

    // 4. Зв'язок відновився, але сервер повернув HTTP 503 -> нове m4 стає в чергу з is_buffered == true,
    //    а попередні записи залишаються в буфері без дублювання (усього 3 записи: m2, m3, m4)
    next_http_code = 503;
    EnergyMeasurement m4{};
    m4.epoch_utc = 1796000015;
    m4.uptime_sec = 20;
    m4.time_synced = true;
    m4.active_power = 800.0;
    auto rep4 = TelemetryDeliveryCoordinator::processMeasurement(cfg, buf, m4, true, 5, mock_send);
    assert(rep4.outcome == DeliveryOutcome::BufferSyncFailed);
    assert(m4.is_buffered == true);
    assert(buf.size() == 3);

    // 5. Сервер повернув HTTP 201 -> m5 стає в чергу з is_buffered == true, усі 4 записи (m2..m5)
    //    доставляються пакетом у FIFO-порядку без втрат та з is_buffered == true
    next_http_code = 201;
    EnergyMeasurement m5{};
    m5.epoch_utc = 1796000020;
    m5.uptime_sec = 25;
    m5.time_synced = true;
    m5.active_power = 900.0;
    auto rep5 = TelemetryDeliveryCoordinator::processMeasurement(cfg, buf, m5, true, 10, mock_send);
    assert(rep5.outcome == DeliveryOutcome::SyncedFromBuffer);
    assert(rep5.delivered_count == 4);
    assert(buf.isEmpty());
    assert(delivered_on_server.size() == 5);
    assert(delivered_on_server[1].epoch_utc == 1796000005 && delivered_on_server[1].is_buffered == true);
    assert(delivered_on_server[2].epoch_utc == 1796000010 && delivered_on_server[2].is_buffered == true);
    assert(delivered_on_server[3].epoch_utc == 1796000015 && delivered_on_server[3].is_buffered == true);
    assert(delivered_on_server[4].epoch_utc == 1796000020 && delivered_on_server[4].is_buffered == true);

    std::cout << "[PASS] testDeliveryErrorsRetryAndBufferedFlag\n";
}

static void testNtpUnsyncedBufferingWifiChangeAndRebootPersistence() {
    DeviceConfig cfg;
    std::map<std::string, std::string> simulated_nvs;
    std::string connected_ssid;
    bool ntp_sync_started = false;

    auto save_cb = [&](const DeviceConfig& c) {
        simulated_nvs = DeviceConfigManager::saveToKeyValueStore(c);
    };
    auto reconnect_cb = [&](const DeviceConfig& c) {
        connected_ssid = c.wifi_ssid;
        ntp_sync_started = true;
    };

    // 1. Зміна мережі та інших налаштувань через CLI -> збереження в NVS -> перепідключення Wi-Fi -> запуск NTP
    auto r_wifi = DeviceConfigManager::executeCommandLifecycle(
        cfg, "set wifi OfficeNet Pass2026", save_cb, reconnect_cb
    );
    assert(r_wifi.ok && r_wifi.config_changed && r_wifi.wifi_changed);
    assert(connected_ssid == "OfficeNet");
    assert(ntp_sync_started == true);

    auto r_int = DeviceConfigManager::executeCommandLifecycle(
        cfg, "set interval 15", save_cb, reconnect_cb
    );
    assert(r_int.ok && !r_int.wifi_changed);
    auto r_cal = DeviceConfigManager::executeCommandLifecycle(
        cfg, "set cal 1.05 0.95", save_cb, reconnect_cb
    );
    assert(r_cal.ok);

    // 2. Перевірка збереження налаштувань після перезапуску пристрою (новий об'єкт DeviceConfig)
    DeviceConfig rebooted_cfg{};
    DeviceConfigManager::loadFromKeyValueStore(rebooted_cfg, simulated_nvs);
    assert(rebooted_cfg.wifi_ssid == "OfficeNet");
    assert(rebooted_cfg.wifi_password == "Pass2026");
    assert(rebooted_cfg.sampling_interval_sec == 15);
    assert(approxEqual(rebooted_cfg.voltage_calibration, 1.05, 0.001));
    assert(approxEqual(rebooted_cfg.current_calibration, 0.95, 0.001));

    // 3. Вимірювання до синхронізації NTP зберігаються з uptime_sec без відправки фейкової дати
    RingBuffer<EnergyMeasurement, 10> buf;
    std::vector<EnergyMeasurement> sent_records;
    auto mock_send = [&](const DeviceConfig&,
                         const std::vector<EnergyMeasurement>& batch,
                         std::string&) -> int {
        for (const auto& item : batch) {
            sent_records.push_back(item);
        }
        return 201;
    };

    EnergyMeasurement pre1{};
    pre1.epoch_utc = 0;
    pre1.uptime_sec = 10;
    pre1.time_synced = false;
    pre1.active_power = 400.0;
    auto rep_pre1 = TelemetryDeliveryCoordinator::processMeasurement(
        rebooted_cfg, buf, pre1, true, 10, mock_send
    );
    assert(rep_pre1.outcome == DeliveryOutcome::BufferedAwaitingNtp);
    assert(sent_records.empty());
    assert(buf.size() == 1);

    EnergyMeasurement pre2{};
    pre2.epoch_utc = 0;
    pre2.uptime_sec = 15;
    pre2.time_synced = false;
    pre2.active_power = 450.0;
    auto rep_pre2 = TelemetryDeliveryCoordinator::processMeasurement(
        rebooted_cfg, buf, pre2, true, 10, mock_send
    );
    assert(rep_pre2.outcome == DeliveryOutcome::BufferedAwaitingNtp);
    assert(sent_records.empty());
    assert(buf.size() == 2);

    // 4. Після синхронізації NTP відносні мітки часу перераховуються у достовірний UTC і доставляються
    EnergyMeasurement synced{};
    synced.epoch_utc = 1796000020;
    synced.uptime_sec = 20;
    synced.time_synced = true;
    synced.active_power = 500.0;
    auto rep_sync = TelemetryDeliveryCoordinator::processMeasurement(
        rebooted_cfg, buf, synced, true, 10, mock_send
    );
    assert(rep_sync.outcome == DeliveryOutcome::SyncedFromBuffer);
    assert(rep_sync.delivered_count == 3);
    assert(buf.isEmpty());
    assert(sent_records.size() == 3);
    assert(sent_records[0].epoch_utc == 1796000010 && sent_records[0].time_synced == true);
    assert(sent_records[1].epoch_utc == 1796000015 && sent_records[1].time_synced == true);
    assert(sent_records[2].epoch_utc == 1796000020 && sent_records[2].time_synced == true);

    std::cout << "[PASS] testNtpUnsyncedBufferingWifiChangeAndRebootPersistence\n";
}

int main() {
    testRmsAndActivePowerMath();
    testRingBufferOfflineStorageAndWrapAround();
    testDeviceConfigCliAndValidation();
    testTlsTransportValidationAndJsonPayload();
    testDeliveryErrorsRetryAndBufferedFlag();
    testNtpUnsyncedBufferingWifiChangeAndRebootPersistence();
    std::cout << "All 6 IoT C++ test suites passed!\n";
    return 0;
}
