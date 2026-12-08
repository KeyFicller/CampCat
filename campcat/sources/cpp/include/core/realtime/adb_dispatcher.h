#pragma once

#include "core/adb_client.h"
#include "core/realtime/llama_cpp_client.h"

#include <atomic>
#include <condition_variable>
#include <cstdint>
#include <deque>
#include <mutex>
#include <string>
#include <thread>
#include <utility>

namespace campcat::realtime {

struct adb_dispatcher_options {
    /// Physical device width/height; if 0, queried once via `adb shell wm size`.
    int device_width = 0;
    int device_height = 0;
    /// Maximum pending actions buffered before dropping oldest.
    size_t max_queue_size = 8;
    /// Minimum cooldown between consecutive ADB input actions.
    int min_action_gap_ms = 120;
};

/**
 * @brief Stage-4 asynchronous ADB command dispatcher.
 *
 * Maps normalized coordinates from the perception/LLM stage onto the Android
 * display resolution (automatically reconciling portrait vs. landscape) and
 * dispatches tap/swipe/keyevent commands through `adb_api` on a worker thread.
 */
class adb_dispatcher {
public:
    explicit adb_dispatcher(adb_api &_adb, adb_dispatcher_options _opts = {});
    ~adb_dispatcher();

    adb_dispatcher(const adb_dispatcher &) = delete;
    adb_dispatcher &operator=(const adb_dispatcher &) = delete;

    void start();
    void stop();

    /// Enqueue a command for asynchronous execution; `noop` commands are ignored.
    bool enqueue(action_command _cmd);

    /// Execute one command synchronously (also used by the worker thread and tests).
    bool execute_now(const action_command &_cmd);

    /// Convert normalized (0..1) coordinates to Android pixel coordinates.
    std::pair<int, int> map_point(double _norm_x, double _norm_y,
                                  int _scene_width, int _scene_height);

    /// Parse `Physical size: WxH` (or `Override size: WxH`) from `wm size` output.
    static bool parse_wm_size(const std::string &_wm_output, int *_w_out,
                              int *_h_out);

    uint64_t dispatched_count() const { return m_dispatched.load(); }
    uint64_t failed_count() const { return m_failed.load(); }

private:
    void ensure_device_size();
    void worker_loop();

    adb_api &m_adb;
    adb_dispatcher_options m_opts;

    std::mutex m_size_mu;
    int m_dev_w = 0;
    int m_dev_h = 0;

    std::mutex m_mu;
    std::condition_variable m_cv;
    std::deque<action_command> m_queue;
    bool m_stop = false;
    bool m_running = false;
    std::thread m_worker;

    std::atomic<uint64_t> m_dispatched{0};
    std::atomic<uint64_t> m_failed{0};
};

} // namespace campcat::realtime
