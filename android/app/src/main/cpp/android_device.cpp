#include "android_device.h"

#include <algorithm>
#include <cstdint>
#include <stdexcept>
#include <thread>
#include <utility>

namespace campcat::android {

device::device(JNIEnv *_env, jobject _session)
    : m_env(_env), m_session(_session) {
    const jclass session = m_env->GetObjectClass(m_session);
    if (session == nullptr)
        throw std::runtime_error("missing device session");
    m_stopped = m_env->GetMethodID(session, "shouldStop", "()Z");
    if (m_stopped == nullptr)
        throw std::runtime_error("missing stop callback");
    m_capture = m_env->GetMethodID(session, "capture",
                                   "(I)Lcom/campcat/edge/CapturedFrame;");
    if (m_capture == nullptr)
        throw std::runtime_error("missing capture callback");
    m_gesture = m_env->GetMethodID(session, "gesture", "(IIIII)Z");
    if (m_gesture == nullptr)
        throw std::runtime_error("missing gesture callback");
    const jclass frame = m_env->FindClass("com/campcat/edge/CapturedFrame");
    if (frame == nullptr)
        throw std::runtime_error("missing captured frame type");
    m_width = m_env->GetFieldID(frame, "width", "I");
    if (m_width == nullptr)
        throw std::runtime_error("missing frame width");
    m_height = m_env->GetFieldID(frame, "height", "I");
    if (m_height == nullptr)
        throw std::runtime_error("missing frame height");
    m_argb = m_env->GetFieldID(frame, "argb", "[I");
    if (m_argb == nullptr)
        throw std::runtime_error("missing frame pixels");
    m_excluded_controls = m_env->GetFieldID(frame, "excludedControls", "[I");
    if (m_excluded_controls == nullptr)
        throw std::runtime_error("missing frame exclusion field");
}

bool device::should_stop() const {
    return m_env->ExceptionCheck() ||
           m_env->CallBooleanMethod(m_session, m_stopped) == JNI_TRUE ||
           m_env->ExceptionCheck();
}

bool device::screencap_bgr(cv::Mat *_out, int _timeout_ms,
                           std::string *_diagnostic) {
    return capture_with_exclusion(_out, _timeout_ms, _diagnostic, nullptr);
}

bool device::capture_with_exclusion(cv::Mat *_out, int _timeout_ms,
                                    std::string *_diagnostic, cv::Rect *_excluded) {
    if (should_stop() || m_env->PushLocalFrame(5) < 0)
        return false;
    struct local_frame {
        JNIEnv *env;
        ~local_frame() { env->PopLocalFrame(nullptr); }
    } locals{m_env};
    const jobject frame = m_env->CallObjectMethod(m_session, m_capture,
                                                  std::min(_timeout_ms, 5000));
    if (m_env->ExceptionCheck() || frame == nullptr) {
        if (_diagnostic)
            *_diagnostic = "Android screenshot unavailable";
        return false;
    }
    const jint width = m_env->GetIntField(frame, m_width);
    const jint height = m_env->GetIntField(frame, m_height);
    const auto argb =
        static_cast<jintArray>(m_env->GetObjectField(frame, m_argb));
    if (!argb || width <= 0 || height <= 0 ||
        static_cast<std::int64_t>(width) * height !=
            m_env->GetArrayLength(argb)) {
        if (_diagnostic)
            *_diagnostic = "Android screenshot has invalid dimensions";
        return false;
    }
    if (_excluded) {
        *_excluded = {};
        const auto bounds = static_cast<jintArray>(m_env->GetObjectField(frame, m_excluded_controls));
        if (bounds && m_env->GetArrayLength(bounds) == 4) {
            jint edges[4];
            m_env->GetIntArrayRegion(bounds, 0, 4, edges);
            if (m_env->ExceptionCheck()) return false;
            *_excluded = cv::Rect(cv::Point(edges[0], edges[1]), cv::Point(edges[2], edges[3]));
        }
    }

    cv::Mat image(height, width, CV_8UC3);
    auto *pixels =
        static_cast<jint *>(m_env->GetPrimitiveArrayCritical(argb, nullptr));
    if (pixels == nullptr)
        return false;
    auto *bgr = image.ptr<cv::Vec3b>();
    for (std::size_t i = 0; i < image.total(); ++i) {
        const auto pixel = static_cast<std::uint32_t>(pixels[i]);
        bgr[i] = {static_cast<unsigned char>(pixel),
                  static_cast<unsigned char>(pixel >> 8),
                  static_cast<unsigned char>(pixel >> 16)};
    }
    m_env->ReleasePrimitiveArrayCritical(argb, pixels, JNI_ABORT);
    *_out = std::move(image);
    return !should_stop();
}

bool device::tap(int _x, int _y) { return swipe(_x, _y, _x, _y, 40); }

bool device::swipe(int _x1, int _y1, int _x2, int _y2, int _duration_ms) {
    if (should_stop())
        return false;
    const auto sent = m_env->CallBooleanMethod(m_session, m_gesture, _x1, _y1,
                                               _x2, _y2, _duration_ms);
    return sent == JNI_TRUE && !should_stop();
}

bool device::delay_after_action(std::chrono::milliseconds _delay) const {
    while (_delay.count() > 0 && !should_stop()) {
        const auto slice = std::min(_delay, std::chrono::milliseconds(40));
        std::this_thread::sleep_for(slice);
        _delay -= slice;
    }
    return !should_stop();
}

} // namespace campcat::android
