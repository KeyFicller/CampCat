#include "core/app_config.h"
#include "core/script/bundle_runtime.h"

#include <jni.h>
#include <nlohmann/json.hpp>

#include <cstdint>
#include <exception>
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

jbyteArray encode_result(JNIEnv *_env,
                         const campcat::automation_cycle_result &_result) {
    const nlohmann::json response{{"ok", _result.ok},
                                  {"message", _result.message},
                                  {"errorCode", _result.error_code}};
    const std::string text =
        response.dump(-1, ' ', false, nlohmann::json::error_handler_t::replace);
    const auto size = static_cast<jsize>(text.size());
    jbyteArray bytes = _env->NewByteArray(size);
    if (bytes != nullptr) {
        _env->SetByteArrayRegion(bytes, 0, size,
                                 reinterpret_cast<const jbyte *>(text.data()));
    }
    return bytes;
}

} // namespace

// The device adapter owns the handle and keeps it alive for this synchronous
// call.
extern "C" JNIEXPORT jbyteArray JNICALL
Java_com_campcat_edge_NativeRuntime_nativeRunBundle(JNIEnv *_env, jobject,
                                                    jlong _device_handle,
                                                    jbyteArray _library_path,
                                                    jbyteArray _graph,
                                                    jbyteArray _name) {
    try {
        if (_device_handle == 0 || !_library_path || !_graph || !_name) {
            return encode_result(
                _env, {.message = "missing device or bundle arguments",
                       .error_code = "invalid_argument"});
        }
        auto *device = reinterpret_cast<campcat::adb_api *>(
            static_cast<std::uintptr_t>(_device_handle));
        campcat::app_config cfg;
        cfg.config_home = read_utf8(_env, _library_path);
        const auto graph = read_utf8(_env, _graph);
        const auto name = read_utf8(_env, _name);
        if (_env->ExceptionCheck()) {
            return nullptr;
        }
        return encode_result(
            _env, campcat::ccat_lang::run_saved_bundle(
                      *device, cfg, graph, name, [] { return false; }));
    } catch (const std::exception &ex) {
        jclass clazz = _env->FindClass("java/lang/IllegalStateException");
        if (clazz != nullptr) {
            _env->ThrowNew(clazz, ex.what());
        }
        return nullptr;
    }
}
