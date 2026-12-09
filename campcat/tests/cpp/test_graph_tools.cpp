// The graph tools at the seat the model sits in: what `read_graph` and
// `list_scripts` say about a graph made of bundles, and what the rename and
// delete tools refuse. The graph module's own half is in `test_ccat_graph.cpp`.

#include <core/adb_client.h>
#include <core/app_config.h>
#include <core/llm/llm_tools.h>
#include <core/script/bundle_runtime.h>

#include <opencv2/core.hpp>
#include <opencv2/imgcodecs.hpp>
#include <opencv2/imgproc.hpp>

#include <gtest/gtest.h>

#include <filesystem>
#include <fstream>
#include <iterator>
#include <string>
#include <vector>

TEST(WriteScope, RefusesUnrelatedExistingBundleBeforeMutation) {
    const auto root = std::filesystem::temp_directory_path() / "campcat_write_scope";
    std::filesystem::remove_all(root);
    std::filesystem::create_directories(root / "other.entry");
    { std::ofstream f(root / "other.entry/main.ccat"); f << "log(\"old\")\n"; }
    campcat::llm::tool_context ctx;
    ctx.script_dir = root;
    campcat::llm::set_context(ctx);
    const auto result = campcat::llm::dispatch("delete_script", R"({"name":"other.entry"})",
                                              std::vector<std::string>{"g.city"});
    EXPECT_FALSE(result.ok);
    EXPECT_EQ(result.error_code, "write_scope_denied");
    EXPECT_TRUE(std::filesystem::exists(root / "other.entry/main.ccat"));
    campcat::llm::set_context({});
    std::filesystem::remove_all(root);
}

TEST(WriteScope, RenameCannotRewriteUnrelatedReferrers) {
    const auto root = std::filesystem::temp_directory_path() / "campcat_rename_scope";
    std::filesystem::remove_all(root);
    for (auto name : {"old", "ref"}) std::filesystem::create_directories(root / name);
    { std::ofstream f(root / "old/main.ccat"); f << "log(\"old\")\n"; }
    { std::ofstream f(root / "ref/main.ccat"); f << "run(\"../old/main.ccat\")\n"; }
    campcat::llm::tool_context ctx; ctx.script_dir = root;
    campcat::llm::set_context(ctx);
    const auto result = campcat::llm::dispatch("rename_script",
        R"({"name":"old","new_name":"renamed"})", std::vector<std::string>{"old"});
    EXPECT_FALSE(result.ok);
    EXPECT_EQ(result.error_code, "write_scope_denied");
    EXPECT_TRUE(std::filesystem::exists(root / "old/main.ccat"));
    EXPECT_FALSE(std::filesystem::exists(root / "renamed/main.ccat"));
    campcat::llm::set_context({}); std::filesystem::remove_all(root);
}

namespace {

constexpr int kScreenW = 100;
constexpr int kScreenH = 80;

/// Where each anchor's mark sits on the screen, in pixels.
const cv::Rect kDisc(38, 28, 24, 24);
const cv::Rect kSquare(4, 4, 16, 16);

std::filesystem::path scratch(const std::string &_name) {
    const std::filesystem::path dir =
        std::filesystem::temp_directory_path() / "campcat_graph_tools" / _name;
    std::filesystem::remove_all(dir);
    std::filesystem::create_directories(dir);
    return dir;
}

void write_file(const std::filesystem::path &_path, const std::string &_text) {
    std::filesystem::create_directories(_path.parent_path());
    std::ofstream out(_path);
    out << _text;
}

/// Deterministic noise: a template with no variance in it (a patch of one flat
/// colour) is degenerate, so both marks carry texture.
cv::Mat tex(unsigned _seed) {
    cv::Mat m(kSquare.height, kSquare.width, CV_8UC3);
    cv::RNG rng(_seed);
    rng.fill(m, cv::RNG::UNIFORM, 0, 256);
    return m;
}

/// A grey screen with a disc and a textured patch far apart, so a crop around
/// one of them cannot hold the other.
cv::Mat screen() {
    cv::Mat img(kScreenH, kScreenW, CV_8UC3, cv::Scalar(40, 40, 40));
    cv::circle(img, cv::Point(50, 40), 10, cv::Scalar(230, 230, 230),
               cv::FILLED);
    tex(7).copyTo(img(kSquare));
    return img;
}

void save_png(const std::filesystem::path &_path, const cv::Mat &_img) {
    std::filesystem::create_directories(_path.parent_path());
    cv::imwrite(_path.string(), _img);
}

std::string read_file(const std::filesystem::path &_path) {
    std::ifstream in(_path, std::ios::binary);
    return std::string{std::istreambuf_iterator<char>(in),
                       std::istreambuf_iterator<char>()};
}

/// A fake device with optional frames and no input side effects.
class NoAdb final : public campcat::adb_api {
public:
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
    bool tap(int, int) override {
        ++tap_attempts;
        return false;
    }
    bool swipe(int, int, int, int, int) override { return false; }
    bool keyevent(int) override { return false; }
    bool home_and_kill_all(int) override { return false; }
    bool screencap_bgr(cv::Mat *_out, int, std::string *) override {
        ++capture_attempts;
        *_out = frame;
        return !frame.empty();
    }
    bool delay_after_action(std::chrono::milliseconds) const override {
        return true;
    }

    int tap_attempts = 0;
    int capture_attempts = 0;
    cv::Mat frame;
};

/// Graph `g`: anchors entry (the disc) and a (the square), the edge between
/// them, and a plain task bundle.
class GraphTools : public ::testing::Test {
protected:
    void SetUp() override {
        m_dir = scratch(::testing::UnitTest::GetInstance()
                            ->current_test_info()
                            ->name());
        m_frame = screen();
        anchor("entry", m_frame(kDisc), "desktop\nicons vary");
        anchor("a", m_frame(kSquare), "main city");
        write_file(m_dir / "g.entry-a" / "main.ccat", "tap(\"icon.png\")\n");
        write_file(m_dir / "g.task" / "main.ccat", "// a task\nlog(\"t\")\n");
        m_cfg.config_home = m_dir.string();
        show(m_frame);
    }

    /// Make `_frame` the session's latest screenshot.
    void show(const cv::Mat &_frame) {
        std::vector<unsigned char> png;
        cv::imencode(".png", _frame, png);
        campcat::llm::tool_context ctx;
        ctx.screen.w = _frame.cols;
        ctx.screen.h = _frame.rows;
        ctx.screen.png.assign(png.begin(), png.end());
        // No `needs_approval`: these cases are about what the tools do, and a
        // context without one gates nothing.
        ctx.script_dir = m_dir;
        ctx.adb = &m_adb;
        ctx.cfg = &m_cfg;
        campcat::llm::set_context(ctx);
    }

    /// A grey screen holding only `_mark` at `_at`.
    static cv::Mat only(const cv::Mat &_mark, const cv::Rect &_at) {
        cv::Mat img(kScreenH, kScreenW, CV_8UC3, cv::Scalar(40, 40, 40));
        _mark.copyTo(img(_at));
        return img;
    }

    void TearDown() override { campcat::llm::set_context({}); }

    void anchor(const std::string &_id, const cv::Mat &_mark,
                const std::string &_description) {
        const std::filesystem::path dir = m_dir / ("g." + _id);
        save_png(dir / (_id + ".png"), _mark);
        write_file(dir / "golden.md", "---\nkind: page\n---\n" + _description);
        write_file(dir / "main.ccat", "if (has(\"" + _id +
                                          ".png\")) { return true }\nreturn false\n");
    }

    static campcat::llm::tool_reply call(const std::string &_name,
                                         const std::string &_args) {
        return campcat::llm::dispatch(_name, _args);
    }

    bool exists(const std::string &_rel) const {
        return std::filesystem::is_regular_file(m_dir / _rel);
    }

    std::filesystem::path m_dir;
    cv::Mat m_frame;
    NoAdb m_adb;
    campcat::app_config m_cfg;
};

TEST_F(GraphTools, SavedBundleRuntimeRejectsWrongGraphAndMissingBundle) {
    using campcat::ccat_lang::run_saved_bundle;
    write_file(m_dir / "other.task/main.ccat", "tap_at(0.5, 0.5)\n");
    write_file(m_dir / "g/main.ccat", "tap_at(0.5, 0.5)\n");
    const auto running = [] { return false; };

    const auto wrong_graph =
        run_saved_bundle(m_adb, m_cfg, "g", "other.task", running);
    EXPECT_FALSE(wrong_graph.ok);
    EXPECT_EQ(wrong_graph.error_code, "graph_mismatch");
    const auto bad_name =
        run_saved_bundle(m_adb, m_cfg, "g", "g.task/../g.task", running);
    EXPECT_FALSE(bad_name.ok);
    EXPECT_EQ(bad_name.error_code, "invalid_argument");
    const auto unqualified =
        run_saved_bundle(m_adb, m_cfg, "g", "g", running);
    EXPECT_FALSE(unqualified.ok);
    EXPECT_EQ(unqualified.error_code, "invalid_argument");
    const auto missing =
        run_saved_bundle(m_adb, m_cfg, "g", "g.missing", running);
    EXPECT_FALSE(missing.ok);
    EXPECT_EQ(missing.error_code, "script_missing");
    EXPECT_EQ(m_adb.tap_attempts, 0);
    EXPECT_EQ(m_adb.capture_attempts, 0);
}

TEST_F(GraphTools, SavedBundleRuntimeRejectsAnAliasAcrossGraphs) {
    m_cfg.replay.enabled = false;
    write_file(m_dir / "other.task/main.ccat", "log(\"other\")\n");
    std::filesystem::create_directory_symlink(m_dir / "other.task",
                                               m_dir / "g.alias");
    std::filesystem::create_directory(m_dir / "g.filealias");
    std::filesystem::create_symlink(m_dir / "other.task/main.ccat",
                                    m_dir / "g.filealias/main.ccat");
    for (const char *name : {"g.alias", "g.filealias"}) {
        const auto result = campcat::ccat_lang::run_saved_bundle(
            m_adb, m_cfg, "g", name, [] { return false; });
        EXPECT_FALSE(result.ok);
        EXPECT_EQ(result.error_code, "invalid_argument");
    }
}

TEST_F(GraphTools, SavedBundleRuntimeRecoversInterruptedPublication) {
    m_cfg.replay.enabled = false;
    const auto previous = m_dir / ".campcat-transactions/g.task.previous";
    std::filesystem::create_directories(previous.parent_path());
    std::filesystem::rename(m_dir / "g.task", previous);

    const auto cancelled = campcat::ccat_lang::run_saved_bundle(
        m_adb, m_cfg, "g", "g.task", [] { return true; });
    EXPECT_EQ(cancelled.error_code, "cancelled");
    EXPECT_TRUE(std::filesystem::exists(previous));

    const auto result = campcat::ccat_lang::run_saved_bundle(
        m_adb, m_cfg, "g", "g.task", [] { return false; });

    EXPECT_TRUE(result.ok) << result.message;
    EXPECT_TRUE(exists("g.task/main.ccat"));
    EXPECT_FALSE(std::filesystem::exists(previous));
}

TEST_F(GraphTools, SavedBundleRuntimeReportsAnInvalidLibraryAsStorageError) {
    write_file(m_dir / "not-a-directory", "not a library");
    m_cfg.config_home = (m_dir / "not-a-directory").string();

    const auto result = campcat::ccat_lang::run_saved_bundle(
        m_adb, m_cfg, "g", "g.task", [] { return false; });

    EXPECT_FALSE(result.ok);
    EXPECT_EQ(result.error_code, "storage_error");
    EXPECT_EQ(m_adb.capture_attempts, 0);
}

TEST_F(GraphTools, SavedBundleRuntimeReturnsScriptOutcome) {
    using campcat::ccat_lang::run_saved_bundle;
    m_cfg.replay.enabled = false;
    const auto running = [] { return false; };
    m_adb.frame = m_frame;
    save_png(m_dir / "g.task/target.png", m_frame(kSquare));
    write_file(m_dir / "g.task/main.ccat",
               "if (has(\"target.png\")) { return true }\nreturn false\n");
    const auto ok = run_saved_bundle(m_adb, m_cfg, "g", "g.task", running);
    EXPECT_TRUE(ok.ok) << ok.message;

    write_file(m_dir / "g.task/main.ccat", "return false\n");
    const auto failed = run_saved_bundle(m_adb, m_cfg, "g", "g.task", running);
    EXPECT_FALSE(failed.ok);
    EXPECT_EQ(failed.error_code, "script_false");

    write_file(m_dir / "g.task/main.ccat", "tap(\n");
    const auto malformed = run_saved_bundle(m_adb, m_cfg, "g", "g.task", running);
    EXPECT_FALSE(malformed.ok);
    EXPECT_EQ(malformed.error_code, "parse_error");
}

TEST_F(GraphTools, SavedBundleRuntimeForwardsCancellationAndAsk) {
    using campcat::ccat_lang::run_saved_bundle;
    m_cfg.replay.enabled = false;
    write_file(m_dir / "g.task/main.ccat",
               "if (ask(\"Ready?\")) { return true }\nreturn false\n");
    std::vector<std::string> questions;
    const auto answer = [&questions](std::string_view question) {
        questions.emplace_back(question);
        return campcat::ccat_lang::ask_result{true, {}};
    };

    const auto cancelled = run_saved_bundle(
        m_adb, m_cfg, "g", "g.task", [] { return true; }, answer);
    EXPECT_FALSE(cancelled.ok);
    EXPECT_EQ(cancelled.error_code, "cancelled");
    EXPECT_TRUE(questions.empty());

    const auto continued = run_saved_bundle(
        m_adb, m_cfg, "g", "g.task", [] { return false; }, answer);
    EXPECT_TRUE(continued.ok) << continued.message;
    EXPECT_EQ(questions, (std::vector<std::string>{"Ready?"}));
}

/// `save_anchor` arguments for anchor `_id` of `g`, recognised by `<_id>.png`
/// cut from the box at `_at`.
std::string anchor_args(const std::string &_id, const cv::Rect &_at,
                        const std::string &_golden = "---\\n---\\nnew screen") {
    return R"({"graph": "g", "anchor": ")" + _id + R"(", "golden": ")" + _golden +
           R"(", "source": "if (has(\")" + _id +
           R"(.png\")) { return true }\nreturn false\n", "templates": [{"name": ")" +
           _id + R"(", "cut": {"x": )" + std::to_string(_at.x) +
           R"(, "y": )" + std::to_string(_at.y) + R"(, "w": )" +
           std::to_string(_at.width) + R"(, "h": )" +
           std::to_string(_at.height) + "}}]}";
}

const cv::Rect kCorner(80, 60, 16, 16);

TEST_F(GraphTools, SaveAnchorWritesThree) {
    show(only(tex(9), kCorner));
    const auto reply = call("save_anchor", anchor_args("b", kCorner));
    ASSERT_TRUE(reply.ok) << reply.error;
    EXPECT_TRUE(exists("g.b/golden.md"));
    EXPECT_TRUE(exists("g.b/main.ccat"));
    EXPECT_TRUE(exists("g.b/b.png"));
    EXPECT_NE(reply.text.find("g.b is not reachable from entry"),
              std::string::npos)
        << reply.text;
}

TEST_F(GraphTools, SaveAnchorRefusesDuplicate) {
    show(only(tex(7), kSquare));
    const auto reply = call("save_anchor", anchor_args("c", kSquare));
    EXPECT_FALSE(reply.ok);
    EXPECT_NE(reply.error.find("already anchor a"), std::string::npos)
        << reply.error;
    EXPECT_FALSE(std::filesystem::exists(m_dir / "g.c"));
}

TEST_F(GraphTools, SavePopupOverARecognizedBackground) {
    // The popup mark and the page mark coexist, just as runtime locate allows.
    cv::Mat frame = only(tex(7), kSquare);
    tex(9).copyTo(frame(kCorner));
    show(frame);
    write_file(m_dir / "g.close_popup/main.ccat", "tap_at(0.5, 0.5)\n");
    const auto reply = call("save_anchor", anchor_args(
        "popup", kCorner, "---\\nkind: popup\\nclose: g.close_popup\\n---\\npopup"));
    ASSERT_TRUE(reply.ok) << reply.error;
    EXPECT_TRUE(exists("g.popup/golden.md"));
    const auto located = call("locate", R"({"graph":"g"})");
    ASSERT_TRUE(located.ok) << located.error;
    EXPECT_NE(located.text.find("popup"), std::string::npos) << located.text;

    const auto duplicate = call("save_anchor", anchor_args(
        "other_popup", kCorner, "---\\nkind: popup\\nclose: g.close_popup\\n---\\nduplicate"));
    EXPECT_FALSE(duplicate.ok);
    EXPECT_FALSE(exists("g.other_popup/golden.md"));
}

TEST_F(GraphTools, SaveAnchorRefusesBadInput) {
    show(only(tex(9), kCorner));
    const auto golden =
        call("save_anchor", anchor_args("b", kCorner, "no front matter"));
    EXPECT_FALSE(golden.ok);
    EXPECT_NE(golden.error.find("golden.md"), std::string::npos) << golden.error;

    const auto tap = call("save_anchor", R"({"graph": "g", "anchor": "b",
        "golden": "---\n---\nx", "source": "tap(\"b.png\")\nreturn true\n",
        "templates": [{"name": "b", "cut": {"x": 80, "y": 60, "w": 16, "h": 16}}]})");
    EXPECT_FALSE(tap.ok);
    EXPECT_NE(tap.error.find("tap is not allowed in an anchor"),
              std::string::npos)
        << tap.error;

    const auto undeclared = call("save_anchor", R"({"graph": "g", "anchor": "b",
        "golden": "---\n---\nx",
        "source": "if (has(\"b.png\")) { return true }\nreturn false\n",
        "templates": []})");
    EXPECT_FALSE(undeclared.ok);
    EXPECT_NE(undeclared.error.find("b.png"), std::string::npos)
        << undeclared.error;

    for (const char *name : {"a-b", "Main", "entry.x"}) {
        const auto bad = call("save_anchor", anchor_args(name, kCorner));
        EXPECT_FALSE(bad.ok) << name;
    }
    EXPECT_FALSE(std::filesystem::exists(m_dir / "g.b"));
}

TEST_F(GraphTools, SaveAnchorUpdatesWithoutDedupe) {
    // The screen is anchor a itself, which a new anchor would be refused on.
    show(only(tex(7), kSquare));
    const auto reply = call("save_anchor", R"({"graph": "g", "anchor": "a",
        "golden": "---\n---\ncity, renamed",
        "source": "if (has(\"a.png\")) { return true }\nreturn false\n",
        "templates": [{"name": "a"}]})");
    ASSERT_TRUE(reply.ok) << reply.error;
    EXPECT_NE(read_file(m_dir / "g.a" / "golden.md").find("city, renamed"),
              std::string::npos);
}

TEST_F(GraphTools, UpdateScriptLintsAnchor) {
    const auto reply = call("update_script", R"({"name": "g.a",
        "source": "tap(\"a.png\")\nreturn true\n", "templates": [{"name": "a"}]})");
    EXPECT_FALSE(reply.ok);
    EXPECT_NE(reply.error.find("tap is not allowed in an anchor"),
              std::string::npos)
        << reply.error;
}

TEST_F(GraphTools, SaveScriptRefusesAnAnchorScriptWithoutGolden) {
    const auto reply = call(
        "save_script",
        R"({"name": "g.kucang", "source": "if (has(\"t.png\")) { return true }\nreturn false\n"})");
    EXPECT_FALSE(reply.ok);
    EXPECT_NE(reply.error.find("golden.md"), std::string::npos) << reply.error;
    EXPECT_NE(reply.error.find("save_anchor"), std::string::npos) << reply.error;
    EXPECT_FALSE(exists("g.kucang/main.ccat"));
}

TEST_F(GraphTools, SaveScriptRefusesAnEdgeToAMissingAnchor) {
    const auto reply = call(
        "save_script",
        R"({"name": "g.a-kucang", "source": "home\n"})");
    EXPECT_FALSE(reply.ok);
    EXPECT_NE(reply.error.find("g.kucang has no golden.md"), std::string::npos)
        << reply.error;
    EXPECT_FALSE(exists("g.a-kucang/main.ccat"));
}

TEST_F(GraphTools, SaveScriptEdgeReportsGraph) {
    anchor("b", tex(9), "panel");
    const auto reply =
        call("save_script", R"({"name": "g.a-b", "source": "home\n"})");
    ASSERT_TRUE(reply.ok) << reply.error;
    EXPECT_NE(reply.text.find("graph g: no problems"), std::string::npos)
        << reply.text;
}

TEST_F(GraphTools, ReadGraphShowsWhatIsThere) {
    const auto reply = call("read_graph", R"({"name": "g"})");
    ASSERT_TRUE(reply.ok) << reply.error;
    EXPECT_NE(reply.text.find("  entry [page] desktop\n"), std::string::npos)
        << reply.text;
    EXPECT_NE(reply.text.find("entry -> a (g.entry-a)"), std::string::npos)
        << reply.text;
    EXPECT_NE(reply.text.find("problems: none"), std::string::npos)
        << reply.text;

    const auto unknown = call("read_graph", R"({"name": "nowhere"})");
    EXPECT_FALSE(unknown.ok);
    EXPECT_NE(unknown.error.find("existing graphs: g"), std::string::npos)
        << unknown.error;
}

TEST_F(GraphTools, ReadGraphListsProblems) {
    std::filesystem::remove(m_dir / "g.a" / "a.png");
    const auto reply = call("read_graph", R"({"name": "g"})");
    ASSERT_TRUE(reply.ok) << reply.error;
    EXPECT_NE(reply.text.find("g.a: missing template a.png"), std::string::npos)
        << reply.text;
}

TEST_F(GraphTools, ListScriptsMarksTheGraph) {
    const auto reply = call("list_scripts", "{}");
    ASSERT_TRUE(reply.ok) << reply.error;
    EXPECT_NE(reply.text.find("g.entry -- (no description) [graph g, 2 anchors, "
                              "1 edges, 0 actions]"),
              std::string::npos)
        << reply.text;
    EXPECT_NE(reply.text.find("g.a -- (no description) [anchor of g, page]"),
              std::string::npos)
        << reply.text;
    EXPECT_NE(reply.text.find("[edge of g]"), std::string::npos) << reply.text;
    EXPECT_NE(reply.text.find("g.task -- a task"), std::string::npos)
        << reply.text;
}

TEST_F(GraphTools, ListScriptsMarksAnAction) {
    write_file(m_dir / "g.a.tap" / "main.ccat", "// 领取\nlog(\"x\")\n");
    const auto listed = call("list_scripts", "{}");
    ASSERT_TRUE(listed.ok) << listed.error;
    EXPECT_NE(listed.text.find("g.a.tap -- 领取 [action of g on a]"),
              std::string::npos)
        << listed.text;
    const auto graph = call("read_graph", R"({"name": "g"})");
    ASSERT_TRUE(graph.ok) << graph.error;
    EXPECT_NE(graph.text.find("actions: 1"), std::string::npos) << graph.text;
    EXPECT_NE(graph.text.find("  a.tap"), std::string::npos) << graph.text;
}

TEST_F(GraphTools, RenameAndDeleteKeepTheGraphWhole) {
    const auto rename = call("rename_script",
                             R"({"name": "g.a", "new_name": "g.city"})");
    EXPECT_FALSE(rename.ok);
    EXPECT_NE(rename.error.find("part of graph g"), std::string::npos)
        << rename.error;
    EXPECT_TRUE(exists("g.a/main.ccat"));

    const auto del = call("delete_script", R"({"name": "g.a"})");
    EXPECT_FALSE(del.ok);
    EXPECT_NE(del.error.find("g.entry-a"), std::string::npos) << del.error;
    EXPECT_TRUE(exists("g.a/main.ccat"));
}

TEST_F(GraphTools, AFlatTemplateIsRefused) {
    // A patch of one flat colour has no variance, and normalized correlation is
    // undefined without it: OpenCV scores such a template 1.0 everywhere, so it
    // would match every screen and the anchor over it would be useless.
    const auto flat = call("save_template",
                           R"({"bundle": "g.task", "name": "flat",
                               "region": {"x": 60, "y": 55, "w": 20, "h": 20}})");
    EXPECT_FALSE(flat.ok);
    EXPECT_NE(flat.error.find("flat colour"), std::string::npos)
        << flat.error;
    EXPECT_FALSE(exists("g.task/flat.png")) << "nothing is written for a refusal";

    const auto drawn = call("save_template",
                            R"({"bundle": "g.task", "name": "mark",
                                "region": {"x": 38, "y": 28, "w": 24, "h": 24}})");
    EXPECT_TRUE(drawn.ok) << drawn.error;
    EXPECT_TRUE(exists("g.task/mark.png"));
}

TEST_F(GraphTools, ReuseTemplateChecksCurrentFrameAndCopiesIndependentPng) {
    // The alpha mask must survive as well as the original pixels.
    cv::Mat bgr = tex(7), rgba;
    cv::cvtColor(bgr, rgba, cv::COLOR_BGR2BGRA);
    rgba.at<cv::Vec4b>(0, 0)[3] = 0;
    save_png(m_dir / "g.a/nav.png", rgba);
    const auto reply = call("reuse_template", R"({"bundle":"g.task", "name":"nav",
        "from_bundle":"g.a", "from_name":"nav"})");
    ASSERT_TRUE(reply.ok) << reply.error;
    EXPECT_EQ(read_file(m_dir / "g.task/nav.png"), read_file(m_dir / "g.a/nav.png"));
    std::filesystem::remove(m_dir / "g.a/nav.png");
    EXPECT_TRUE(exists("g.task/nav.png"));
}

TEST_F(GraphTools, ReuseTemplateRejectsMismatchAndLeavesDestinationAlone) {
    const std::string before = "keep destination";
    write_file(m_dir / "g.task/nav.png", before);
    show(only(tex(9), kCorner));
    const auto reply = call("reuse_template", R"({"bundle":"g.task", "name":"nav",
        "from_bundle":"g.a", "from_name":"a"})");
    EXPECT_FALSE(reply.ok);
    EXPECT_EQ(read_file(m_dir / "g.task/nav.png"), before);
}

TEST_F(GraphTools, ReuseTemplateHonorsWriteScopeAndPathValidation) {
    const auto scoped = campcat::llm::dispatch("reuse_template",
        R"({"bundle":"g.task", "name":"nav", "from_bundle":"g.a", "from_name":"a"})",
        std::vector<std::string>{"g.a"});
    EXPECT_FALSE(scoped.ok);
    EXPECT_EQ(scoped.error_code, "write_scope_denied");
    EXPECT_FALSE(exists("g.task/nav.png"));
    for (const auto &args : {
        R"({"bundle":"../escape", "name":"nav", "from_bundle":"g.a", "from_name":"a"})",
        R"({"bundle":"g.task", "name":"../escape", "from_bundle":"g.a", "from_name":"a"})",
        R"({"bundle":"g.task", "name":"nav", "from_bundle":"../escape", "from_name":"a"})",
        R"({"bundle":"g.task", "name":"nav", "from_bundle":"g.a", "from_name":"../escape"})"}) {
        EXPECT_FALSE(call("reuse_template", args).ok);
    }
}

TEST_F(GraphTools, ReuseTemplateDoesNotWriteAfterApprovalRejection) {
    campcat::llm::tool_context ctx;
    campcat::llm::current_screen(&ctx.screen);
    ctx.script_dir = m_dir;
    ctx.cfg = &m_cfg;
    ctx.needs_approval = [](std::string_view) { return true; };
    ctx.request_approval = [](const auto &) { return campcat::llm::approval_decision{}; };
    campcat::llm::set_context(ctx);
    EXPECT_FALSE(call("reuse_template", R"({"bundle":"g.task", "name":"nav",
        "from_bundle":"g.a", "from_name":"a"})").ok);
    EXPECT_FALSE(exists("g.task/nav.png"));
}

TEST_F(GraphTools, UpdateScriptRefusesAFlatCut) {
    // The same bar on the other cut path, before anything is written: an update
    // that would leave a template of one colour is not a bundle worth having.
    const auto reply = call("update_script", R"({
        "name": "g.task",
        "source": "tap(\"flat.png\")\n",
        "templates": [{"name": "flat", "cut": {"x": 60, "y": 55, "w": 20, "h": 20}}]
    })");
    EXPECT_FALSE(reply.ok);
    EXPECT_NE(reply.error.find("flat colour"), std::string::npos)
        << reply.error;
    EXPECT_FALSE(exists("g.task/flat.png"));
}

TEST_F(GraphTools, ATemplatePathThatLeavesTheBundleIsRefused) {
    const auto borrowed = call(
        "save_script",
        R"({"name": "side", "source": "tap(\"../g.a/a.png\")\n"})");
    EXPECT_FALSE(borrowed.ok);
    EXPECT_NE(borrowed.error.find("\"../g.a/a.png\""), std::string::npos)
        << borrowed.error;
    EXPECT_NE(borrowed.error.find("outside this bundle"), std::string::npos)
        << borrowed.error;
    EXPECT_FALSE(exists("side/main.ccat"));

    // `has` is not a required template on a task, so it used to slip through.
    const auto probed = call(
        "save_script",
        R"({"name": "side", "source": "if (has(\"../g.a/a.png\")) { log(\"x\") }\n"})");
    EXPECT_FALSE(probed.ok);
    EXPECT_NE(probed.error.find("outside this bundle"), std::string::npos)
        << probed.error;

    // A def is already substituted when the script is parsed.
    const auto hidden = call(
        "save_script",
        R"({"name": "side", "source": "defs { icon = \"../g.a/a.png\" }\ntap(icon)\n"})");
    EXPECT_FALSE(hidden.ok);
    EXPECT_NE(hidden.error.find("\"../g.a/a.png\""), std::string::npos)
        << hidden.error;

    const auto reused = call(
        "save_script",
        R"({"name": "side", "source": "run(\"../g.task/main.ccat\")\n"})");
    EXPECT_TRUE(reused.ok) << reused.error;
    EXPECT_TRUE(exists("side/main.ccat"));

    const std::string before = read_file(m_dir / "g.task" / "main.ccat");
    const auto updated = call("update_script", R"({
        "name": "g.task",
        "source": "tap(\"/tmp/a.png\")\n",
        "templates": []
    })");
    EXPECT_FALSE(updated.ok);
    EXPECT_NE(updated.error.find("outside this bundle"), std::string::npos)
        << updated.error;
    EXPECT_EQ(read_file(m_dir / "g.task" / "main.ccat"), before);
}

} // namespace
