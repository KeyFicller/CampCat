#pragma once

#include "core/adb_client.h"

#include <jni.h>

namespace campcat::android {

/// Calls the session from the same worker and JNI invocation that created it.
class device final : public adb_api {
public:
    device(JNIEnv *_env, jobject _session);

    bool should_stop() const;
    bool screencap_bgr(cv::Mat *_out, int _timeout_ms,
                       std::string *_diagnostic) override;
    bool capture_with_exclusion(cv::Mat *_out, int _timeout_ms,
                                std::string *_diagnostic, cv::Rect *_excluded);
    bool tap(int _x, int _y) override;
    bool swipe(int _x1, int _y1, int _x2, int _y2, int _duration_ms) override;
    bool delay_after_action(std::chrono::milliseconds _delay) const override;

    std::vector<std::string> list_devices(int) override { return {}; }
    void set_serial(const std::string &) override {}
    bool run(const std::vector<std::string> &, std::string *, std::string *,
             int) override {
        return false;
    }
    bool connect_remote(std::string_view, int, std::string *,
                        std::string *) override {
        return false;
    }
    bool keyevent(int) override { return false; }
    bool home_and_kill_all(int) override { return false; }

private:
    JNIEnv *m_env;
    jobject m_session;
    jmethodID m_stopped = nullptr;
    jmethodID m_capture = nullptr;
    jmethodID m_gesture = nullptr;
    jfieldID m_width = nullptr;
    jfieldID m_height = nullptr;
    jfieldID m_argb = nullptr;
    jfieldID m_excluded_controls = nullptr;
};

} // namespace campcat::android
