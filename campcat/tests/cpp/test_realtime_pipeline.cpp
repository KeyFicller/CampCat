#include <core/realtime/adb_dispatcher.h>
#include <core/realtime/frame_queue.h>
#include <core/realtime/llama_cpp_client.h>
#include <core/realtime/perception.h>
#include <core/realtime/realtime_pipeline.h>

#include <gtest/gtest.h>
#include <opencv2/imgcodecs.hpp>
#include <opencv2/imgproc.hpp>

#include <atomic>
#include <chrono>
#include <filesystem>
#include <mutex>
#include <string>
#include <thread>
#include <utility>
#include <vector>

namespace {

using namespace campcat::realtime;

class MockAdb final : public campcat::adb_api {
public:
    std::string wm_size_output = "Physical size: 1440x2560\n";
    mutable std::mutex mu;
    std::vector<std::pair<int, int>> taps;
    std::vector<std::tuple<int, int, int, int, int>> swipes;
    std::vector<int> keyevents;

    std::vector<std::string> list_devices(int) override { return {}; }
    void set_serial(const std::string &) override {}
    bool run(const std::vector<std::string> &_args, std::string *_stdout_out,
             std::string *, int) override {
        if (_args.size() >= 3 && _args[0] == "shell" && _args[1] == "wm" &&
            _args[2] == "size") {
            if (_stdout_out != nullptr) {
                *_stdout_out = wm_size_output;
            }
            return true;
        }
        return true;
    }
    bool connect_remote(std::string_view, int, std::string *,
                        std::string *) override {
        return true;
    }
    bool tap(int _x, int _y) override {
        std::lock_guard<std::mutex> lk(mu);
        taps.emplace_back(_x, _y);
        return true;
    }
    bool swipe(int _x1, int _y1, int _x2, int _y2, int _duration_ms) override {
        std::lock_guard<std::mutex> lk(mu);
        swipes.emplace_back(_x1, _y1, _x2, _y2, _duration_ms);
        return true;
    }
    bool keyevent(int _keycode) override {
        std::lock_guard<std::mutex> lk(mu);
        keyevents.push_back(_keycode);
        return true;
    }
    bool home_and_kill_all(int) override { return true; }
    bool screencap_bgr(cv::Mat *, int, std::string *) override { return false; }
    bool delay_after_action(std::chrono::milliseconds) const override {
        return true;
    }
};

cv::Mat make_synthetic_ui_frame(int _w = 640, int _h = 360) {
    cv::Mat img(_h, _w, CV_8UC3, cv::Scalar(20, 25, 35));
    // Draw two crisp high-contrast UI buttons.
    cv::rectangle(img, cv::Rect(80, 60, 120, 60), cv::Scalar(230, 230, 230),
                  cv::FILLED);
    cv::rectangle(img, cv::Rect(360, 200, 160, 70), cv::Scalar(60, 200, 120),
                  cv::FILLED);
    return img;
}

class FakeCaptureSource final : public screen_capture_source {
public:
    bool start(frame_queue &_queue, std::string *) override {
        m_queue = &_queue;
        m_running.store(true);
        return true;
    }
    void stop() override { m_running.store(false); }
    bool is_running() const override { return m_running.load(); }

    void push_test_frame(cv::Mat _bgr) {
        if (m_queue != nullptr) {
            captured_frame f;
            f.source_width = _bgr.cols;
            f.source_height = _bgr.rows;
            f.bgr = std::move(_bgr);
            m_queue->push(std::move(f));
        }
    }

private:
    frame_queue *m_queue = nullptr;
    std::atomic<bool> m_running{false};
};

class FakeDecisionEngine final : public decision_engine {
public:
    bool decide(const scene_state &_scene, const std::string &,
                action_command *_out, std::string *_err) override {
        if (_scene.elements.empty()) {
            *_out = action_command{};
            _out->type = action_type::noop;
            return true;
        }
        const std::string reply =
            R"(<think>selecting first ui button</think>```json
{"action":"tap_element","id":)" +
            std::to_string(_scene.elements.front().id) +
            R"(,"reason":"click first widget"}
```)";
        return llama_cpp_client::parse_action_reply(reply, _scene, _out, _err);
    }
};

TEST(RealtimeFrameQueue, BoundedDropOldestAndPopLatest) {
    frame_queue q(2);
    for (int i = 1; i <= 5; ++i) {
        captured_frame f;
        f.seq = static_cast<uint64_t>(i);
        ASSERT_TRUE(q.push(std::move(f)));
    }
    EXPECT_EQ(q.size(), 2u);
    EXPECT_EQ(q.total_pushed(), 5u);
    EXPECT_EQ(q.dropped_count(), 3u);

    captured_frame latest;
    ASSERT_TRUE(q.pop_latest(&latest, std::chrono::milliseconds(50)));
    EXPECT_EQ(latest.seq, 5u);
    EXPECT_EQ(q.size(), 0u);
    EXPECT_EQ(q.dropped_count(), 4u);

    q.close();
    captured_frame none;
    EXPECT_FALSE(q.wait_pop(&none, std::chrono::milliseconds(20)));
}

TEST(RealtimePerception, OpenCvExtractsElementsAndSkipsStaticFrames) {
    opencv_extractor_options opts;
    opts.min_motion_ratio = 0.01;
    opencv_extractor ext(opts);

    captured_frame f1;
    f1.seq = 1;
    f1.bgr = make_synthetic_ui_frame();

    scene_state s1;
    ASSERT_TRUE(ext.extract(f1, &s1));
    EXPECT_FALSE(s1.skipped_static);
    EXPECT_GE(s1.elements.size(), 2u);
    EXPECT_NE(s1.to_prompt_text().find("Frame #1"), std::string::npos);

    // Identical second frame should be skipped as static.
    captured_frame f2;
    f2.seq = 2;
    f2.bgr = f1.bgr.clone();
    scene_state s2;
    ASSERT_TRUE(ext.extract(f2, &s2));
    EXPECT_TRUE(s2.skipped_static);
    EXPECT_LT(s2.motion_ratio, 0.01);
}

TEST(RealtimePerception, NamesAPastedSpriteAndIgnoresADecoy) {
    namespace fs = std::filesystem;
    const fs::path dir =
        fs::temp_directory_path() / "campcat-sprite-scan-test";
    fs::remove_all(dir);
    fs::create_directories(dir);

    cv::Mat badge(48, 48, CV_8UC3, cv::Scalar(210, 206, 190));
    cv::rectangle(badge, cv::Rect(8, 18, 32, 12), cv::Scalar(20, 30, 40),
                  cv::FILLED);
    cv::rectangle(badge, cv::Rect(18, 8, 12, 32), cv::Scalar(20, 30, 40),
                  cv::FILLED);
    cv::circle(badge, cv::Point(36, 12), 6, cv::Scalar(30, 40, 220), cv::FILLED);
    const fs::path png = dir / "badge.png";
    ASSERT_TRUE(cv::imwrite(png.string(), badge));

    cv::Mat frame(220, 360, CV_8UC3, cv::Scalar(25, 28, 36));
    badge.copyTo(frame(cv::Rect(40, 40, badge.cols, badge.rows)));
    cv::rectangle(frame, cv::Rect(220, 120, 48, 48), cv::Scalar(40, 180, 40),
                  cv::FILLED);

    opencv_extractor_options opts;
    opts.min_motion_ratio = 0.0;
    opts.sprite_dir = dir.string();
    opencv_extractor ext(opts);

    captured_frame f;
    f.seq = 1;
    f.bgr = frame;
    scene_state scene;
    ASSERT_TRUE(ext.extract(f, &scene));

    const ui_element *hit = nullptr;
    for (const auto &el : scene.elements) {
        if (el.source != "sprite") {
            continue;
        }
        EXPECT_NE(el.label.find("badge"), std::string::npos) << el.label;
        const int cx = el.bbox.x + el.bbox.width / 2;
        const int cy = el.bbox.y + el.bbox.height / 2;
        EXPECT_NEAR(cx, 64, 16);
        EXPECT_NEAR(cy, 64, 16);
        EXPECT_GE(el.confidence, 0.84F);
        hit = &el;
    }
    EXPECT_NE(hit, nullptr) << scene.to_prompt_text();
    fs::remove_all(dir);
}

TEST(RealtimePerception, MissingSpriteDirStillExtracts) {
    opencv_extractor_options opts;
    opts.min_motion_ratio = 0.0;
    opts.sprite_dir = "/tmp/campcat-sprites-not-there";
    opencv_extractor ext(opts);
    captured_frame f;
    f.seq = 1;
    f.bgr = make_synthetic_ui_frame();
    scene_state scene;
    ASSERT_TRUE(ext.extract(f, &scene));
    EXPECT_GE(scene.elements.size(), 1u);
    for (const auto &el : scene.elements) {
        EXPECT_NE(el.source, "sprite");
    }
}

TEST(RealtimePerception, ParsesExternalYoloJsonResponse) {
    const std::string body = R"({
        "elements": [
            {"id": 7, "label": "start_button", "confidence": 0.95, "bbox": [100, 200, 200, 100], "source": "yolo"}
        ]
    })";
    scene_state scene;
    ASSERT_TRUE(external_vision_extractor::parse_response_json(body, 1000, 500,
                                                               &scene));
    ASSERT_EQ(scene.elements.size(), 1u);
    EXPECT_EQ(scene.elements[0].id, 7);
    EXPECT_EQ(scene.elements[0].label, "start_button");
    EXPECT_NEAR(scene.elements[0].norm_cx, 0.2, 1e-6);
    EXPECT_NEAR(scene.elements[0].norm_cy, 0.5, 1e-6);
}

TEST(RealtimeLlamaCppClient, ParsesThinkBlocksAndResolvesTapElement) {
    scene_state scene;
    scene.width = 1340;
    scene.height = 754;
    ui_element btn;
    btn.id = 3;
    btn.label = "confirm";
    btn.norm_cx = 0.75;
    btn.norm_cy = 0.25;
    scene.elements.push_back(btn);

    action_command cmd;
    std::string err;
    const std::string raw =
        "<think>Target is element 3.</think>\n"
        "```json\n{\"action\":\"tap_element\",\"id\":3,\"reason\":\"confirm\"}\n```";
    ASSERT_TRUE(llama_cpp_client::parse_action_reply(raw, scene, &cmd, &err))
        << err;
    EXPECT_EQ(cmd.type, action_type::tap);
    EXPECT_NEAR(cmd.x1, 0.75, 1e-6);
    EXPECT_NEAR(cmd.y1, 0.25, 1e-6);
    EXPECT_EQ(cmd.scene_width, 1340);
    EXPECT_EQ(cmd.scene_height, 754);

    // Unknown element id fails cleanly.
    EXPECT_FALSE(llama_cpp_client::parse_action_reply(
        R"({"action":"tap_element","id":99})", scene, &cmd, &err));
}

TEST(RealtimeAdbDispatcher, ReconcilesLandscapeOrientationAndDispatches) {
    MockAdb adb;
    adb_dispatcher_options opts;
    opts.min_action_gap_ms = 0;
    adb_dispatcher dispatcher(adb, opts);

    int w = 0, h = 0;
    ASSERT_TRUE(adb_dispatcher::parse_wm_size("Physical size: 1440x2560\n", &w, &h));
    EXPECT_EQ(w, 1440);
    EXPECT_EQ(h, 2560);

    // Scene is landscape (1340x754), device wm size is portrait (1440x2560):
    // X maps to [0..2559], Y maps to [0..1439].
    action_command tap_cmd;
    tap_cmd.type = action_type::tap;
    tap_cmd.x1 = 0.5;
    tap_cmd.y1 = 0.5;
    tap_cmd.scene_width = 1340;
    tap_cmd.scene_height = 754;
    ASSERT_TRUE(dispatcher.execute_now(tap_cmd));

    ASSERT_EQ(adb.taps.size(), 1u);
    EXPECT_NEAR(adb.taps[0].first, 1280, 1);
    EXPECT_NEAR(adb.taps[0].second, 720, 1);
}

TEST(RealtimePipeline, EndToEndFourStageFlow) {
    MockAdb adb;
    auto capture = std::make_unique<FakeCaptureSource>();
    FakeCaptureSource *capture_ptr = capture.get();

    opencv_extractor_options ext_opts;
    ext_opts.min_motion_ratio = 0.0;
    auto extractor = std::make_unique<opencv_extractor>(ext_opts);
    auto decision = std::make_unique<FakeDecisionEngine>();

    pipeline_options popts;
    popts.min_decision_interval_ms = 0;
    popts.queue_poll_timeout_ms = 20;
    popts.dispatch_opts.min_action_gap_ms = 0;
    popts.goal = "Click the first button";

    realtime_pipeline pipeline(std::move(capture), std::move(extractor),
                               std::move(decision), adb, popts);
    std::string err;
    ASSERT_TRUE(pipeline.start(&err)) << err;

    capture_ptr->push_test_frame(make_synthetic_ui_frame());

    // Wait up to 1s for the async pipeline to dispatch at least one tap.
    for (int i = 0; i < 50; ++i) {
        if (pipeline.stats().actions_dispatched >= 1) {
            break;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(20));
    }

    pipeline.stop();
    const auto st = pipeline.stats();
    EXPECT_GE(st.frames_captured, 1u);
    EXPECT_GE(st.frames_processed, 1u);
    EXPECT_GE(st.llm_calls, 1u);
    EXPECT_GE(st.actions_dispatched, 1u);
    EXPECT_EQ(st.llm_errors, 0u);
    EXPECT_EQ(st.actions_failed, 0u);
    EXPECT_GE(adb.taps.size(), 1u);
}

} // namespace
