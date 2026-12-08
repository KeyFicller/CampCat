#include "core/realtime/realtime_pipeline.h"

#include <chrono>
#include <utility>

namespace campcat::realtime {

realtime_pipeline::realtime_pipeline(
    std::unique_ptr<screen_capture_source> _capture,
    std::unique_ptr<frame_extractor> _extractor,
    std::unique_ptr<decision_engine> _decision, adb_api &_adb,
    pipeline_options _opts, log_callback _log_cb)
    : m_capture(std::move(_capture)), m_extractor(std::move(_extractor)),
      m_decision(std::move(_decision)), m_opts(std::move(_opts)),
      m_log_cb(std::move(_log_cb)), m_queue(m_opts.frame_queue_capacity),
      m_dispatcher(_adb, m_opts.dispatch_opts), m_goal(m_opts.goal) {}

realtime_pipeline::~realtime_pipeline() { stop(); }

void realtime_pipeline::log_line(const std::string &_msg) const {
    if (m_log_cb) {
        m_log_cb(_msg);
    }
}

void realtime_pipeline::set_goal(std::string _goal) {
    std::lock_guard<std::mutex> lk(m_goal_mu);
    m_goal = std::move(_goal);
}

bool realtime_pipeline::start(std::string *_error_out) {
    if (m_running.load()) {
        return true;
    }
    if (!m_capture || !m_extractor || !m_decision) {
        if (_error_out != nullptr) {
            *_error_out = "realtime_pipeline: capture/extractor/decision must be non-null";
        }
        return false;
    }

    m_queue.reset();
    {
        std::lock_guard<std::mutex> lk(m_stats_mu);
        m_stats = pipeline_stats{};
    }
    m_stop_requested.store(false);

    if (!m_capture->start(m_queue, _error_out)) {
        return false;
    }

    m_dispatcher.start();
    m_running.store(true);
    m_worker = std::thread(&realtime_pipeline::pipeline_loop, this);
    log_line("realtime_pipeline: started");
    return true;
}

void realtime_pipeline::stop() {
    if (!m_running.exchange(false)) {
        return;
    }
    m_stop_requested.store(true);
    if (m_capture) {
        m_capture->stop();
    }
    m_queue.close();
    if (m_worker.joinable()) {
        m_worker.join();
    }
    m_dispatcher.stop();
    log_line("realtime_pipeline: stopped");
}

pipeline_stats realtime_pipeline::stats() const {
    pipeline_stats s;
    {
        std::lock_guard<std::mutex> lk(m_stats_mu);
        s = m_stats;
    }
    s.frames_captured = m_queue.total_pushed();
    s.frames_dropped = m_queue.dropped_count();
    s.actions_dispatched = m_dispatcher.dispatched_count();
    s.actions_failed = m_dispatcher.failed_count();
    return s;
}

void realtime_pipeline::pipeline_loop() {
    using clock = std::chrono::steady_clock;
    auto last_llm_at = clock::time_point{};

    while (!m_stop_requested.load()) {
        captured_frame frame;
        if (!m_queue.pop_latest(
                &frame,
                std::chrono::milliseconds(m_opts.queue_poll_timeout_ms))) {
            continue;
        }

        // Stage 2: Perception (OpenCV / YOLO / PyTorch -> structured scene_state).
        const auto t_ext_start = clock::now();
        scene_state scene;
        std::string err;
        const bool ext_ok = m_extractor->extract(frame, &scene, &err);
        const double ext_ms =
            std::chrono::duration<double, std::milli>(clock::now() - t_ext_start)
                .count();

        {
            std::lock_guard<std::mutex> lk(m_stats_mu);
            ++m_stats.frames_processed;
            m_stats.last_extract_ms = ext_ms;
            if (ext_ok && scene.skipped_static) {
                ++m_stats.frames_skipped_static;
            }
        }

        if (!ext_ok) {
            log_line("realtime_pipeline: extract failed: " + err);
            continue;
        }
        if (scene.skipped_static) {
            continue;
        }

        // Respect minimum decision interval so we don't flood llama.cpp.
        const auto now = clock::now();
        if (m_opts.min_decision_interval_ms > 0 &&
            last_llm_at != clock::time_point{}) {
            const auto elapsed_ms =
                std::chrono::duration_cast<std::chrono::milliseconds>(
                    now - last_llm_at)
                    .count();
            if (elapsed_ms < m_opts.min_decision_interval_ms) {
                continue;
            }
        }

        std::string goal;
        {
            std::lock_guard<std::mutex> lk(m_goal_mu);
            goal = m_goal;
        }

        // Stage 3: On-device llama.cpp decision.
        const auto t_llm_start = clock::now();
        action_command cmd;
        err.clear();
        const bool dec_ok = m_decision->decide(scene, goal, &cmd, &err);
        const double llm_ms =
            std::chrono::duration<double, std::milli>(clock::now() - t_llm_start)
                .count();
        last_llm_at = clock::now();

        {
            std::lock_guard<std::mutex> lk(m_stats_mu);
            ++m_stats.llm_calls;
            m_stats.last_llm_ms = llm_ms;
            if (!dec_ok) {
                ++m_stats.llm_errors;
            }
        }

        if (!dec_ok) {
            log_line("realtime_pipeline: llama.cpp decide failed: " + err);
            continue;
        }

        // Stage 4: Asynchronous ADB dispatch.
        if (cmd.type != action_type::noop) {
            m_dispatcher.enqueue(std::move(cmd));
        }
    }
}

} // namespace campcat::realtime
