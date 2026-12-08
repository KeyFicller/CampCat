#pragma once

#include "core/realtime/frame_queue.h"

#include <memory>
#include <string>

namespace campcat::realtime {

/**
 * @brief Configuration for window-level ScreenCaptureKit capture.
 */
struct screen_capture_options {
    /// Substring matched against the target window title (e.g. "我的安卓").
    std::string window_title_substring = "我的安卓";
    /// Substring matched against the owning application name (e.g. "MuMu").
    std::string app_name_substring = "MuMu";
    /// Maximum frame rate requested from SCStream.
    int target_fps = 30;
    /// Top pixels cropped off the captured window (MuMu title bar at 2x is ~76px).
    int titlebar_crop_px = 76;
    /// Pixel scale multiplier applied to logical window bounds (2.0 on Retina).
    double scale_factor = 2.0;
};

/**
 * @brief Producer interface that pushes captured frames into a `frame_queue`.
 */
class screen_capture_source {
public:
    virtual ~screen_capture_source() = default;

    /**
     * @brief Start asynchronous frame capture into `_queue`.
     * @param[in,out] _queue Destination frame queue; must outlive the active capture.
     * @param[out] _error_out Optional error description on failure.
     * @return true if capture started successfully.
     */
    virtual bool start(frame_queue &_queue,
                       std::string *_error_out = nullptr) = 0;

    /// Stop capture and wait for callbacks to drain.
    virtual void stop() = 0;

    /// Whether capture is currently active.
    virtual bool is_running() const = 0;
};

/**
 * @brief Create a macOS ScreenCaptureKit window capture source.
 *
 * On non-Apple platforms this returns a stub whose `start()` returns false.
 */
std::unique_ptr<screen_capture_source>
make_sck_capture_source(screen_capture_options _opts = {});

} // namespace campcat::realtime
