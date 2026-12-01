#pragma once

#include <string>

#include <opencv2/core.hpp>

namespace campcat {

class adb_api;

/**
 * @brief High-level semantic classification of the visual difference between
 * two frames.
 */
enum class frame_change_kind {
    /// No meaningful structural or luminance change across the screen.
    unchanged,
    /// A bounded region changed (e.g., button state greyed out, badge updated,
    /// small toast or popup appeared) while the rest of the screen stayed fixed.
    localized_change,
    /// Large-scale page navigation, full-screen modal, or camera pan.
    scene_transition,
};

/**
 * @brief Tunable thresholds for dual-channel (Sobel gradient + luminance)
 * grid-block frame comparison.
 */
struct frame_diff_options {
    /// Grid resolution along each axis for spatial block statistics.
    int grid_rows = 8;
    int grid_cols = 8;
    /// Per-pixel fused (0.5 * luma_diff + 0.5 * grad_diff) cutoff on [0..255]
    /// above which a pixel counts as visually changed.
    double pixel_delta_threshold = 18.0;
    /// Minimum p90 block motion score on [0..1] or changed area fraction
    /// required to declare that the screen changed at all.
    double min_motion_score = 0.025;
    double min_changed_ratio = 0.002;
    /// Changed area fraction at or above which a change is classified as a
    /// full `scene_transition` rather than a `localized_change`.
    double transition_ratio_threshold = 0.35;
};

/**
 * @brief Quantitative and spatial summary of the visual difference between two
 * frames.
 */
struct frame_diff_summary {
    frame_change_kind kind = frame_change_kind::unchanged;
    /// Fraction of screen pixels whose fused luminance + gradient delta
    /// exceeded `pixel_delta_threshold`, in [0..1].
    double changed_ratio = 0.0;
    /// 90th-percentile block mean normalized delta in [0..1]; sensitive to
    /// localized UI animations while ignoring isolated single-pixel noise.
    double motion_score = 0.0;
    /// Peak block mean normalized delta in [0..1].
    double peak_block_score = 0.0;
    /// Bounding box of the active change in the *after* frame's pixel
    /// coordinates. Empty when `kind == frame_change_kind::unchanged`.
    cv::Rect changed_bbox{};
};

/**
 * @brief Compare `_before_bgr` and `_after_bgr` using fused Gaussian luminance
 * and Sobel edge-gradient magnitude fields.
 *
 * When the two frames have different dimensions (e.g. orientation flip),
 * `_before_bgr` is resized to `_after_bgr.size()` before comparison. If either
 * frame is empty, returns an `unchanged` summary.
 */
frame_diff_summary compare_frames(const cv::Mat &_before_bgr,
                                  const cv::Mat &_after_bgr,
                                  const frame_diff_options &_opts = {});

/**
 * @brief Format a concise, model-readable telemetry clause describing a frame
 * diff (e.g. `" [visual: localized_change at box 100,200 80x40, changed=3.2%]"`).
 */
std::string visual_diff_note(const frame_diff_summary &_diff);

/**
 * @brief Parameters controlling post-action visual settle polling.
 */
struct visual_settle_options {
    /// Initial pause before taking the first post-action frame, allowing the
    /// UI thread to start its transition animation.
    int initial_delay_ms = 120;
    /// Interval between consecutive stability probe frames.
    int poll_interval_ms = 150;
    /// Hard ceiling on total waiting time.
    int max_wait_ms = 2000;
    /// Frame-to-frame `motion_score` below which two consecutive frames are
    /// considered visually settled (animation finished).
    double stable_motion_threshold = 0.020;
    /// Comparison options used both for frame-to-frame motion and for the
    /// overall pre-vs-post summary.
    frame_diff_options diff{};
};

/**
 * @brief Outcome of waiting for the device screen to visually settle after an
 * input action.
 */
struct visual_settle_result {
    /// True when consecutive frames converged below `stable_motion_threshold`
    /// within `max_wait_ms`.
    bool settled = false;
    /// Total elapsed wall time in milliseconds spent waiting/sampling.
    int elapsed_ms = 0;
    /// Elapsed time when the screen first visibly diverged from
    /// `_pre_action_bgr` (0 if no change was ever observed).
    int onset_ms = 0;
    /// Number of screencaps taken during the settle loop.
    int frames_sampled = 0;
    /// The latest captured BGR frame (empty if screencap failed).
    cv::Mat final_frame{};
    /// Overall visual difference between `_pre_action_bgr` and `final_frame`.
    frame_diff_summary net_diff{};
};

/**
 * @brief Poll `_adb.screencap_bgr` until frame-to-frame motion converges to a
 * steady state or `_opts.max_wait_ms` expires.
 *
 * If `_pre_action_bgr` is provided, `net_diff` and `onset_ms` measure how and
 * when the screen responded relative to the pre-action baseline.
 */
visual_settle_result
wait_for_visual_settle(adb_api &_adb, const cv::Mat &_pre_action_bgr,
                       const visual_settle_options &_opts = {});

/**
 * @brief Format a concise telemetry suffix for an action tool result.
 */
std::string visual_settle_note(const visual_settle_result &_res);

} // namespace campcat
