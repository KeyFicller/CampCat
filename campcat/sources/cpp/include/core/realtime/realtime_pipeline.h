#pragma once

#include "core/adb_client.h"
#include "core/realtime/adb_dispatcher.h"
#include "core/realtime/frame_queue.h"
#include "core/realtime/llama_cpp_client.h"
#include "core/realtime/perception.h"
#include "core/realtime/screen_capture_source.h"

#include <atomic>
#include <cstdint>
#include <functional>
#include <memory>
#include <mutex>
#include <string>
#include <thread>

namespace campcat::realtime {

struct pipeline_options {
    /// Bounded queue capacity between Stage 1 (capture) and Stage 2 (perception).
    size_t frame_queue_capacity = 4;
    /// Minimum interval between consecutive Stage-3 LLM calls (ms).
    int min_decision_interval_ms = 250;
    /// Maximum wait timeout when polling the frame queue (ms).
    int queue_poll_timeout_ms = 100;
    /// High-level goal passed to the on-device llama.cpp model.
    std::string goal;
    /// ADB dispatcher options.
    adb_dispatcher_options dispatch_opts;
};

struct pipeline_stats {
    uint64_t frames_captured = 0;
    uint64_t frames_dropped = 0;
    uint64_t frames_processed = 0;
    uint64_t frames_skipped_static = 0;
    uint64_t llm_calls = 0;
    uint64_t llm_errors = 0;
    uint64_t actions_dispatched = 0;
    uint64_t actions_failed = 0;
    double last_extract_ms = 0.0;
    double last_llm_ms = 0.0;
};

/**
 * @brief Orchestrates the 4-stage real-time automation path:
 *   1) ScreenCaptureKit -> bounded `frame_queue`
 *   2) OpenCV / YOLO / PyTorch -> structured `scene_state`
 *   3) On-device `llama.cpp` model -> `action_command`
 *   4) Asynchronous `adb_dispatcher` -> `adb_api`
 */
class realtime_pipeline {
public:
    using log_callback = std::function<void(const std::string &)>;

    realtime_pipeline(std::unique_ptr<screen_capture_source> _capture,
                      std::unique_ptr<frame_extractor> _extractor,
                      std::unique_ptr<decision_engine> _decision,
                      adb_api &_adb, pipeline_options _opts = {},
                      log_callback _log_cb = nullptr);

    ~realtime_pipeline();

    realtime_pipeline(const realtime_pipeline &) = delete;
    realtime_pipeline &operator=(const realtime_pipeline &) = delete;

    bool start(std::string *_error_out = nullptr);
    void stop();
    bool is_running() const { return m_running.load(); }

    void set_goal(std::string _goal);
    pipeline_stats stats() const;

    /// Direct access to the underlying frame queue (useful for tests/monitoring).
    frame_queue &queue() { return m_queue; }

private:
    void log_line(const std::string &_msg) const;
    void pipeline_loop();

    std::unique_ptr<screen_capture_source> m_capture;
    std::unique_ptr<frame_extractor> m_extractor;
    std::unique_ptr<decision_engine> m_decision;
    pipeline_options m_opts;
    log_callback m_log_cb;

    frame_queue m_queue;
    adb_dispatcher m_dispatcher;

    mutable std::mutex m_goal_mu;
    std::string m_goal;

    std::atomic<bool> m_running{false};
    std::atomic<bool> m_stop_requested{false};
    std::thread m_worker;

    mutable std::mutex m_stats_mu;
    pipeline_stats m_stats;
};

} // namespace campcat::realtime
