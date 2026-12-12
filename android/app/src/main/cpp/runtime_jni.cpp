#include "android_device.h"
#include "ccat_driver/ccat_program_runner.h"
#include "core/app_config.h"
#include "core/script/ccat_bundle.h"
#include "core/script/ccat_interpreter.h"
#include "core/script/bundle_runtime.h"
#include "core/script/routing_graph.h"
#include "core/template_matcher.h"

#include <jni.h>
#include <nlohmann/json.hpp>
#include <opencv2/imgproc.hpp>

#include <algorithm>
#include <cmath>
#include <exception>
#include <stdexcept>
#include <string>
#include <unordered_set>

namespace {

std::string read_utf8(JNIEnv *_env, jbyteArray _bytes) {
    const jsize size = _env->GetArrayLength(_bytes);
    std::string text(size, '\0');
    if (size != 0) {
        _env->GetByteArrayRegion(_bytes, 0, size,
                                 reinterpret_cast<jbyte *>(text.data()));
    }
    return text;
}

jbyteArray encode_result(JNIEnv *_env, const nlohmann::json &_response) {
    const std::string text = _response.dump(
        -1, ' ', false, nlohmann::json::error_handler_t::replace);
    const auto size = static_cast<jsize>(text.size());
    jbyteArray bytes = _env->NewByteArray(size);
    if (bytes != nullptr) {
        _env->SetByteArrayRegion(bytes, 0, size,
                                 reinterpret_cast<const jbyte *>(text.data()));
    }
    return bytes;
}

template <typename Call>
jbyteArray with_runtime(JNIEnv *_env, jobject _session,
                        jbyteArray _library_path, jbyteArray _graph,
                        jdouble _template_scale, Call _call) {
    try {
        if (!_session || !_library_path || !_graph) {
            throw std::invalid_argument("missing Android runtime arguments");
        }
        if (!std::isfinite(_template_scale) || _template_scale <= 0.0) {
            throw std::invalid_argument("invalid template scale");
        }
        campcat::app_config cfg;
        cfg.config_home = read_utf8(_env, _library_path);
        cfg.replay.enabled = false;
        cfg.match.template_scale = _template_scale;
        const auto graph = read_utf8(_env, _graph);
        if (_env->ExceptionCheck())
            return nullptr;
        campcat::android::device device(_env, _session);
        const auto reply = _call(device, cfg, graph);
        return _env->ExceptionCheck() ? nullptr : encode_result(_env, reply);
    } catch (const std::exception &ex) {
        if (!_env->ExceptionCheck()) {
            const jclass clazz =
                _env->FindClass("java/lang/IllegalStateException");
            if (clazz != nullptr)
                _env->ThrowNew(clazz, ex.what());
        }
        return nullptr;
    }
}

const char *kind_name(campcat::ccat_lang::locate_kind _kind) {
    using campcat::ccat_lang::locate_kind;
    switch (_kind) {
    case locate_kind::page:
        return "page";
    case locate_kind::transient:
        return "transient";
    case locate_kind::interrupt:
        return "popup";
    case locate_kind::unknown:
        return "unknown";
    case locate_kind::ambiguous:
        return "ambiguous";
    case locate_kind::error:
        return "error";
    }
    return "error";
}

constexpr int signature_width = 40;
constexpr int signature_height = 24;

std::string encode_signature(const cv::Mat &_frame, const cv::Rect &_excluded) {
    constexpr char digits[] = "0123456789abcdef";
    cv::Mat thumbnail;
    cv::resize(_frame, thumbnail, cv::Size(signature_width, signature_height), 0, 0, cv::INTER_AREA);
    std::string hex;
    hex.reserve(thumbnail.total() * 6);
    for (int y = 0; y < signature_height; ++y) {
        for (int x = 0; x < signature_width; ++x) {
            const cv::Point top_left(x * _frame.cols / signature_width, y * _frame.rows / signature_height);
            const cv::Point bottom_right(((x + 1) * _frame.cols + signature_width - 1) / signature_width,
                                         ((y + 1) * _frame.rows + signature_height - 1) / signature_height);
            if (!(cv::Rect(top_left, bottom_right) & _excluded).empty()) {
                hex.append(6, '-');
                continue;
            }
            const auto pixel = thumbnail.at<cv::Vec3b>(y, x);
            for (int channel = 0; channel < 3; ++channel) {
                const auto value = pixel[channel];
                hex.push_back(digits[value >> 4]);
                hex.push_back(digits[value & 15]);
            }
        }
    }
    return hex;
}

bool matches_signature(const std::string &_current, const std::string &_cached) {
    if (_current.size() != _cached.size())
        return false;
    const auto nibble = [](char _value) {
        if (_value >= '0' && _value <= '9') return _value - '0';
        if (_value >= 'a' && _value <= 'f') return _value - 'a' + 10;
        return -1;
    };
    int sum = 0;
    int compared = 0;
    for (std::size_t i = 0; i < _current.size(); i += 2) {
        if (_current[i] == '-' || _cached[i] == '-')
            continue;
        const int hi = nibble(_cached[i]);
        const int lo = nibble(_cached[i + 1]);
        if (hi < 0 || lo < 0)
            return false;
        const int difference = std::abs(nibble(_current[i]) * 16 + nibble(_current[i + 1]) - (hi * 16 + lo));
        // Refuse the cache for a strong local change, such as a new popup or dialog.
        if (difference > 22)
            return false;
        sum += difference;
        ++compared;
    }
    return compared >= signature_width * signature_height * 2 && sum <= compared * 3;
}

} // namespace

extern "C" JNIEXPORT jbyteArray JNICALL
Java_com_campcat_edge_NativeRuntime_nativeDescribe(
    JNIEnv *_env, jobject, jobject _session, jbyteArray _library,
    jbyteArray _graph, jdouble _scale) {
    return with_runtime(_env, _session, _library, _graph, _scale,
        [](auto &, const auto &cfg, const auto &graph) {
            return campcat::ccat_lang::routing_graph(cfg.config_home, graph);
        });
}

extern "C" JNIEXPORT jbyteArray JNICALL
Java_com_campcat_edge_NativeRuntime_nativeCheckAnchor(
    JNIEnv *_env, jobject, jobject _session, jbyteArray _library,
    jbyteArray _graph, jdouble _scale, jbyteArray _anchor) {
    return with_runtime(_env, _session, _library, _graph, _scale,
        [&](auto &device, const auto &cfg, const auto &graph) {
            const auto anchor = read_utf8(_env, _anchor);
            if (!anchor.starts_with(graph + ".") ||
                !campcat::ccat_lang::graph_part_name(anchor.substr(graph.size() + 1)))
                return nlohmann::json{{"here", false}};
            cv::Mat frame;
            if (!device.screencap_bgr(&frame, 5000, nullptr))
                return nlohmann::json{{"here", false}};
            campcat::ccat_lang::CcatInterpreter interpreter(
                &device, &cfg, campcat::template_matcher(cfg.match.box_threshold,
                    cfg.match.circle_threshold, cfg.match.multiscale, _scale), cfg.config_home);
            const auto hit = interpreter.check_anchor(anchor, frame, [&] { return device.should_stop(); });
            return nlohmann::json{{"here", hit.here && hit.error.empty()}};
        });
}

extern "C" JNIEXPORT jbyteArray JNICALL
Java_com_campcat_edge_NativeRuntime_nativeNavigate(
    JNIEnv *_env, jobject, jobject _session, jbyteArray _library,
    jbyteArray _graph, jdouble _scale, jbyteArray _target, jbyteArray _edges) {
    return with_runtime(_env, _session, _library, _graph, _scale,
        [&](auto &device, const auto &cfg, const auto &graph) {
            using namespace campcat::ccat_lang;
            if (!_target || !_edges)
                throw std::invalid_argument("missing route");
            const auto target = read_utf8(_env, _target);
            const auto prefix = graph + ".";
            if (!target.starts_with(prefix) || !graph_part_name(target.substr(prefix.size())))
                throw std::invalid_argument("invalid navigation target");
            const auto names = nlohmann::json::parse(read_utf8(_env, _edges))
                .get<std::unordered_set<std::string>>();
            auto loaded = load_graph(cfg.config_home, graph);
            if (!loaded.ok)
                return nlohmann::json{{"ok", false}, {"message", loaded.error}};
            std::erase_if(loaded.graph.edges, [&](const graph_edge &edge) {
                return !names.contains(edge.script);
            });
            CcatInterpreter interpreter(&device, &cfg, campcat::template_matcher(
                cfg.match.box_threshold, cfg.match.circle_threshold, cfg.match.multiscale, _scale),
                cfg.config_home);
            const auto result = interpreter.navigate_to(loaded.graph, target.substr(prefix.size()),
                [&device] { return device.should_stop(); }, nav_limits{.max_interrupts = 0});
            return nlohmann::json{{"ok", result.ok}, {"message", result.message}};
        });
}

extern "C" JNIEXPORT jbyteArray JNICALL
Java_com_campcat_edge_NativeRuntime_nativeRunBundle(JNIEnv *_env, jobject,
                                                    jobject _session,
                                                    jbyteArray _library_path,
                                                    jbyteArray _graph,
                                                    jbyteArray _name,
                                                    jdouble _template_scale) {
    return with_runtime(
        _env, _session, _library_path, _graph, _template_scale,
        [&](auto &device, const auto &cfg, const auto &graph) {
            if (!_name)
                throw std::invalid_argument("missing bundle name");
            const auto name = read_utf8(_env, _name);
            const auto result = campcat::ccat_lang::run_saved_bundle(
                device, cfg, graph, name,
                [&device] { return device.should_stop(); });
            return nlohmann::json{{"ok", result.ok},
                                  {"message", result.message},
                                  {"errorCode", result.error_code}};
        });
}

extern "C" JNIEXPORT jbyteArray JNICALL
Java_com_campcat_edge_NativeRuntime_nativeLocate(JNIEnv *_env, jobject,
                                                 jobject _session,
                                                 jbyteArray _library_path,
                                                 jbyteArray _graph,
                                                 jdouble _template_scale,
                                                 jbyteArray _cached_anchor,
                                                 jbyteArray _cached_signature) {
    return with_runtime(
        _env, _session, _library_path, _graph, _template_scale,
        [&](auto &device, const auto &cfg, const auto &graph) {
            if (cfg.config_home.empty() ||
                !campcat::ccat_lang::graph_part_name(graph)) {
                return nlohmann::json{{"kind", "error"},
                                      {"message", "invalid graph or library"}};
            }
            cv::Mat frame;
            cv::Rect excluded;
            std::string error;
            if (!device.capture_with_exclusion(&frame, 5000, &error, &excluded)) {
                return nlohmann::json{{"kind", "error"}, {"message", error}};
            }
            const auto signature = encode_signature(frame, excluded);
            const auto cached = read_utf8(_env, _cached_anchor);
            const auto prefix = graph + ".";
            if (cached.starts_with(prefix) && campcat::ccat_lang::graph_part_name(cached.substr(prefix.size())) &&
                matches_signature(signature, read_utf8(_env, _cached_signature))) {
                return nlohmann::json{{"kind", "page"}, {"anchor", cached}, {"cached", true}};
            }
            const auto hit =
                campcat::locate_on_frame(&device, &cfg, graph, frame, &error);
            auto reply =
                nlohmann::json{{"kind", kind_name(hit.kind)},
                               {"message", error.empty() ? hit.detail : error}};
            if (!hit.id.empty())
                reply["anchor"] = graph + "." + hit.id;
            if (hit.kind == campcat::ccat_lang::locate_kind::page)
                reply["signature"] = signature;
            return reply;
        });
}
