#include "core/realtime/screen_capture_source.h"

namespace campcat::realtime {

namespace {

class stub_capture_source final : public screen_capture_source {
public:
    bool start(frame_queue &, std::string *_error_out) override {
        if (_error_out != nullptr) {
            *_error_out = "ScreenCaptureKit is only available on macOS";
        }
        return false;
    }

    void stop() override {}
    bool is_running() const override { return false; }
};

} // namespace

std::unique_ptr<screen_capture_source>
make_sck_capture_source(screen_capture_options) {
    return std::make_unique<stub_capture_source>();
}

} // namespace campcat::realtime
