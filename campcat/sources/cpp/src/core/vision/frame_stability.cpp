#include "core/frame_stability.h"

#include "core/adb_client.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <vector>

#include <opencv2/imgproc.hpp>

namespace campcat {

namespace {

/// Downsample long frames so each comparison takes ~1 ms regardless of whether
/// the emulator runs at 720p, 1080p, or 2K.
constexpr int k_work_max_side = 360;

/// Compute the working resolution that preserves aspect ratio and fits inside
/// `k_work_max_side`.
cv::Size work_size_for(const cv::Size &_orig) {
    const int long_side = std::max(_orig.width, _orig.height);
    if (long_side <= k_work_max_side || long_side <= 0) {
        return _orig;
    }
    const double scale =
        static_cast<double>(k_work_max_side) / static_cast<double>(long_side);
    return cv::Size(
        std::max(8, static_cast<int>(std::lround(_orig.width * scale))),
        std::max(8, static_cast<int>(std::lround(_orig.height * scale))));
}

/// Prepare smoothed 8-bit luminance and Sobel gradient magnitude maps at `_sz`.
void extract_luma_and_grad(const cv::Mat &_bgr, const cv::Size &_sz,
                           cv::Mat *_luma_out, cv::Mat *_grad_out) {
    cv::Mat resized;
    if (_bgr.size() == _sz) {
        resized = _bgr;
    } else {
        cv::resize(_bgr, resized, _sz, 0.0, 0.0, cv::INTER_AREA);
    }

    cv::Mat gray;
    if (resized.channels() == 3) {
        cv::cvtColor(resized, gray, cv::COLOR_BGR2GRAY);
    } else if (resized.channels() == 4) {
        cv::cvtColor(resized, gray, cv::COLOR_BGRA2GRAY);
    } else {
        gray = resized;
    }

    cv::GaussianBlur(gray, *_luma_out, cv::Size(3, 3), 0.0);

    cv::Mat gx;
    cv::Mat gy;
    cv::Sobel(*_luma_out, gx, CV_16S, 1, 0, 3);
    cv::Sobel(*_luma_out, gy, CV_16S, 0, 1, 3);

    cv::Mat abs_gx;
    cv::Mat abs_gy;
    cv::convertScaleAbs(gx, abs_gx);
    cv::convertScaleAbs(gy, abs_gy);
    cv::addWeighted(abs_gx, 0.5, abs_gy, 0.5, 0.0, *_grad_out);
}

/// Axis-aligned bounding box of all non-zero pixels in an 8-bit single-channel
/// mask. Implemented directly on the raster rows rather than `cv::boundingRect`
/// because OpenCV 5 split 2D contour/shape analysis out of `opencv2/imgproc.hpp`.
cv::Rect nonzero_bounding_box(const cv::Mat &_mask) {
    if (_mask.empty() || _mask.type() != CV_8UC1) {
        return {};
    }
    int min_x = _mask.cols;
    int min_y = _mask.rows;
    int max_x = -1;
    int max_y = -1;
    for (int y = 0; y < _mask.rows; ++y) {
        const auto *row = _mask.ptr<std::uint8_t>(y);
        for (int x = 0; x < _mask.cols; ++x) {
            if (row[x] != 0) {
                min_x = std::min(min_x, x);
                min_y = std::min(min_y, y);
                max_x = std::max(max_x, x);
                max_y = std::max(max_y, y);
            }
        }
    }
    if (max_x < min_x || max_y < min_y) {
        return {};
    }
    return cv::Rect(min_x, min_y, max_x - min_x + 1, max_y - min_y + 1);
}

const char *kind_name(frame_change_kind _kind) {
    switch (_kind) {
    case frame_change_kind::unchanged:
        return "unchanged";
    case frame_change_kind::localized_change:
        return "localized_change";
    case frame_change_kind::scene_transition:
        return "scene_transition";
    }
    return "unchanged";
}

} // namespace

frame_diff_summary compare_frames(const cv::Mat &_before_bgr,
                                  const cv::Mat &_after_bgr,
                                  const frame_diff_options &_opts) {
    frame_diff_summary out;
    if (_before_bgr.empty() || _after_bgr.empty() || _after_bgr.cols <= 0 ||
        _after_bgr.rows <= 0) {
        return out;
    }

    const cv::Size orig_sz = _after_bgr.size();
    const cv::Size work_sz = work_size_for(orig_sz);

    cv::Mat luma_a;
    cv::Mat grad_a;
    cv::Mat luma_b;
    cv::Mat grad_b;
    extract_luma_and_grad(_before_bgr, work_sz, &luma_a, &grad_a);
    extract_luma_and_grad(_after_bgr, work_sz, &luma_b, &grad_b);

    cv::Mat dluma;
    cv::Mat dgrad;
    cv::absdiff(luma_a, luma_b, dluma);
    cv::absdiff(grad_a, grad_b, dgrad);

    // Fuse luminance delta and structural edge delta so both flat-colour state
    // flips (e.g. button dimming) and high-frequency icon changes register.
    cv::Mat fused;
    cv::addWeighted(dluma, 0.55, dgrad, 0.45, 0.0, fused);

    // 1. Spatial grid-block motion analysis.
    const int rows = std::max(1, std::min(_opts.grid_rows, work_sz.height));
    const int cols = std::max(1, std::min(_opts.grid_cols, work_sz.width));
    std::vector<double> block_scores;
    block_scores.reserve(static_cast<std::size_t>(rows * cols));

    for (int r = 0; r < rows; ++r) {
        const int y0 = (r * work_sz.height) / rows;
        const int y1 = ((r + 1) * work_sz.height) / rows;
        for (int c = 0; c < cols; ++c) {
            const int x0 = (c * work_sz.width) / cols;
            const int x1 = ((c + 1) * work_sz.width) / cols;
            if (x1 <= x0 || y1 <= y0) {
                continue;
            }
            const cv::Mat cell = fused(cv::Rect(x0, y0, x1 - x0, y1 - y0));
            const double mean_delta = cv::mean(cell)[0] / 255.0;
            block_scores.push_back(mean_delta);
        }
    }

    if (!block_scores.empty()) {
        std::sort(block_scores.begin(), block_scores.end());
        out.peak_block_score = block_scores.back();
        const std::size_t p90_idx = std::min(
            block_scores.size() - 1,
            static_cast<std::size_t>(std::floor(block_scores.size() * 0.90)));
        out.motion_score = block_scores[p90_idx];
    }

    // 2. Thresholded active pixel mask and morphological bounding box.
    cv::Mat active_mask;
    cv::threshold(fused, active_mask, _opts.pixel_delta_threshold, 255.0,
                  cv::THRESH_BINARY);

    const int active_px = cv::countNonZero(active_mask);
    const int total_px = std::max(1, work_sz.width * work_sz.height);
    out.changed_ratio =
        static_cast<double>(active_px) / static_cast<double>(total_px);

    const bool significant = (out.motion_score >= _opts.min_motion_score &&
                              out.changed_ratio >= _opts.min_changed_ratio) ||
                             out.changed_ratio >= (_opts.min_changed_ratio * 4.0) ||
                             out.peak_block_score >= (_opts.min_motion_score * 2.2);

    if (!significant || active_px == 0) {
        out.kind = frame_change_kind::unchanged;
        return out;
    }

    // Morphological close bridges gaps between glyphs/icons inside a changed
    // widget; open removes isolated single-pixel compression artifacts.
    cv::Mat cleaned;
    const cv::Mat kernel_open =
        cv::getStructuringElement(cv::MORPH_RECT, cv::Size(2, 2));
    const cv::Mat kernel_close =
        cv::getStructuringElement(cv::MORPH_RECT, cv::Size(7, 7));
    cv::morphologyEx(active_mask, cleaned, cv::MORPH_OPEN, kernel_open);
    cv::morphologyEx(cleaned, cleaned, cv::MORPH_CLOSE, kernel_close);

    cv::Rect work_bbox = nonzero_bounding_box(cleaned);
    if (work_bbox.empty()) {
        work_bbox = nonzero_bounding_box(active_mask);
    }

    if (!work_bbox.empty()) {
        const double sx =
            static_cast<double>(orig_sz.width) / static_cast<double>(work_sz.width);
        const double sy =
            static_cast<double>(orig_sz.height) / static_cast<double>(work_sz.height);
        const int x0 = std::clamp(
            static_cast<int>(std::floor(work_bbox.x * sx)), 0, orig_sz.width - 1);
        const int y0 = std::clamp(
            static_cast<int>(std::floor(work_bbox.y * sy)), 0, orig_sz.height - 1);
        const int x1 = std::clamp(
            static_cast<int>(std::ceil((work_bbox.x + work_bbox.width) * sx)),
            x0 + 1, orig_sz.width);
        const int y1 = std::clamp(
            static_cast<int>(std::ceil((work_bbox.y + work_bbox.height) * sy)),
            y0 + 1, orig_sz.height);
        out.changed_bbox = cv::Rect(x0, y0, x1 - x0, y1 - y0);
    }

    const double bbox_area_ratio =
        static_cast<double>(out.changed_bbox.area()) /
        static_cast<double>(std::max(1, orig_sz.width * orig_sz.height));

    if (out.changed_ratio >= _opts.transition_ratio_threshold ||
        (bbox_area_ratio >= 0.65 && out.changed_ratio >= 0.12)) {
        out.kind = frame_change_kind::scene_transition;
    } else {
        out.kind = frame_change_kind::localized_change;
    }

    return out;
}

std::string visual_diff_note(const frame_diff_summary &_diff) {
    char buf[192];
    const double pct = _diff.changed_ratio * 100.0;
    if (_diff.kind == frame_change_kind::unchanged) {
        std::snprintf(buf, sizeof(buf),
                      " [visual: unchanged, changed=%.1f%%]", pct);
        return buf;
    }
    if (_diff.kind == frame_change_kind::localized_change &&
        !_diff.changed_bbox.empty()) {
        std::snprintf(
            buf, sizeof(buf),
            " [visual: localized_change at box %d,%d %dx%d, changed=%.1f%%]",
            _diff.changed_bbox.x, _diff.changed_bbox.y,
            _diff.changed_bbox.width, _diff.changed_bbox.height, pct);
        return buf;
    }
    std::snprintf(buf, sizeof(buf),
                  " [visual: %s, changed=%.1f%%]",
                  kind_name(_diff.kind), pct);
    return buf;
}

visual_settle_result
wait_for_visual_settle(adb_api &_adb, const cv::Mat &_pre_action_bgr,
                       const visual_settle_options &_opts) {
    visual_settle_result out;
    const auto start = std::chrono::steady_clock::now();
    auto elapsed_now = [&start]() -> int {
        return static_cast<int>(
            std::chrono::duration_cast<std::chrono::milliseconds>(
                std::chrono::steady_clock::now() - start)
                .count());
    };

    if (_opts.initial_delay_ms > 0) {
        (void)_adb.delay_after_action(
            std::chrono::milliseconds(_opts.initial_delay_ms));
    }

    cv::Mat prev_frame = _pre_action_bgr;
    bool saw_onset = false;
    int stable_streak = 0;

    while (true) {
        cv::Mat curr;
        if (!_adb.screencap_bgr(&curr) || curr.empty()) {
            out.elapsed_ms = elapsed_now();
            return out;
        }
        ++out.frames_sampled;
        out.final_frame = curr;
        out.elapsed_ms = elapsed_now();

        if (!_pre_action_bgr.empty()) {
            out.net_diff = compare_frames(_pre_action_bgr, curr, _opts.diff);
            if (!saw_onset &&
                out.net_diff.kind != frame_change_kind::unchanged) {
                saw_onset = true;
                out.onset_ms = out.elapsed_ms;
            }
        }

        if (!prev_frame.empty() && out.frames_sampled >= 2) {
            const frame_diff_summary step_diff =
                compare_frames(prev_frame, curr, _opts.diff);
            if (step_diff.motion_score <= _opts.stable_motion_threshold &&
                step_diff.kind == frame_change_kind::unchanged) {
                ++stable_streak;
                // Once the screen has already changed relative to pre-action,
                // one quiet interval confirms the transition settled; if it
                // never changed at all, require two quiet intervals so a slow
                // onset isn't cut off immediately.
                if (saw_onset || stable_streak >= 2) {
                    out.settled = true;
                    break;
                }
            } else {
                stable_streak = 0;
            }
        }

        prev_frame = curr;
        if (out.elapsed_ms >= _opts.max_wait_ms) {
            break;
        }
        const int remaining = _opts.max_wait_ms - out.elapsed_ms;
        const int sleep_ms = std::min(_opts.poll_interval_ms, remaining);
        if (sleep_ms > 0) {
            (void)_adb.delay_after_action(std::chrono::milliseconds(sleep_ms));
        }
    }

    return out;
}

std::string visual_settle_note(const visual_settle_result &_res) {
    if (_res.frames_sampled <= 0) {
        return {};
    }
    char buf[256];
    const double pct = _res.net_diff.changed_ratio * 100.0;
    const char *status = _res.settled ? "settled" : "timeout";
    if (_res.net_diff.kind == frame_change_kind::localized_change &&
        !_res.net_diff.changed_bbox.empty()) {
        std::snprintf(buf, sizeof(buf),
                      " (%s in %d ms; localized_change at box %d,%d %dx%d, "
                      "changed=%.1f%%)",
                      status, _res.elapsed_ms, _res.net_diff.changed_bbox.x,
                      _res.net_diff.changed_bbox.y,
                      _res.net_diff.changed_bbox.width,
                      _res.net_diff.changed_bbox.height, pct);
        return buf;
    }
    std::snprintf(buf, sizeof(buf), " (%s in %d ms; %s, changed=%.1f%%)",
                  status, _res.elapsed_ms, kind_name(_res.net_diff.kind), pct);
    return buf;
}

} // namespace campcat
