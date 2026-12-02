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
        u_wave, i_wave, 1.0, 1.0, 1000.0, 800.0, 25.0, 230.0, 1795996810
    );
    assert(m3.is_overload == true);
    assert(m3.is_voltage_alert == true);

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
    auto r1 = DeviceConfigManager::applyCommand(cfg, "set wifi HomeNet SecretPass");
    assert(r1.ok && r1.config_changed);
    assert(cfg.wifi_ssid == "HomeNet");
    assert(cfg.wifi_password == "SecretPass");

    auto r2 = DeviceConfigManager::applyCommand(
        cfg, "set url https://api.energymon.localhost/api/v1/telemetry/ingest"
    );
    assert(r2.ok && r2.config_changed);

    auto r3 = DeviceConfigManager::applyCommand(cfg, "set interval 10");
    assert(r3.ok && cfg.sampling_interval_sec == 10);

    auto r_bad_interval = DeviceConfigManager::applyCommand(cfg, "set interval 500");
    assert(!r_bad_interval.ok);
    assert(cfg.sampling_interval_sec == 10);

    auto r_cal = DeviceConfigManager::applyCommand(cfg, "set cal 1.02 0.98");
    assert(r_cal.ok && approxEqual(cfg.voltage_calibration, 1.02, 0.001));

    auto r_off = DeviceConfigManager::applyCommand(cfg, "offline on");
    assert(r_off.ok && cfg.simulate_offline == true);

    auto r_reset = DeviceConfigManager::applyCommand(cfg, "reset");
    assert(r_reset.ok && cfg.sampling_interval_sec == 5 && !cfg.simulate_offline);

    std::cout << "[PASS] testDeviceConfigCliAndValidation\n";
}

static void testJsonPayloadCompatibilityWithFastApi() {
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

    std::cout << "[PASS] testJsonPayloadCompatibilityWithFastApi\n";
}

int main() {
    testRmsAndActivePowerMath();
    testRingBufferOfflineStorageAndWrapAround();
    testDeviceConfigCliAndValidation();
    testJsonPayloadCompatibilityWithFastApi();
    std::cout << "All 4 IoT C++ test suites passed!\n";
    return 0;
}
