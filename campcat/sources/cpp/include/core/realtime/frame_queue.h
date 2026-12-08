#pragma once

#include <opencv2/core.hpp>

#include <chrono>
#include <condition_variable>
#include <cstddef>
#include <cstdint>
#include <deque>
#include <mutex>

namespace campcat::realtime {

/**
 * @brief One captured screen frame flowing through the real-time pipeline.
 */
struct captured_frame {
    uint64_t seq = 0;
    std::chrono::steady_clock::time_point captured_at{};
    cv::Mat bgr;
    int source_width = 0;
    int source_height = 0;
};

/**
 * @brief Thread-safe bounded drop-oldest queue for real-time frames.
 *
 * Producers push captured frames without ever blocking on slow consumers. When
 * the queue is full, the oldest buffered frame is evicted so downstream stages
 * always operate on fresh frames rather than accumulating latency.
 */
class frame_queue {
public:
    explicit frame_queue(size_t _capacity = 4)
        : m_capacity(_capacity > 0 ? _capacity : 1) {}

    /**
     * @brief Enqueue a frame; drops the oldest frame if at capacity.
     * @return false if the queue has been closed.
     */
    bool push(captured_frame _frame) {
        std::lock_guard<std::mutex> lk(m_mu);
        if (m_closed) {
            return false;
        }
        if (m_buf.size() >= m_capacity) {
            m_buf.pop_front();
            ++m_dropped;
        }
        if (_frame.seq == 0) {
            _frame.seq = m_total_pushed + 1;
        }
        if (_frame.captured_at == std::chrono::steady_clock::time_point{}) {
            _frame.captured_at = std::chrono::steady_clock::now();
        }
        m_buf.push_back(std::move(_frame));
        ++m_total_pushed;
        m_cv.notify_one();
        return true;
    }

    /**
     * @brief Pop the oldest queued frame, waiting up to `_timeout`.
     */
    bool wait_pop(captured_frame *_out, std::chrono::milliseconds _timeout) {
        std::unique_lock<std::mutex> lk(m_mu);
        if (!m_cv.wait_for(lk, _timeout,
                           [&] { return m_closed || !m_buf.empty(); })) {
            return false;
        }
        if (m_buf.empty()) {
            return false;
        }
        if (_out != nullptr) {
            *_out = std::move(m_buf.front());
        }
        m_buf.pop_front();
        return true;
    }

    /**
     * @brief Wait for a frame and drain directly to the newest buffered frame.
     *
     * Any intermediate frames skipped are counted in `dropped_count()`.
     */
    bool pop_latest(captured_frame *_out, std::chrono::milliseconds _timeout) {
        std::unique_lock<std::mutex> lk(m_mu);
        if (!m_cv.wait_for(lk, _timeout,
                           [&] { return m_closed || !m_buf.empty(); })) {
            return false;
        }
        if (m_buf.empty()) {
            return false;
        }
        if (m_buf.size() > 1) {
            m_dropped += m_buf.size() - 1;
        }
        if (_out != nullptr) {
            *_out = std::move(m_buf.back());
        }
        m_buf.clear();
        return true;
    }

    /// Non-blocking pop of the oldest buffered frame.
    bool try_pop(captured_frame *_out) {
        std::lock_guard<std::mutex> lk(m_mu);
        if (m_buf.empty()) {
            return false;
        }
        if (_out != nullptr) {
            *_out = std::move(m_buf.front());
        }
        m_buf.pop_front();
        return true;
    }

    /// Close the queue and wake all waiting consumers.
    void close() {
        {
            std::lock_guard<std::mutex> lk(m_mu);
            m_closed = true;
        }
        m_cv.notify_all();
    }

    /// Reopen and clear the queue for a fresh run.
    void reset() {
        std::lock_guard<std::mutex> lk(m_mu);
        m_buf.clear();
        m_closed = false;
        m_dropped = 0;
        m_total_pushed = 0;
    }

    size_t capacity() const { return m_capacity; }

    size_t size() const {
        std::lock_guard<std::mutex> lk(m_mu);
        return m_buf.size();
    }

    uint64_t dropped_count() const {
        std::lock_guard<std::mutex> lk(m_mu);
        return m_dropped;
    }

    uint64_t total_pushed() const {
        std::lock_guard<std::mutex> lk(m_mu);
        return m_total_pushed;
    }

    bool is_closed() const {
        std::lock_guard<std::mutex> lk(m_mu);
        return m_closed;
    }

private:
    size_t m_capacity = 4;
    mutable std::mutex m_mu;
    std::condition_variable m_cv;
    std::deque<captured_frame> m_buf;
    bool m_closed = false;
    uint64_t m_dropped = 0;
    uint64_t m_total_pushed = 0;
};

} // namespace campcat::realtime
