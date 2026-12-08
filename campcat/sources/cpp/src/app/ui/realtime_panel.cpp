#include "app/ui/realtime_panel.h"

#include "app/ui/buttons.h"
#include "app/ui/fonts.h"
#include "app/ui/gl_texture.h"
#include "app/ui/icons.h"
#include "app/ui/theme.h"
#include "app/ui/widgets.h"
#include "core/adb_client.h"
#include "core/mumu_launcher.h"
#include "core/realtime/adb_dispatcher.h"
#include "core/realtime/llama_cpp_client.h"
#include "core/realtime/perception.h"
#include "core/realtime/realtime_pipeline.h"
#include "core/realtime/screen_capture_source.h"

#include <imgui.h>
#include <misc/cpp/imgui_stdlib.h>
#include <opencv2/imgproc.hpp>

#include <algorithm>
#include <atomic>
#include <cstdio>
#include <deque>
#include <filesystem>
#include <memory>
#include <mutex>
#include <string>
#include <thread>

namespace {

using namespace campcat::realtime;

struct preview_snapshot {
    uint64_t seq = 0;
    cv::Mat annotated_bgr;
    std::string prompt_text;
    int element_count = 0;
    double motion_ratio = 0.0;
};

class preview_tap_extractor final : public frame_extractor {
public:
    preview_tap_extractor(std::unique_ptr<frame_extractor> _inner,
                          std::mutex &_mu, preview_snapshot &_snap)
        : m_inner(std::move(_inner)), m_mu(_mu), m_snap(_snap) {}

    bool extract(const captured_frame &_frame, scene_state *_out,
                 std::string *_error_out) override {
        const bool ok = m_inner->extract(_frame, _out, _error_out);
        if (!ok || _out == nullptr || _frame.bgr.empty()) {
            return ok;
        }
        if (!_out->skipped_static) {
            m_last_elements = _out->elements;
        }
        const auto &boxes =
            _out->skipped_static ? m_last_elements : _out->elements;
        cv::Mat vis = _frame.bgr.clone();
        for (const auto &el : boxes) {
            cv::Scalar col(240, 180, 60);
            if (el.source == "yolo") {
                col = cv::Scalar(80, 230, 120);
            } else if (el.source == "sprite") {
                col = cv::Scalar(40, 140, 255);
            }
            cv::rectangle(vis, el.bbox, col, 2);
            const std::string tag =
                "[" + std::to_string(el.id) + "] " + el.label;
            int baseline = 0;
            const cv::Size ts =
                cv::getTextSize(tag, cv::FONT_HERSHEY_SIMPLEX, 0.55, 1, &baseline);
            const int rx = std::clamp(el.bbox.x, 0, std::max(0, vis.cols - ts.width - 6));
            const int ry = std::max(ts.height + 6, el.bbox.y);
            cv::rectangle(vis,
                          cv::Rect(rx, ry - ts.height - 6, ts.width + 6,
                                   ts.height + baseline + 6),
                          col, cv::FILLED);
            cv::putText(vis, tag, cv::Point(rx + 3, ry - 4),
                        cv::FONT_HERSHEY_SIMPLEX, 0.55, cv::Scalar(15, 18, 24),
                        1, cv::LINE_AA);
        }
        std::lock_guard<std::mutex> lk(m_mu);
        m_snap.seq = _out->frame_seq;
        m_snap.annotated_bgr = std::move(vis);
        m_snap.element_count = static_cast<int>(boxes.size());
        m_snap.motion_ratio = _out->motion_ratio;
        if (!_out->skipped_static) {
            m_snap.prompt_text = _out->to_prompt_text();
        }
        return true;
    }

private:
    std::unique_ptr<frame_extractor> m_inner;
    std::mutex &m_mu;
    preview_snapshot &m_snap;
    std::vector<ui_element> m_last_elements;
};

class noop_decision_engine final : public decision_engine {
public:
    bool decide(const scene_state &, const std::string &, action_command *_out,
                std::string *) override {
        if (_out != nullptr) {
            *_out = action_command{};
            _out->type = action_type::noop;
        }
        return true;
    }
};

struct realtime_ui_state {
    // Mode: 0 = Preview + Extract only, 1 = Full 4-stage loop (+ llama.cpp + ADB)
    int mode = 0;
    // Extractor: 0 = OpenCV, 1 = YOLO/PyTorch HTTP (with OpenCV fallback)
    int extractor_kind = 0;

    // Stage 1: ScreenCaptureKit
    std::string window_title = "我的安卓";
    std::string app_name = "MuMu";
    int target_fps = 30;
    int titlebar_crop_px = 76;

    // Stage 2: Perception
    std::string yolo_url = "http://127.0.0.1:8090";
    float min_motion_ratio = 0.002F;

    // Stage 3: llama.cpp
    std::string llama_url = "http://127.0.0.1:8080";
    std::string llama_model = "local-model";
    std::string goal = "点击屏幕上的目标图标";
    int decision_interval_ms = 500;

    // Stage 4: ADB
    int min_action_gap_ms = 200;

    // Runtime
    std::unique_ptr<campcat::adb_client> adb;
    std::unique_ptr<realtime_pipeline> pipeline;
    std::string last_error;

    std::mutex preview_mu;
    preview_snapshot latest_preview;
    uint64_t uploaded_seq = 0;
    GLuint preview_tex = 0;
    int preview_w = 0;
    int preview_h = 0;

    std::mutex log_mu;
    std::deque<std::string> logs;

    // The launch blocks for the whole boot, so it runs off the UI thread.
    // `launch_finished` is set only after the note is stored, which is what
    // makes joining it on the next frame safe.
    std::thread launch_thread;
    std::atomic<bool> launch_finished{false};
    std::mutex launch_mu;
    std::string launch_note;

    void append_log(const std::string &_line) {
        std::lock_guard<std::mutex> lk(log_mu);
        logs.push_back(_line);
        while (logs.size() > 60) {
            logs.pop_front();
        }
    }
};

realtime_ui_state &ui_state() {
    static realtime_ui_state s;
    return s;
}

std::string sprite_scan_dir() {
    namespace fs = std::filesystem;
    const fs::path rel{"reversed_ui_resources/ui_sprites"};
    std::error_code ec;
    fs::path cur = fs::current_path(ec);
    for (int i = 0; i < 5 && !ec; ++i) {
        if (fs::is_directory(cur / rel, ec)) {
            return (cur / rel).string();
        }
        const fs::path parent = cur.parent_path();
        if (parent.empty() || parent == cur) {
            break;
        }
        cur = parent;
    }
    return {};
}

void start_pipeline(realtime_ui_state &_u, const campcat::app_config &_cfg) {
    _u.last_error.clear();
    if (_u.pipeline) {
        _u.pipeline->stop();
        _u.pipeline.reset();
    }

    std::string serial = _cfg.adb.serial;
    if (serial.empty()) {
        serial = campcat::mumu_adb_address(_cfg.mumu.tool_path,
                                           _cfg.mumu.device_index);
    }
    _u.adb = std::make_unique<campcat::adb_client>(_cfg.adb.path, serial);

    screen_capture_options sck_opts;
    sck_opts.window_title_substring = _u.window_title;
    sck_opts.app_name_substring = _u.app_name;
    sck_opts.target_fps = std::clamp(_u.target_fps, 1, 60);
    sck_opts.titlebar_crop_px = std::max(0, _u.titlebar_crop_px);
    auto capture = make_sck_capture_source(sck_opts);

    opencv_extractor_options cv_opts;
    cv_opts.min_motion_ratio = static_cast<double>(_u.min_motion_ratio);
    cv_opts.sprite_dir = sprite_scan_dir();
    if (!cv_opts.sprite_dir.empty()) {
        _u.append_log("sprite scan: " + cv_opts.sprite_dir);
    }
    std::unique_ptr<frame_extractor> inner_ext;
    if (_u.extractor_kind == 1) {
        external_vision_options ext_opts;
        ext_opts.base_url = _u.yolo_url;
        ext_opts.fallback_to_opencv = true;
        inner_ext = std::make_unique<external_vision_extractor>(ext_opts, cv_opts);
    } else {
        inner_ext = std::make_unique<opencv_extractor>(cv_opts);
    }
    auto extractor = std::make_unique<preview_tap_extractor>(
        std::move(inner_ext), _u.preview_mu, _u.latest_preview);

    std::unique_ptr<decision_engine> decision;
    if (_u.mode == 1) {
        llama_cpp_config lcfg;
        lcfg.base_url = _u.llama_url;
        lcfg.model = _u.llama_model;
        decision = std::make_unique<llama_cpp_client>(std::move(lcfg));
    } else {
        decision = std::make_unique<noop_decision_engine>();
    }

    pipeline_options popts;
    popts.frame_queue_capacity = 4;
    popts.min_decision_interval_ms = std::max(0, _u.decision_interval_ms);
    popts.goal = _u.goal;
    popts.dispatch_opts.min_action_gap_ms = std::max(0, _u.min_action_gap_ms);

    _u.pipeline = std::make_unique<realtime_pipeline>(
        std::move(capture), std::move(extractor), std::move(decision), *_u.adb,
        std::move(popts),
        [&_u](const std::string &msg) { _u.append_log(msg); });

    std::string err;
    if (!_u.pipeline->start(&err)) {
        _u.last_error = err;
        _u.append_log("start failed: " + err);
        _u.pipeline.reset();
    } else {
        _u.append_log(_u.mode == 1
                          ? "started: ScreenCaptureKit -> Extract -> llama.cpp -> ADB"
                          : "started: ScreenCaptureKit -> Extract (preview only)");
    }
}

void stop_pipeline(realtime_ui_state &_u) {
    if (_u.pipeline) {
        _u.pipeline->stop();
        _u.pipeline.reset();
    }
}

void reap_launch(realtime_ui_state &_u) {
    if (!_u.launch_thread.joinable() || !_u.launch_finished.load()) {
        return;
    }
    _u.launch_thread.join();
    _u.launch_finished.store(false);
    std::string note;
    {
        std::lock_guard<std::mutex> lk(_u.launch_mu);
        note = std::move(_u.launch_note);
        _u.launch_note.clear();
    }
    if (!note.empty()) {
        _u.last_error = std::move(note);
    }
}

void request_launch(realtime_ui_state &_u, campcat::shell_state &_st) {
    reap_launch(_u);
    if (_u.launch_thread.joinable()) {
        return;
    }
    _u.last_error.clear();
    _u.append_log("launching emulator");
    _u.launch_finished.store(false);
    _u.launch_thread = std::thread([&_u, &_st] {
        const campcat::mumu_status status = _st.start_mumu_blocking();
        const bool ok = status.state == campcat::mumu_state::running;
        const std::string detail =
            status.message.empty() ? std::string(ok ? "ready" : "failed")
                                   : status.message;
        _u.append_log(ok ? "emulator ready: " + detail
                         : "launch failed: " + detail);
        if (!ok) {
            std::lock_guard<std::mutex> lk(_u.launch_mu);
            _u.launch_note = detail;
        }
        _u.launch_finished.store(true);
    });
}

} // namespace

campcat::activity_status realtime_panel_activity() {
    auto &u = ui_state();
    if (u.pipeline && u.pipeline->is_running()) {
        return {campcat::activity_level::busy,
                u.mode == 1 ? "RealTime loop" : "Previewing"};
    }
    return {campcat::activity_level::idle, "Idle"};
}

void realtime_panel_shutdown() {
    auto &u = ui_state();
    stop_pipeline(u);
    // Join even mid-boot: shutdown closes the instance this launch started,
    // and that has to happen after the launch has recorded it.
    if (u.launch_thread.joinable()) {
        u.launch_thread.join();
    }
    campcat::app::delete_tex(&u.preview_tex, &u.preview_w, &u.preview_h);
}

void realtime_panel_draw(campcat::shell_state &_st,
                         const campcat::app_config &_cfg) {
    namespace theme = campcat::app::theme;
    namespace icon = campcat::app::icon;
    auto &u = ui_state();
    reap_launch(u);
    const bool running = u.pipeline && u.pipeline->is_running();
    const bool launching = u.launch_thread.joinable();

    // Upload newest annotated frame to OpenGL texture on the UI thread.
    std::string prompt_text;
    int elem_count = 0;
    double motion_ratio = 0.0;
    {
        std::lock_guard<std::mutex> lk(u.preview_mu);
        prompt_text = u.latest_preview.prompt_text;
        elem_count = u.latest_preview.element_count;
        motion_ratio = u.latest_preview.motion_ratio;
        if (!u.latest_preview.annotated_bgr.empty() &&
            u.latest_preview.seq != u.uploaded_seq) {
            campcat::app::delete_tex(&u.preview_tex, &u.preview_w, &u.preview_h);
            u.preview_tex = campcat::app::upload_bgr(
                u.latest_preview.annotated_bgr, &u.preview_w, &u.preview_h,
                false);
            u.uploaded_seq = u.latest_preview.seq;
        }
    }

    const campcat::activity_status st = realtime_panel_activity();
    if (campcat::app::card_begin(
            "rt_control", "RealTime Pipeline",
            {.hint = "ScreenCaptureKit -> Queue -> OpenCV/YOLO -> llama.cpp -> ADB",
             .glyph = icon::k_camera,
             .collapsible = false,
             .status = &st})) {
        static const char *const k_modes[] = {"Preview + Extract",
                                              "Full Loop (llama.cpp + ADB)"};
        ImGui::BeginDisabled(running);
        campcat::app::segmented("##rt_mode", k_modes, 2, &u.mode);
        ImGui::EndDisabled();

        ImGui::SameLine(0.0F, 12.0F);
        if (!running) {
            ImGui::BeginDisabled(launching);
            const std::string launch_lbl =
                std::string(icon::k_device) +
                (launching ? "  Launching" : "  Launch");
            if (campcat::app::button(launch_lbl.c_str())) {
                request_launch(u, _st);
            }
            ImGui::SameLine(0.0F, 8.0F);
            const std::string lbl = std::string(icon::k_play) + "  Start";
            if (campcat::app::button(lbl.c_str(), ImVec2(),
                                     campcat::app::button_kind::primary)) {
                start_pipeline(u, _cfg);
            }
            ImGui::EndDisabled();
        } else {
            const std::string lbl = std::string(icon::k_stop) + "  Stop";
            if (campcat::app::button(lbl.c_str(), ImVec2(),
                                     campcat::app::button_kind::danger)) {
                stop_pipeline(u);
            }
        }

        ImGui::Spacing();
        campcat::app::form_label("Goal", 70.0F);
        ImGui::SetNextItemWidth(-1.0F);
        if (ImGui::InputText("##rt_goal", &u.goal) && running) {
            u.pipeline->set_goal(u.goal);
        }

        if (!u.last_error.empty()) {
            ImGui::Spacing();
            ImGui::TextColored(theme::k_danger, "Error: %s",
                               u.last_error.c_str());
        }

        if (u.pipeline) {
            const auto s = u.pipeline->stats();
            ImGui::Spacing();
            ImGui::TextColored(
                theme::k_text_2,
                "Captured: %llu  |  Dropped: %llu  |  Processed: %llu  |  "
                "Static skipped: %llu  |  Extract: %.1f ms  |  LLM: %llu (%.0f ms)  |  ADB: %llu",
                static_cast<unsigned long long>(s.frames_captured),
                static_cast<unsigned long long>(s.frames_dropped),
                static_cast<unsigned long long>(s.frames_processed),
                static_cast<unsigned long long>(s.frames_skipped_static),
                s.last_extract_ms,
                static_cast<unsigned long long>(s.llm_calls), s.last_llm_ms,
                static_cast<unsigned long long>(s.actions_dispatched));
        }
    }
    campcat::app::card_end();

    ImGui::Spacing();

    // Split live preview (left) and structured scene + log (right).
    if (ImGui::BeginTable("rt_split", 2,
                          ImGuiTableFlags_Resizable |
                              ImGuiTableFlags_SizingStretchProp)) {
        ImGui::TableSetupColumn("preview", ImGuiTableColumnFlags_WidthStretch,
                                1.35F);
        ImGui::TableSetupColumn("structured", ImGuiTableColumnFlags_WidthStretch,
                                1.0F);
        ImGui::TableNextRow();

        ImGui::TableSetColumnIndex(0);
        if (campcat::app::card_begin(
                "rt_preview", "Live Capture & Detection",
                {.collapsible = false})) {
            if (u.preview_tex != 0 && u.preview_w > 0 && u.preview_h > 0) {
                const float avail_w = ImGui::GetContentRegionAvail().x;
                const float max_h = 360.0F;
                float draw_w = avail_w;
                float draw_h =
                    draw_w * static_cast<float>(u.preview_h) / u.preview_w;
                if (draw_h > max_h) {
                    draw_h = max_h;
                    draw_w = draw_h * static_cast<float>(u.preview_w) /
                             u.preview_h;
                }
                ImGui::Image(static_cast<ImTextureID>(u.preview_tex),
                             ImVec2(draw_w, draw_h));
                ImGui::TextColored(theme::k_text_2,
                                   "Frame %dx%d  |  Elements: %d  |  Motion: %.4f",
                                   u.preview_w, u.preview_h, elem_count,
                                   motion_ratio);
            } else {
                ImGui::Dummy(ImVec2(0.0F, 90.0F));
                ImGui::TextColored(
                    theme::k_text_2,
                    "Launch opens MuMu. Start captures its window.");
                ImGui::Dummy(ImVec2(0.0F, 90.0F));
            }
        }
        campcat::app::card_end();

        ImGui::TableSetColumnIndex(1);
        if (campcat::app::card_begin("rt_scene", "Structured Scene (to llama.cpp)",
                                     {.collapsible = false})) {
            ImGui::BeginChild("##rt_scene_text", ImVec2(0.0F, 210.0F), true);
            ImGui::PushFont(campcat::app::fonts_get(campcat::app::font_role::mono));
            if (prompt_text.empty()) {
                ImGui::TextColored(theme::k_text_2, "(waiting for frames...)");
            } else {
                ImGui::TextUnformatted(prompt_text.c_str());
            }
            ImGui::PopFont();
            ImGui::EndChild();

            ImGui::Spacing();
            ImGui::TextColored(theme::k_text_2, "Pipeline Events");
            ImGui::BeginChild("##rt_events", ImVec2(0.0F, 130.0F), true);
            ImGui::PushFont(campcat::app::fonts_get(campcat::app::font_role::mono));
            {
                std::lock_guard<std::mutex> lk(u.log_mu);
                for (const auto &line : u.logs) {
                    ImGui::TextUnformatted(line.c_str());
                }
            }
            ImGui::PopFont();
            ImGui::EndChild();
        }
        campcat::app::card_end();

        ImGui::EndTable();
    }

    ImGui::Spacing();

    if (campcat::app::card_begin("rt_cfg", "Pipeline Settings",
                                 {.hint = "Editable while stopped"})) {
        ImGui::BeginDisabled(running);

        campcat::app::form_label("Window Title", 140.0F);
        ImGui::SetNextItemWidth(220.0F);
        ImGui::InputText("##rt_win", &u.window_title);
        ImGui::SameLine(0.0F, 16.0F);
        campcat::app::form_label("App Name", 80.0F);
        ImGui::SetNextItemWidth(160.0F);
        ImGui::InputText("##rt_app", &u.app_name);

        campcat::app::form_label("Target FPS", 140.0F);
        ImGui::SetNextItemWidth(120.0F);
        ImGui::InputInt("##rt_fps", &u.target_fps);
        ImGui::SameLine(0.0F, 16.0F);
        campcat::app::form_label("Titlebar Crop (px)", 130.0F);
        ImGui::SetNextItemWidth(120.0F);
        ImGui::InputInt("##rt_crop", &u.titlebar_crop_px);

        static const char *const k_extractors[] = {"OpenCV (built-in)",
                                                   "YOLO / PyTorch HTTP"};
        campcat::app::form_label("Extractor", 140.0F);
        campcat::app::segmented("##rt_ext", k_extractors, 2, &u.extractor_kind);

        if (u.extractor_kind == 1) {
            campcat::app::form_label("YOLO Server URL", 140.0F);
            ImGui::SetNextItemWidth(260.0F);
            ImGui::InputText("##rt_yolo_url", &u.yolo_url);
        }

        campcat::app::form_label("llama.cpp URL", 140.0F);
        ImGui::SetNextItemWidth(260.0F);
        ImGui::InputText("##rt_llama_url", &u.llama_url);
        ImGui::SameLine(0.0F, 16.0F);
        campcat::app::form_label("Model", 60.0F);
        ImGui::SetNextItemWidth(160.0F);
        ImGui::InputText("##rt_llama_model", &u.llama_model);

        campcat::app::form_label("Decision Gap (ms)", 140.0F);
        ImGui::SetNextItemWidth(120.0F);
        ImGui::InputInt("##rt_dec_gap", &u.decision_interval_ms);
        ImGui::SameLine(0.0F, 16.0F);
        campcat::app::form_label("ADB Gap (ms)", 100.0F);
        ImGui::SetNextItemWidth(120.0F);
        ImGui::InputInt("##rt_adb_gap", &u.min_action_gap_ms);

        ImGui::EndDisabled();
    }
    campcat::app::card_end();
}
