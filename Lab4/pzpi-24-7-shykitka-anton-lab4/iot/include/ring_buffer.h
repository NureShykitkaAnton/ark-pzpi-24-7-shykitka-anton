/**
 * @file ring_buffer.h
 * @brief Кільцевий буфер фіксованої ємності в оперативній пам'яті (RAM) ESP32
 *        для компенсації тимчасових обривів Wi-Fi з'єднання (вимоги MF-3, BR-3, LE-3).
 */

#ifndef ENERGY_MONITOR_RING_BUFFER_H
#define ENERGY_MONITOR_RING_BUFFER_H

#include <array>
#include <cstddef>
#include <vector>

namespace energymon {

// 180 записів * 5 секунд = 15 хвилин автономної буферизації в RAM (вимога LE-3)
constexpr std::size_t kDefaultRingBufferCapacity = 180;

/**
 * @brief Шаблонний кільцевий буфер із O(1) додаванням і вилученням без динамічних алокацій.
 * @tparam T Тип збереженого елемента (наприклад, EnergyMeasurement).
 * @tparam Capacity Максимальна кількість елементів у буфері.
 */
template <typename T, std::size_t Capacity = kDefaultRingBufferCapacity>
class RingBuffer {
public:
    RingBuffer() = default;

    /**
     * @brief Додає елемент у кінець буфера. При переповненні перезаписує найстаріший запис.
     * @return true, якщо відбулося перезаписування найстарішого елемента (overflow).
     */
    bool push(const T& item) {
        bool overwritten = false;
        if (count_ == Capacity) {
            head_ = (head_ + 1) % Capacity;
            --count_;
            ++overflow_count_;
            overwritten = true;
        }
        storage_[tail_] = item;
        tail_ = (tail_ + 1) % Capacity;
        ++count_;
        return overwritten;
    }

    /**
     * @brief Вилучає найстаріший елемент із початку черги (FIFO).
     */
    bool pop(T& out_item) {
        if (count_ == 0) {
            return false;
        }
        out_item = storage_[head_];
        head_ = (head_ + 1) % Capacity;
        --count_;
        return true;
    }

    /**
     * @brief Повертає до max_count найстаріших елементів без їх видалення (для пакетної відправки).
     */
    std::vector<T> peekBatch(std::size_t max_count) const {
        const std::size_t take = (max_count < count_) ? max_count : count_;
        std::vector<T> batch;
        batch.reserve(take);
        for (std::size_t i = 0; i < take; ++i) {
            batch.push_back(storage_[(head_ + i) % Capacity]);
        }
        return batch;
    }

    /**
     * @brief Видаляє count найстаріших елементів після підтвердженої доставки (HTTP 201).
     */
    std::size_t discardFront(std::size_t count) {
        const std::size_t removed = (count < count_) ? count : count_;
        head_ = (head_ + removed) % Capacity;
        count_ -= removed;
        return removed;
    }

    /**
     * @brief Оновлює часові мітки буферизованих записів, знятих до синхронізації NTP,
     *        на основі їх відносного часу uptime_sec та поточного достовірного UTC.
     */
    template <typename U = T>
    std::size_t resolveUnsyncedTimestamps(int64_t current_epoch_utc, uint32_t current_uptime_sec) {
        std::size_t updated = 0;
        for (std::size_t i = 0; i < count_; ++i) {
            auto& item = storage_[(head_ + i) % Capacity];
            if (!item.time_synced) {
                const int64_t delta_sec =
                    (current_uptime_sec >= item.uptime_sec)
                        ? static_cast<int64_t>(current_uptime_sec - item.uptime_sec)
                        : 0;
                item.epoch_utc = current_epoch_utc - delta_sec;
                item.time_synced = true;
                ++updated;
            }
        }
        return updated;
    }

    void clear() {
        head_ = 0;
        tail_ = 0;
        count_ = 0;
    }

    std::size_t size() const { return count_; }
    constexpr std::size_t capacity() const { return Capacity; }
    bool isEmpty() const { return count_ == 0; }
    bool isFull() const { return count_ == Capacity; }
    std::size_t overflowCount() const { return overflow_count_; }

private:
    std::array<T, Capacity> storage_{};
    std::size_t head_ = 0;
    std::size_t tail_ = 0;
    std::size_t count_ = 0;
    std::size_t overflow_count_ = 0;
};

}  // namespace energymon

#endif  // ENERGY_MONITOR_RING_BUFFER_H
