#pragma once

#include "core/realtime/frame_queue.h"

#include <nlohmann/json.hpp>
#include <opencv2/core.hpp>

#include <cstdint>
#include <memory>
#include <string>
#include <vector>

namespace campcat::realtime {

/**
 * @brief One structured visual element extracted from a frame.
 */
struct ui_element {
    int id = 0;
    std::string label;
    float confidence = 1.0f;
    cv::Rect bbox;
    double norm_cx = 0.0;
    double norm_cy = 0.0;
    std::string source; // "opencv" | "yolo" | "pytorch" | ...
};

/**
 * @brief Structured representation of a single screen frame handed to the LLM.
 */
struct scene_state {
    uint64_t frame_seq = 0;
    int width = 0;
    int height = 0;
    double motion_ratio = 1.0;
    bool skipped_static = false;
    std::vector<ui_element> elements;

    nlohmann::json to_json() const;
    std::string to_prompt_text() const;
};

/**
 * @brief Stage-2 interface: convert a raw BGR frame into structured scene info.
 */
class frame_extractor {
public:
    virtual ~frame_extractor() = default;

    virtual bool extract(const captured_frame &_frame, scene_state *_out,
                         std::string *_error_out = nullptr) = 0;
};

struct opencv_extractor_options {
    /// Minimum changed-pixel ratio (0..1) vs previous frame to emit a non-static scene.
    double min_motion_ratio = 0.002;
    /// Maximum number of salient UI boxes kept in the structured output.
    int max_elements = 24;
    /// Minimum box width and height in pixels.
    int min_box_side = 24;
    /// Ignore boxes covering more than this fraction of the screen area.
    double max_box_area_ratio = 0.45;
    /// Directory of sliced UI sprites. Empty leaves contour labels unnamed.
    std::string sprite_dir;
};

/**
 * @brief Built-in OpenCV extractor: motion gating + edge/contour UI candidate extraction.
 */
class opencv_extractor final : public frame_extractor {
public:
    explicit opencv_extractor(opencv_extractor_options _opts = {});
    ~opencv_extractor() override;

    bool extract(const captured_frame &_frame, scene_state *_out,
                 std::string *_error_out = nullptr) override;

    void reset_motion_baseline();

private:
    struct sprite_lib;

    void ensure_sprite_lib();
    void name_sprites(const cv::Mat &_gray, scene_state *_scene) const;

    opencv_extractor_options m_opts;
    cv::Mat m_prev_small_gray;
    std::unique_ptr<sprite_lib> m_sprite_lib;
};

struct external_vision_options {
    /// Base URL of a local YOLO / PyTorch vision HTTP service.
    std::string base_url = "http://127.0.0.1:8090";
    /// Endpoint path accepting JPEG bytes and returning JSON detections.
    std::string path = "/detect";
    /// JPEG encoding quality (1..100).
    int jpeg_quality = 80;
    /// HTTP timeout in milliseconds.
    int timeout_ms = 2000;
    /// Fall back to built-in OpenCV extraction if the external worker is unreachable.
    bool fallback_to_opencv = true;
};

/**
 * @brief HTTP bridge to an external YOLO / PyTorch perception worker.
 */
class external_vision_extractor final : public frame_extractor {
public:
    explicit external_vision_extractor(external_vision_options _opts = {},
                                       opencv_extractor_options _fallback_opts = {});

    bool extract(const captured_frame &_frame, scene_state *_out,
                 std::string *_error_out = nullptr) override;

    /// Parse JSON payload from the vision service into `_out`.
    static bool parse_response_json(const std::string &_body, int _width,
                                    int _height, scene_state *_out,
                                    std::string *_error_out = nullptr);

private:
    external_vision_options m_opts;
    opencv_extractor m_fallback;
};

} // namespace campcat::realtime
