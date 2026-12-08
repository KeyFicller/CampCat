#include "core/realtime/adb_dispatcher.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <regex>

namespace campcat::realtime {

adb_dispatcher::adb_dispatcher(adb_api &_adb, adb_dispatcher_options _opts)
    : m_adb(_adb), m_opts(std::move(_opts)), m_dev_w(m_opts.device_width),
      m_dev_h(m_opts.device_height) {}

adb_dispatcher::~adb_dispatcher() { stop(); }

bool adb_dispatcher::parse_wm_size(const std::string &_wm_output, int *_w_out,
                                   int *_h_out) {
    // Prefer Override size if present; otherwise Physical size.
    static const std::regex k_override(R"(Override size:\s*(\d+)x(\d+))");
    static const std::regex k_physical(R"(Physical size:\s*(\d+)x(\d+))");
    std::smatch m;
    if (std::regex_search(_wm_output, m, k_override) ||
        std::regex_search(_wm_output, m, k_physical)) {
        const int w = std::stoi(m[1].str());
        const int h = std::stoi(m[2].str());
        if (w > 0 && h > 0) {
            if (_w_out != nullptr) {
                *_w_out = w;
            }
            if (_h_out != nullptr) {
                *_h_out = h;
            }
            return true;
        }
    }
    return false;
}

void adb_dispatcher::ensure_device_size() {
    std::lock_guard<std::mutex> lk(m_size_mu);
    if (m_dev_w > 0 && m_dev_h > 0) {
        return;
    }
    std::string out;
    if (m_adb.run({"shell", "wm", "size"}, &out, nullptr, 3000)) {
        parse_wm_size(out, &m_dev_w, &m_dev_h);
    }
}

std::pair<int, int> adb_dispatcher::map_point(double _norm_x, double _norm_y,
                                              int _scene_width,
                                              int _scene_height) {
    ensure_device_size();
    int w = 0;
    int h = 0;
    {
        std::lock_guard<std::mutex> lk(m_size_mu);
        w = m_dev_w;
        h = m_dev_h;
    }
    if (w <= 0 || h <= 0) {
        w = _scene_width > 0 ? _scene_width : 1280;
        h = _scene_height > 0 ? _scene_height : 720;
    } else if (_scene_width > 0 && _scene_height > 0) {
        // `wm size` reports portrait (e.g. 1440x2560) even when the emulator
        // is in landscape. Swap axes when scene orientation differs.
        const bool scene_landscape = _scene_width > _scene_height;
        const bool dev_landscape = w > h;
        if (scene_landscape != dev_landscape) {
            std::swap(w, h);
        }
    }
    const int px = static_cast<int>(
        std::lround(std::clamp(_norm_x, 0.0, 1.0) * static_cast<double>(w - 1)));
    const int py = static_cast<int>(
        std::lround(std::clamp(_norm_y, 0.0, 1.0) * static_cast<double>(h - 1)));
    return {px, py};
}

void adb_dispatcher::start() {
    std::lock_guard<std::mutex> lk(m_mu);
    if (m_running) {
        return;
    }
    m_stop = false;
    m_running = true;
    m_worker = std::thread(&adb_dispatcher::worker_loop, this);
}

void adb_dispatcher::stop() {
    {
        std::lock_guard<std::mutex> lk(m_mu);
        if (!m_running) {
            return;
        }
        m_stop = true;
    }
    m_cv.notify_all();
    if (m_worker.joinable()) {
        m_worker.join();
    }
    std::lock_guard<std::mutex> lk(m_mu);
    m_running = false;
    m_queue.clear();
}

bool adb_dispatcher::enqueue(action_command _cmd) {
    if (_cmd.type == action_type::noop) {
        return true;
    }
    std::lock_guard<std::mutex> lk(m_mu);
    if (m_stop) {
        return false;
    }
    if (m_opts.max_queue_size > 0 && m_queue.size() >= m_opts.max_queue_size) {
        m_queue.pop_front();
    }
    m_queue.push_back(std::move(_cmd));
    m_cv.notify_one();
    return true;
}

bool adb_dispatcher::execute_now(const action_command &_cmd) {
    bool ok = true;
    switch (_cmd.type) {
    case action_type::noop:
        return true;
    case action_type::tap: {
        const auto [x, y] =
            map_point(_cmd.x1, _cmd.y1, _cmd.scene_width, _cmd.scene_height);
        ok = m_adb.tap(x, y);
        break;
    }
    case action_type::swipe: {
        const auto [x1, y1] =
            map_point(_cmd.x1, _cmd.y1, _cmd.scene_width, _cmd.scene_height);
        const auto [x2, y2] =
            map_point(_cmd.x2, _cmd.y2, _cmd.scene_width, _cmd.scene_height);
        ok = m_adb.swipe(x1, y1, x2, y2, _cmd.duration_ms);
        break;
    }
    case action_type::keyevent:
        ok = m_adb.keyevent(_cmd.keycode);
        break;
    case action_type::wait:
        if (_cmd.wait_ms > 0) {
            std::this_thread::sleep_for(std::chrono::milliseconds(_cmd.wait_ms));
        }
        return true;
    }
    if (ok) {
        ++m_dispatched;
    } else {
        ++m_failed;
    }
    return ok;
}

void adb_dispatcher::worker_loop() {
    for (;;) {
        action_command cmd;
        {
            std::unique_lock<std::mutex> lk(m_mu);
            m_cv.wait(lk, [&] { return m_stop || !m_queue.empty(); });
            if (m_stop && m_queue.empty()) {
                return;
            }
            cmd = std::move(m_queue.front());
            m_queue.pop_front();
        }
        execute_now(cmd);
        if (m_opts.min_action_gap_ms > 0 && cmd.type != action_type::wait) {
            std::this_thread::sleep_for(
                std::chrono::milliseconds(m_opts.min_action_gap_ms));
        }
    }
}

} // namespace campcat::realtime
