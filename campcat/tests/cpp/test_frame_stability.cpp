#include <core/adb_client.h>
#include <core/app_config.h>
#include <core/frame_stability.h>
#include <core/llm/llm_tools.h>

#include <opencv2/core.hpp>
#include <opencv2/imgcodecs.hpp>
#include <opencv2/imgproc.hpp>

#include <gtest/gtest.h>

#include <string>
#include <vector>

namespace {

cv::Mat solid_screen(int _w = 320, int _h = 240,
                     cv::Scalar _bgr = cv::Scalar(35, 40, 45)) {
    cv::Mat img(_h, _w, CV_8UC3, _bgr);
    // Draw a static top header bar so the baseline screen has real edges.
    cv::rectangle(img, cv::Rect(0, 0, _w, 24), cv::Scalar(60, 65, 75),
                  cv::FILLED);
    return img;
}

std::string encode_png(const cv::Mat &_bgr) {
    std::vector<unsigned char> buf;
    cv::imencode(".png", _bgr, buf);
    return std::string(buf.begin(), buf.end());
}

class SequenceSettleAdb final : public campcat::adb_api {
public:
    explicit SequenceSettleAdb(std::vector<cv::Mat> _frames)
        : m_frames(std::move(_frames)) {}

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
    bool tap(int, int) override { return true; }
    bool swipe(int, int, int, int, int) override { return false; }
    bool keyevent(int) override { return false; }
    bool home_and_kill_all(int) override { return false; }
    bool screencap_bgr(cv::Mat *_out, int, std::string *) override {
        if (m_frames.empty()) {
            return false;
        }
        const std::size_t idx =
            std::min(m_next++, m_frames.size() - 1);
        *_out = m_frames[idx].clone();
        return true;
    }
    bool delay_after_action(std::chrono::milliseconds) const override {
        return true;
    }

private:
    std::vector<cv::Mat> m_frames;
    std::size_t m_next = 0;
};

TEST(FrameStability, IdenticalFramesReportUnchanged) {
    const cv::Mat a = solid_screen();
    const campcat::frame_diff_summary diff = campcat::compare_frames(a, a.clone());
    EXPECT_EQ(diff.kind, campcat::frame_change_kind::unchanged);
    EXPECT_DOUBLE_EQ(diff.changed_ratio, 0.0);
    EXPECT_DOUBLE_EQ(diff.motion_score, 0.0);
    EXPECT_TRUE(diff.changed_bbox.empty());
    EXPECT_NE(campcat::visual_diff_note(diff).find("unchanged"),
              std::string::npos);
}

TEST(FrameStability, LocalizedButtonChangeExtractsBoundingBox) {
    const cv::Mat before = solid_screen(320, 240);
    cv::Mat after = before.clone();
    const cv::Rect button(120, 140, 80, 36);
    cv::rectangle(after, button, cv::Scalar(40, 200, 250), cv::FILLED);
    cv::rectangle(after, button, cv::Scalar(255, 255, 255), 2);

    const campcat::frame_diff_summary diff = campcat::compare_frames(before, after);
    EXPECT_EQ(diff.kind, campcat::frame_change_kind::localized_change);
    EXPECT_GT(diff.changed_ratio, 0.01);
    EXPECT_LT(diff.changed_ratio, 0.15);
    ASSERT_FALSE(diff.changed_bbox.empty());
    // The extracted ROI should tightly cover the changed button within a small
    // morphological tolerance.
    EXPECT_NEAR(diff.changed_bbox.x, button.x, 12);
    EXPECT_NEAR(diff.changed_bbox.y, button.y, 12);
    EXPECT_NEAR(diff.changed_bbox.width, button.width, 20);
    EXPECT_NEAR(diff.changed_bbox.height, button.height, 20);

    const std::string note = campcat::visual_diff_note(diff);
    EXPECT_NE(note.find("localized_change at box"), std::string::npos) << note;
}

TEST(FrameStability, FullPageSwitchClassifiesAsSceneTransition) {
    const cv::Mat before = solid_screen(320, 240);
    cv::Mat after(240, 320, CV_8UC3, cv::Scalar(210, 220, 235));
    for (int y = 20; y < 220; y += 30) {
        cv::line(after, cv::Point(10, y), cv::Point(310, y),
                 cv::Scalar(50, 80, 140), 3);
    }

    const campcat::frame_diff_summary diff = campcat::compare_frames(before, after);
    EXPECT_EQ(diff.kind, campcat::frame_change_kind::scene_transition);
    EXPECT_GT(diff.changed_ratio, 0.50);
    EXPECT_NE(campcat::visual_diff_note(diff).find("scene_transition"),
              std::string::npos);
}

TEST(FrameStability, WaitForVisualSettleConvergesAfterAnimationFrames) {
    const cv::Mat f0 = solid_screen(320, 240);
    cv::Mat f1 = f0.clone();
    cv::rectangle(f1, cv::Rect(80, 80, 60, 40), cv::Scalar(180, 180, 180),
                  cv::FILLED);
    cv::Mat f2 = f0.clone();
    cv::rectangle(f2, cv::Rect(60, 60, 160, 100), cv::Scalar(240, 240, 240),
                  cv::FILLED);
    // f3 is identical to f2: animation has finished settling on f2/f3.
    const cv::Mat f3 = f2.clone();

    SequenceSettleAdb adb({f1, f2, f3});
    campcat::visual_settle_options opts;
    opts.initial_delay_ms = 0;
    opts.poll_interval_ms = 0;
    opts.max_wait_ms = 500;

    const campcat::visual_settle_result res =
        campcat::wait_for_visual_settle(adb, f0, opts);
    EXPECT_TRUE(res.settled);
    EXPECT_EQ(res.frames_sampled, 3);
    EXPECT_EQ(res.net_diff.kind, campcat::frame_change_kind::localized_change);
    EXPECT_FALSE(res.net_diff.changed_bbox.empty());
}

TEST(FrameStability, TapToolAppendsSettleTelemetryWhenEnabled) {
    campcat::llm::forget_frames();
    const cv::Mat f0 = solid_screen(100, 80);
    cv::Mat f1 = f0.clone();
    cv::rectangle(f1, cv::Rect(20, 20, 40, 25), cv::Scalar(20, 220, 240),
                  cv::FILLED);
    SequenceSettleAdb adb({f1, f1.clone()});

    campcat::app_config cfg = campcat::app_config::defaults();
    cfg.input.settle_after_tap = true;
    cfg.input.tap_delay_ms = 0;
    cfg.input.settle_timeout_ms = 200;

    campcat::llm::tool_context ctx;
    ctx.adb = &adb;
    ctx.cfg = &cfg;
    ctx.screen = campcat::llm::screen_state{100, 80, encode_png(f0)};
    campcat::llm::set_context(ctx);

    const campcat::llm::tool_reply reply = campcat::llm::dispatch(
        "tap", R"({"region":{"x":20,"y":20,"w":40,"h":25}})");
    campcat::llm::set_context({});
    campcat::llm::forget_frames();

    ASSERT_TRUE(reply.ok) << reply.error;
    EXPECT_NE(reply.text.find("tapped 40,32"), std::string::npos) << reply.text;
    EXPECT_NE(reply.text.find("settled in"), std::string::npos) << reply.text;
    EXPECT_NE(reply.text.find("localized_change at box"), std::string::npos)
        << reply.text;
}

} // namespace
