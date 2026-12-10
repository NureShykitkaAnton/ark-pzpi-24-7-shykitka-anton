/**
 * @file energy_math.h
 * @brief Локальна бізнес-логіка IoT-клієнта EnergyMonitor: цифрова фільтрація,
 *        обчислення RMS напруги й струму, активної потужності P та cos(phi).
 */

#ifndef ENERGY_MONITOR_ENERGY_MATH_H
#define ENERGY_MONITOR_ENERGY_MATH_H

#include <algorithm>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <vector>

namespace energymon {

// Іменовані константи вимірювання та захисту (ДСТУ EN 50160, ESP32 12-біт АЦП)
constexpr double kAdcMaxValue = 4095.0;
constexpr double kAdcVrefVolts = 3.3;
constexpr double kGridFrequencyHz = 50.0;
constexpr std::size_t kAdcSamplesPerWindow = 200;  // 200 пар за 40 мс = 2 повні періоди 50 Гц
constexpr uint32_t kAdcSamplePeriodUs = 200;       // Крок дискретизації 200 мкс (5 кГц)
constexpr double kVoltageToleranceRatio = 0.10;
constexpr double kCurrentNoiseFloorAmps = 0.05;
constexpr double kPi = 3.14159265358979323846;
constexpr int64_t kMinValidEpochUtc = 1700000000;  // Поріг достовірної синхронізації NTP

/**
 * @brief Результат одного циклу обчислень на мікроконтролері ESP32.
 */
struct EnergyMeasurement {
    int64_t epoch_utc = 0;
    uint32_t uptime_sec = 0;   // Час відносно запуску пристрою (до синхронізації NTP)
    bool time_synced = false;  // true лише якщо epoch_utc отримано після NTP
    double voltage_rms = 0.0;
    double current_rms = 0.0;
    double active_power = 0.0;
    double apparent_power = 0.0;
    double power_factor = 1.0;
    bool is_buffered = false;
    bool is_spike = false;
    bool is_overload = false;
    bool is_voltage_alert = false;
};

/**
 * @brief Клас математичної обробки миттєвих відліків напруги та струму.
 */
class EnergyMathProcessor {
public:
    /**
     * @brief Переводить сирий 12-бітний код АЦП ESP32 (0..4095) у напругу (0..3.3 В).
     */
    static double convertAdcCountsToVolts(int raw_adc) {
        const double clamped = std::clamp(static_cast<double>(raw_adc), 0.0, kAdcMaxValue);
        return (clamped / kAdcMaxValue) * kAdcVrefVolts;
    }

    /**
     * @brief Усуває постійну складову (DC-offset 1.65 В) із масиву відліків АЦП.
     */
    static std::vector<double> removeDcOffset(const std::vector<double>& samples) {
        if (samples.empty()) {
            return {};
        }
        double sum = 0.0;
        for (double val : samples) {
            sum += val;
        }
        const double mean = sum / static_cast<double>(samples.size());

        std::vector<double> centered;
        centered.reserve(samples.size());
        for (double val : samples) {
            centered.push_back(val - mean);
        }
        return centered;
    }

    /**
     * @brief Цифровий фільтр ковзного середнього для придушення високочастотних завад АЦП.
     */
    static std::vector<double> applyMovingAverage(
        const std::vector<double>& samples, std::size_t window_size
    ) {
        if (samples.empty() || window_size <= 1) {
            return samples;
        }
        std::vector<double> filtered;
        filtered.reserve(samples.size());
        double running_sum = 0.0;

        for (std::size_t i = 0; i < samples.size(); ++i) {
            running_sum += samples[i];
            if (i >= window_size) {
                running_sum -= samples[i - window_size];
            }
            const std::size_t count = std::min(i + 1, window_size);
            filtered.push_back(running_sum / static_cast<double>(count));
        }
        return filtered;
    }

    /**
     * @brief Генерує дискретизований 50 Гц синусоїдальний сигнал (для симуляції у Wokwi).
     */
    static void synthesizeAcWaveforms(
        double target_voltage_rms,
        double target_current_rms,
        double phase_shift_rad,
        std::size_t sample_count,
        std::vector<double>& voltage_out,
        std::vector<double>& current_out
    ) {
        voltage_out.clear();
        current_out.clear();
        voltage_out.reserve(sample_count);
        current_out.reserve(sample_count);

        const double v_peak = target_voltage_rms * std::sqrt(2.0);
        const double i_peak = target_current_rms * std::sqrt(2.0);
        constexpr double kDcBias = 1.65;  // Типове зміщення середини шкали АЦП ESP32

        for (std::size_t k = 0; k < sample_count; ++k) {
            // Рівно 2 повних періоди 50 Гц (40 мс) для точного інтегрування RMS
            const double angle =
                (4.0 * kPi * static_cast<double>(k)) / static_cast<double>(sample_count);
            voltage_out.push_back(kDcBias + v_peak * std::sin(angle));
            current_out.push_back(kDcBias + i_peak * std::sin(angle - phase_shift_rad));
        }
    }

    /**
     * @brief Обчислює U_rms, I_rms, активну потужність P = (1/N) * sum(u_k * i_k),
     *        повну потужність S, cos(phi) та локальні ознаки аномалій.
     */
    static EnergyMeasurement computeFromWaveforms(
        const std::vector<double>& raw_voltage_samples,
        const std::vector<double>& raw_current_samples,
        double voltage_calibration,
        double current_calibration,
        double previous_active_power,
        double spike_threshold_watts,
        double max_current_limit,
        double nominal_voltage,
        int64_t epoch_utc,
        std::size_t filter_window = 1,
        uint32_t uptime_sec = 0
    ) {
        EnergyMeasurement result{};
        result.epoch_utc = epoch_utc;
        result.uptime_sec = uptime_sec;
        result.time_synced = (epoch_utc >= kMinValidEpochUtc);

        const std::size_t n =
            std::min(raw_voltage_samples.size(), raw_current_samples.size());
        if (n == 0) {
            return result;
        }

        std::vector<double> u_centered = removeDcOffset(raw_voltage_samples);
        std::vector<double> i_centered = removeDcOffset(raw_current_samples);
        if (filter_window > 1) {
            u_centered = applyMovingAverage(u_centered, filter_window);
            i_centered = applyMovingAverage(i_centered, filter_window);
        }

        double sum_u_sq = 0.0;
        double sum_i_sq = 0.0;
        double sum_p = 0.0;

        for (std::size_t k = 0; k < n; ++k) {
            const double u_k = u_centered[k] * voltage_calibration;
            const double i_k = i_centered[k] * current_calibration;
            sum_u_sq += u_k * u_k;
            sum_i_sq += i_k * i_k;
            sum_p += u_k * i_k;
        }

        const double count = static_cast<double>(n);
        result.voltage_rms = std::sqrt(sum_u_sq / count);
        result.current_rms = std::sqrt(sum_i_sq / count);

        if (result.current_rms < kCurrentNoiseFloorAmps) {
            result.current_rms = 0.0;
            result.active_power = 0.0;
            result.apparent_power = 0.0;
            result.power_factor = 1.0;
        } else {
            result.active_power = std::max(0.0, sum_p / count);
            result.apparent_power = result.voltage_rms * result.current_rms;
            if (result.apparent_power > 1e-6) {
                const double pf = result.active_power / result.apparent_power;
                result.power_factor = std::clamp(pf, 0.0, 1.0);
            } else {
                result.power_factor = 1.0;
            }
        }

        // Локальна діагностика аномалій для миттєвої світлодіодної індикації
        const double delta_p = result.active_power - previous_active_power;
        result.is_spike = (delta_p >= spike_threshold_watts);
        result.is_overload = (result.current_rms > max_current_limit);

        const double min_v = nominal_voltage * (1.0 - kVoltageToleranceRatio);
        const double max_v = nominal_voltage * (1.0 + kVoltageToleranceRatio);
        result.is_voltage_alert =
            (result.voltage_rms > 0.0) &&
            (result.voltage_rms < min_v || result.voltage_rms > max_v);

        return result;
    }
};

}  // namespace energymon

#endif  // ENERGY_MONITOR_ENERGY_MATH_H
