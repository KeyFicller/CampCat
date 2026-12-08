#include "core/realtime/perception.h"

#include <httplib.h>
#include <opencv2/imgcodecs.hpp>
#include <opencv2/imgproc.hpp>

#include <algorithm>
#include <cmath>
#include <filesystem>
#include <iomanip>
#include <sstream>

namespace campcat::realtime {

namespace {

std::string classify_box_shape(const cv::Rect &_r, int _img_w, int _img_h) {
    const double aspect =
        _r.height > 0 ? static_cast<double>(_r.width) / _r.height : 1.0;
    const double area_ratio =
        (_img_w > 0 && _img_h > 0)
            ? static_cast<double>(_r.area()) / (static_cast<double>(_img_w) * _img_h)
            : 0.0;
    if (aspect > 2.2) {
        return "banner_or_button";
    }
    if (aspect >= 0.7 && aspect <= 1.4 && area_ratio < 0.04) {
        return "icon";
    }
    if (area_ratio >= 0.08) {
        return "panel";
    }
    return "widget";
}

constexpr double k_sprite_threshold = 0.84;

struct peak {
    double score = -1.0;
    cv::Point loc{};
};

bool fill_desc(const cv::Mat &_gray, const cv::Mat &_mask, float _out[64]) {
    if (_gray.empty() || _gray.cols < 8 || _gray.rows < 8) {
        return false;
    }
    cv::Mat g;
    cv::resize(_gray, g, cv::Size(8, 8), 0, 0, cv::INTER_AREA);
    g.convertTo(g, CV_32F);
    if (!_mask.empty() && _mask.size() == _gray.size()) {
        cv::Mat m;
        cv::resize(_mask, m, cv::Size(8, 8), 0, 0, cv::INTER_NEAREST);
        float sum = 0.0F;
        int n = 0;
        for (int y = 0; y < 8; ++y) {
            const float *row = g.ptr<float>(y);
            const uchar *mr = m.ptr<uchar>(y);
            for (int x = 0; x < 8; ++x) {
                if (mr[x] > 0) {
                    sum += row[x];
                    ++n;
                }
            }
        }
        const float mean = n > 0 ? sum / static_cast<float>(n) : 0.0F;
        for (int y = 0; y < 8; ++y) {
            float *row = g.ptr<float>(y);
            const uchar *mr = m.ptr<uchar>(y);
            for (int x = 0; x < 8; ++x) {
                if (mr[x] == 0) {
                    row[x] = mean;
                }
            }
        }
    }
    float sum = 0.0F;
    for (int y = 0; y < 8; ++y) {
        const float *row = g.ptr<float>(y);
        for (int x = 0; x < 8; ++x) {
            sum += row[x];
        }
    }
    const float mu = sum / 64.0F;
    float var = 0.0F;
    int i = 0;
    for (int y = 0; y < 8; ++y) {
        const float *row = g.ptr<float>(y);
        for (int x = 0; x < 8; ++x, ++i) {
            _out[i] = row[x] - mu;
            var += _out[i] * _out[i];
        }
    }
    if (var < 64.0F) {
        return false;
    }
    const float inv = 1.0F / std::sqrt(var);
    for (int k = 0; k < 64; ++k) {
        _out[k] *= inv;
    }
    return true;
}

peak gray_masked_peak(const cv::Mat &_hay_u8, const cv::Mat &_templ_u8,
                      const cv::Mat &_mask_u8) {
    peak out;
    if (_hay_u8.empty() || _templ_u8.empty() || _hay_u8.cols < _templ_u8.cols ||
        _hay_u8.rows < _templ_u8.rows) {
        return out;
    }
    if (_mask_u8.empty() || _mask_u8.size() != _templ_u8.size()) {
        cv::Mat result;
        cv::matchTemplate(_hay_u8, _templ_u8, result, cv::TM_CCOEFF_NORMED);
        cv::minMaxLoc(result, nullptr, &out.score, nullptr, &out.loc);
        if (!std::isfinite(out.score)) {
            out.score = -1.0;
        }
        return out;
    }

    cv::Mat mask_bin;
    cv::compare(_mask_u8, 0, mask_bin, cv::CMP_GT);
    cv::Mat mask_f;
    mask_bin.convertTo(mask_f, CV_32F, 1.0 / 255.0);
    const double n = cv::sum(mask_f)[0];
    if (n < 8.0) {
        return out;
    }
    cv::Mat hay_f;
    cv::Mat templ_f;
    _hay_u8.convertTo(hay_f, CV_32F);
    _templ_u8.convertTo(templ_f, CV_32F);
    const cv::Mat ones = cv::Mat::ones(_templ_u8.size(), CV_32F);
    const double st = cv::sum(templ_f.mul(mask_f))[0];
    const double st2 = cv::sum(templ_f.mul(templ_f).mul(mask_f))[0];
    const double var_t = st2 - st * st / n;
    if (var_t <= 1e-6) {
        return out;
    }
    cv::Mat a;
    cv::Mat b;
    cv::Mat sq;
    cv::matchTemplate(hay_f, templ_f, a, cv::TM_CCORR, mask_bin);
    cv::matchTemplate(hay_f, ones, b, cv::TM_CCORR, mask_bin);
    const cv::Mat hay_sq = hay_f.mul(hay_f);
    cv::matchTemplate(hay_sq, ones, sq, cv::TM_CCORR, mask_bin);
    a.convertTo(a, CV_64F);
    b.convertTo(b, CV_64F);
    sq.convertTo(sq, CV_64F);
    cv::Mat num = a - st * b / n;
    cv::Mat var_s = sq - b.mul(b) / n;
    cv::max(var_s, 0.0, var_s);
    cv::Mat den;
    cv::sqrt(var_s, den);
    den *= std::sqrt(var_t);
    cv::Mat result;
    cv::divide(num, den, result);
    cv::Mat flat;
    cv::compare(den, 1e-6, flat, cv::CMP_LT);
    result.setTo(0.0, flat);
    cv::minMaxLoc(result, nullptr, &out.score, nullptr, &out.loc);
    if (!std::isfinite(out.score)) {
        out.score = -1.0;
    }
    return out;
}

std::string sprite_label(const std::filesystem::path &_path) {
    const std::string parent = _path.parent_path().filename().string();
    const std::string stem = _path.stem().string();
    const auto sep = parent.find("--");
    if (sep == std::string::npos) {
        return parent.empty() ? stem : parent + "/" + stem;
    }
    std::string mid = parent.substr(sep + 2);
    const auto sep2 = mid.find("--");
    if (sep2 != std::string::npos) {
        mid = mid.substr(0, sep2);
    }
    const auto hy = mid.find('-');
    if (hy != std::string::npos) {
        mid = mid.substr(0, hy);
    }
    if (mid.empty()) {
        return stem;
    }
    return mid + "/" + stem;
}

double compute_iou(const cv::Rect &_a, const cv::Rect &_b) {
    const cv::Rect inter = _a & _b;
    const double inter_area = static_cast<double>(inter.area());
    if (inter_area <= 0.0) {
        return 0.0;
    }
    const double union_area =
        static_cast<double>(_a.area() + _b.area()) - inter_area;
    return union_area > 0.0 ? inter_area / union_area : 0.0;
}

} // namespace

nlohmann::json scene_state::to_json() const {
    nlohmann::json arr = nlohmann::json::array();
    for (const auto &el : elements) {
        arr.push_back({
            {"id", el.id},
            {"label", el.label},
            {"confidence", el.confidence},
            {"bbox", {el.bbox.x, el.bbox.y, el.bbox.width, el.bbox.height}},
            {"center", {el.norm_cx, el.norm_cy}},
            {"source", el.source},
        });
    }
    return {
        {"frame_seq", frame_seq},
        {"width", width},
        {"height", height},
        {"motion_ratio", motion_ratio},
        {"skipped_static", skipped_static},
        {"elements", std::move(arr)},
    };
}

std::string scene_state::to_prompt_text() const {
    std::ostringstream oss;
    oss << std::fixed << std::setprecision(3);
    oss << "Frame #" << frame_seq << " (" << width << "x" << height
        << ", motion=" << motion_ratio << ")\n";
    if (elements.empty()) {
        oss << "Elements: none detected.\n";
        return oss.str();
    }
    oss << "Elements (id | label | center_norm(x,y) | size(wxh) | conf | src):\n";
    for (const auto &el : elements) {
        oss << "  [" << el.id << "] " << el.label << " @ (" << el.norm_cx
            << ", " << el.norm_cy << ") " << el.bbox.width << "x"
            << el.bbox.height << " conf=" << std::setprecision(2)
            << el.confidence << std::setprecision(3) << " (" << el.source
            << ")\n";
    }
    return oss.str();
}

struct opencv_extractor::sprite_lib {
    struct item {
        std::string label;
        cv::Mat gray;
        cv::Mat mask;
        float desc[64]{};
        int w = 0;
        int h = 0;
    };
    bool loaded = false;
    std::vector<item> items;
};

opencv_extractor::opencv_extractor(opencv_extractor_options _opts)
    : m_opts(std::move(_opts)) {}

opencv_extractor::~opencv_extractor() = default;

void opencv_extractor::ensure_sprite_lib() {
    if (m_sprite_lib && m_sprite_lib->loaded) {
        return;
    }
    m_sprite_lib = std::make_unique<sprite_lib>();
    m_sprite_lib->loaded = true;
    namespace fs = std::filesystem;
    std::error_code ec;
    if (m_opts.sprite_dir.empty() || !fs::is_directory(m_opts.sprite_dir, ec)) {
        return;
    }
    m_sprite_lib->items.reserve(7000);
    fs::recursive_directory_iterator it(
        m_opts.sprite_dir, fs::directory_options::skip_permission_denied, ec);
    const fs::recursive_directory_iterator end;
    for (; !ec && it != end; it.increment(ec)) {
        std::error_code file_ec;
        if (!it->is_regular_file(file_ec) || it->path().extension() != ".png") {
            continue;
        }
        const cv::Mat raw = cv::imread(it->path().string(), cv::IMREAD_UNCHANGED);
        if (raw.empty() || raw.cols < 12 || raw.rows < 12) {
            continue;
        }
        sprite_lib::item item;
        item.w = raw.cols;
        item.h = raw.rows;
        item.label = sprite_label(it->path());
        if (raw.channels() == 4) {
            cv::cvtColor(raw, item.gray, cv::COLOR_BGRA2GRAY);
            cv::Mat alpha;
            cv::extractChannel(raw, alpha, 3);
            double min_a = 0.0;
            cv::minMaxLoc(alpha, &min_a, nullptr);
            if (min_a < 250.0) {
                cv::compare(alpha, 16, item.mask, cv::CMP_GT);
            }
        } else if (raw.channels() == 3) {
            cv::cvtColor(raw, item.gray, cv::COLOR_BGR2GRAY);
        } else if (raw.channels() == 1) {
            item.gray = raw;
        } else {
            continue;
        }
        if (!fill_desc(item.gray, item.mask, item.desc)) {
            continue;
        }
        m_sprite_lib->items.push_back(std::move(item));
    }
}

void opencv_extractor::name_sprites(const cv::Mat &_gray, scene_state *_scene) const {
    if (m_sprite_lib == nullptr || m_sprite_lib->items.empty() || _scene == nullptr) {
        return;
    }
    // ponytail: only names a contour box. A slice with no box of its own is not searched.
    for (auto &el : _scene->elements) {
        const cv::Rect box = el.bbox & cv::Rect(0, 0, _gray.cols, _gray.rows);
        if (box.width < 12 || box.height < 12) {
            continue;
        }
        float crop_desc[64];
        if (!fill_desc(_gray(box), cv::Mat(), crop_desc)) {
            continue;
        }
        const float aspect =
            static_cast<float>(box.width) / static_cast<float>(box.height);
        struct hit {
            int idx = -1;
            float coarse = -2.0F;
        };
        hit top[5];
        int ntop = 0;
        const int nitems = static_cast<int>(m_sprite_lib->items.size());
        for (int i = 0; i < nitems; ++i) {
            const auto &sp = m_sprite_lib->items[static_cast<size_t>(i)];
            const float sa =
                static_cast<float>(sp.w) / static_cast<float>(sp.h);
            if (sa < aspect * 0.78F || sa > aspect * 1.28F) {
                continue;
            }
            const float fit = std::min(static_cast<float>(box.width) / sp.w,
                                       static_cast<float>(box.height) / sp.h);
            if (fit < 0.55F || fit > 1.8F) {
                continue;
            }
            float dot = 0.0F;
            for (int k = 0; k < 64; ++k) {
                dot += crop_desc[k] * sp.desc[k];
            }
            if (ntop < 5) {
                top[ntop++] = hit{i, dot};
                continue;
            }
            int worst = 0;
            for (int t = 1; t < 5; ++t) {
                if (top[t].coarse < top[worst].coarse) {
                    worst = t;
                }
            }
            if (dot > top[worst].coarse) {
                top[worst] = hit{i, dot};
            }
        }
        float best_coarse = -2.0F;
        for (int t = 0; t < ntop; ++t) {
            best_coarse = std::max(best_coarse, top[t].coarse);
        }
        if (best_coarse < 0.35F) {
            continue;
        }

        double best_score = k_sprite_threshold;
        cv::Rect best_box;
        std::string best_label;
        bool found = false;
        for (int t = 0; t < ntop; ++t) {
            const auto &sp =
                m_sprite_lib->items[static_cast<size_t>(top[t].idx)];
            const double sx = static_cast<double>(box.width) / sp.w;
            const double sy = static_cast<double>(box.height) / sp.h;
            const bool native = sp.w <= box.width && sp.h <= box.height &&
                                sx <= 1.35 && sy <= 1.35;
            const double use = native ? 1.0 : std::min(sx, sy);
            int nw = std::max(8, static_cast<int>(std::lround(sp.w * use)));
            int nh = std::max(8, static_cast<int>(std::lround(sp.h * use)));
            nw = std::min(nw, box.width);
            nh = std::min(nh, box.height);
            if (nw < 8 || nh < 8) {
                continue;
            }
            cv::Mat templ;
            cv::Mat mask;
            if (nw == sp.w && nh == sp.h) {
                templ = sp.gray;
                mask = sp.mask;
            } else {
                cv::resize(sp.gray, templ, cv::Size(nw, nh), 0, 0, cv::INTER_AREA);
                if (!sp.mask.empty()) {
                    cv::resize(sp.mask, mask, cv::Size(nw, nh), 0, 0,
                               cv::INTER_NEAREST);
                }
            }
            const peak pk = gray_masked_peak(_gray(box), templ, mask);
            if (pk.score >= k_sprite_threshold && pk.score > best_score) {
                found = true;
                best_score = pk.score;
                best_box = cv::Rect(box.x + pk.loc.x, box.y + pk.loc.y, nw, nh);
                best_label = sp.label;
            }
        }
        if (!found) {
            continue;
        }
        el.label = std::move(best_label);
        el.source = "sprite";
        el.confidence = static_cast<float>(best_score);
        el.bbox = best_box;
        el.norm_cx = (static_cast<double>(best_box.x) + best_box.width * 0.5) /
                     static_cast<double>(_gray.cols);
        el.norm_cy = (static_cast<double>(best_box.y) + best_box.height * 0.5) /
                     static_cast<double>(_gray.rows);
    }
}

void opencv_extractor::reset_motion_baseline() { m_prev_small_gray.release(); }

bool opencv_extractor::extract(const captured_frame &_frame, scene_state *_out,
                               std::string *_error_out) {
    if (_out == nullptr) {
        if (_error_out != nullptr) {
            *_error_out = "opencv_extractor: output pointer is null";
        }
        return false;
    }
    if (_frame.bgr.empty()) {
        if (_error_out != nullptr) {
            *_error_out = "opencv_extractor: empty input frame";
        }
        return false;
    }

    *_out = scene_state{};
    _out->frame_seq = _frame.seq;
    _out->width = _frame.bgr.cols;
    _out->height = _frame.bgr.rows;

    cv::Mat gray;
    if (_frame.bgr.channels() == 3) {
        cv::cvtColor(_frame.bgr, gray, cv::COLOR_BGR2GRAY);
    } else if (_frame.bgr.channels() == 4) {
        cv::cvtColor(_frame.bgr, gray, cv::COLOR_BGRA2GRAY);
    } else {
        gray = _frame.bgr;
    }

    // Downsample for fast frame-to-frame motion ratio estimation.
    cv::Mat small_gray;
    cv::resize(gray, small_gray, cv::Size(160, 90), 0, 0, cv::INTER_AREA);
    double motion_ratio = 1.0;
    if (!m_prev_small_gray.empty() &&
        m_prev_small_gray.size() == small_gray.size()) {
        cv::Mat diff;
        cv::absdiff(small_gray, m_prev_small_gray, diff);
        cv::Mat mask;
        cv::threshold(diff, mask, 12, 255, cv::THRESH_BINARY);
        motion_ratio = static_cast<double>(cv::countNonZero(mask)) /
                       static_cast<double>(small_gray.total());
    }
    m_prev_small_gray = small_gray;
    _out->motion_ratio = motion_ratio;

    if (m_opts.min_motion_ratio > 0.0 && motion_ratio < m_opts.min_motion_ratio) {
        _out->skipped_static = true;
        return true;
    }

    // Edge + morphological closing to group UI icons, buttons, and cards.
    cv::Mat blurred;
    cv::GaussianBlur(gray, blurred, cv::Size(5, 5), 0);
    cv::Mat edges;
    cv::Canny(blurred, edges, 50, 150);
    cv::Mat kernel = cv::getStructuringElement(cv::MORPH_RECT, cv::Size(9, 9));
    cv::Mat closed;
    cv::morphologyEx(edges, closed, cv::MORPH_CLOSE, kernel);

    std::vector<std::vector<cv::Point>> contours;
    cv::findContours(closed, contours, cv::RETR_EXTERNAL,
                     cv::CHAIN_APPROX_SIMPLE);

    const double total_area =
        static_cast<double>(_frame.bgr.cols) * static_cast<double>(_frame.bgr.rows);
    std::vector<cv::Rect> candidates;
    candidates.reserve(contours.size());
    for (const auto &c : contours) {
        const cv::Rect r = cv::boundingRect(c);
        if (r.width < m_opts.min_box_side || r.height < m_opts.min_box_side) {
            continue;
        }
        const double area_ratio = static_cast<double>(r.area()) / total_area;
        if (area_ratio > m_opts.max_box_area_ratio) {
            continue;
        }
        candidates.push_back(r);
    }

    // Non-maximum suppression by area (keep larger enclosing UI container).
    std::sort(candidates.begin(), candidates.end(),
              [](const cv::Rect &a, const cv::Rect &b) {
                  return a.area() > b.area();
              });
    std::vector<cv::Rect> kept;
    for (const auto &cand : candidates) {
        bool overlaps = false;
        for (const auto &k : kept) {
            if (compute_iou(cand, k) > 0.65) {
                overlaps = true;
                break;
            }
        }
        if (!overlaps) {
            kept.push_back(cand);
            if (static_cast<int>(kept.size()) >= m_opts.max_elements) {
                break;
            }
        }
    }

    // Sort top-to-bottom, then left-to-right for stable element IDs.
    std::sort(kept.begin(), kept.end(), [](const cv::Rect &a, const cv::Rect &b) {
        const int row_a = a.y / 40;
        const int row_b = b.y / 40;
        if (row_a != row_b) {
            return row_a < row_b;
        }
        return a.x < b.x;
    });

    int next_id = 1;
    for (const auto &r : kept) {
        ui_element el;
        el.id = next_id++;
        el.label = classify_box_shape(r, _frame.bgr.cols, _frame.bgr.rows);
        el.confidence = 1.0f;
        el.bbox = r;
        el.norm_cx = (static_cast<double>(r.x) + r.width * 0.5) /
                     static_cast<double>(_frame.bgr.cols);
        el.norm_cy = (static_cast<double>(r.y) + r.height * 0.5) /
                     static_cast<double>(_frame.bgr.rows);
        el.source = "opencv";
        _out->elements.push_back(std::move(el));
    }
    if (!m_opts.sprite_dir.empty()) {
        ensure_sprite_lib();
        name_sprites(gray, _out);
    }
    return true;
}

external_vision_extractor::external_vision_extractor(
    external_vision_options _opts, opencv_extractor_options _fallback_opts)
    : m_opts(std::move(_opts)), m_fallback(std::move(_fallback_opts)) {}

bool external_vision_extractor::parse_response_json(const std::string &_body,
                                                    int _width, int _height,
                                                    scene_state *_out,
                                                    std::string *_error_out) {
    if (_out == nullptr) {
        return false;
    }
    nlohmann::json j;
    try {
        j = nlohmann::json::parse(_body);
    } catch (const std::exception &ex) {
        if (_error_out != nullptr) {
            *_error_out = std::string("vision JSON parse failed: ") + ex.what();
        }
        return false;
    }
    if (!j.contains("elements") || !j["elements"].is_array()) {
        if (_error_out != nullptr) {
            *_error_out = "vision JSON missing 'elements' array";
        }
        return false;
    }

    _out->width = _width;
    _out->height = _height;
    _out->elements.clear();
    int next_id = 1;
    for (const auto &item : j["elements"]) {
        if (!item.is_object()) {
            continue;
        }
        ui_element el;
        el.id = item.value("id", next_id);
        next_id = std::max(next_id + 1, el.id + 1);
        el.label = item.value("label", std::string("object"));
        el.confidence = item.value("confidence", 1.0f);
        el.source = item.value("source", std::string("yolo"));
        if (item.contains("bbox") && item["bbox"].is_array() &&
            item["bbox"].size() == 4) {
            const int x = item["bbox"][0].get<int>();
            const int y = item["bbox"][1].get<int>();
            const int w = item["bbox"][2].get<int>();
            const int h = item["bbox"][3].get<int>();
            el.bbox = cv::Rect(x, y, w, h);
            if (_width > 0 && _height > 0) {
                el.norm_cx = (static_cast<double>(x) + w * 0.5) / _width;
                el.norm_cy = (static_cast<double>(y) + h * 0.5) / _height;
            }
        }
        if (item.contains("center") && item["center"].is_array() &&
            item["center"].size() == 2) {
            el.norm_cx = item["center"][0].get<double>();
            el.norm_cy = item["center"][1].get<double>();
        }
        _out->elements.push_back(std::move(el));
    }
    return true;
}

bool external_vision_extractor::extract(const captured_frame &_frame,
                                        scene_state *_out,
                                        std::string *_error_out) {
    if (_out == nullptr || _frame.bgr.empty()) {
        if (_error_out != nullptr) {
            *_error_out = "external_vision_extractor: invalid input";
        }
        return false;
    }

    std::vector<uchar> jpeg_buf;
    std::vector<int> params = {cv::IMWRITE_JPEG_QUALITY,
                               std::clamp(m_opts.jpeg_quality, 1, 100)};
    if (!cv::imencode(".jpg", _frame.bgr, jpeg_buf, params)) {
        if (_error_out != nullptr) {
            *_error_out = "external_vision_extractor: JPEG encode failed";
        }
        return false;
    }

    httplib::Client cli(m_opts.base_url);
    const auto sec = std::max(1, m_opts.timeout_ms / 1000);
    const auto usec = (m_opts.timeout_ms % 1000) * 1000;
    cli.set_connection_timeout(sec, usec);
    cli.set_read_timeout(sec, usec);

    std::string payload(reinterpret_cast<const char *>(jpeg_buf.data()),
                        jpeg_buf.size());
    auto res = cli.Post(m_opts.path, payload, "image/jpeg");
    if (res && res->status == 200) {
        *_out = scene_state{};
        _out->frame_seq = _frame.seq;
        if (parse_response_json(res->body, _frame.bgr.cols, _frame.bgr.rows,
                                _out, _error_out)) {
            return true;
        }
    }

    if (m_opts.fallback_to_opencv) {
        return m_fallback.extract(_frame, _out, _error_out);
    }
    if (_error_out != nullptr && _error_out->empty()) {
        *_error_out = "external_vision_extractor: HTTP request failed";
    }
    return false;
}

} // namespace campcat::realtime
