#include "android_device.h"
#include "ccat_driver/ccat_program_runner.h"
#include "core/app_config.h"
#include "core/script/bundle_runtime.h"

#include <jni.h>
#include <nlohmann/json.hpp>

#include <cmath>
#include <exception>
#include <stdexcept>
#include <string>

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
