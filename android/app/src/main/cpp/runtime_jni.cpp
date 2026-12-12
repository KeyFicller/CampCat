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
                                                 jdouble _template_scale) {
    return with_runtime(
        _env, _session, _library_path, _graph, _template_scale,
        [](auto &device, const auto &cfg, const auto &graph) {
            if (cfg.config_home.empty() ||
                !campcat::ccat_lang::graph_part_name(graph)) {
                return nlohmann::json{{"kind", "error"},
                                      {"message", "invalid graph or library"}};
            }
            cv::Mat frame;
            std::string error;
            if (!device.screencap_bgr(&frame, 5000, &error)) {
                return nlohmann::json{{"kind", "error"}, {"message", error}};
            }
            const auto hit =
                campcat::locate_on_frame(&device, &cfg, graph, frame, &error);
            auto reply =
                nlohmann::json{{"kind", kind_name(hit.kind)},
                               {"message", error.empty() ? hit.detail : error}};
            if (!hit.id.empty())
                reply["anchor"] = graph + "." + hit.id;
            return reply;
        });
}
