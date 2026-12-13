#pragma once

#include "core/automation/game_automation.h"
#include "core/script/ccat_ast.h"
#include "core/script/ccat_graph.h"
#include "core/script/replay_audit.h"

#include "core/template_matcher.h"

#include <opencv2/core.hpp>

#include <filesystem>
#include <functional>
#include <memory>
#include <optional>
#include <string>
#include <vector>

namespace campcat {

class adb_api;
struct app_config;

namespace ccat_lang {

/**
 * @brief Executes an already parsed Program against adb screencap/matcher
 * knobs.
 */
class CcatInterpreter {
    friend struct BlockStmt;
    friend struct IfStmt;
    friend struct TapStmt;
    friend struct WaitStmt;
    friend struct LogStmt;
    friend struct SwipeTemplatesStmt;
    friend struct TapAtStmt;
    friend struct TapOffsetStmt;
    friend struct SwipeAtStmt;
    friend struct WaitUntilStmt;
    friend struct HasStmt;
    friend struct AskStmt;
    friend struct GotoStmt;
    friend struct AtStmt;
    friend struct DoWhileStmt;
    friend struct LoopStmt;
    friend struct HomeStmt;
    friend struct RunStmt;
    friend struct DebugStmt;

public:
    /**
     * @brief Bind automation primitives reused across DSL ops (threshold lives
     * inside `_matcher`).
     * @param[in] _adb Live adb façade polling screenshots/taps.
     * @param[in] _cfg Shell knobs controlling matcher thresholds plus pacing
     * hints.
     * @param[in] _matcher Initialized matcher honoring `_cfg`
     * multiscale/threshold intent.
     * @param[in] _images_base Directory resolving relative PNG / `run` paths.
     * @param[in] _script_path Absolute path of the entry `.ccat` (for `run`
     * cycle detection).
     * @param[in] _ask Answers `ask(...)`; empty means nobody can, which makes
     * an `ask` stop the script rather than pick a branch. Nested `run` shares
     * it, so a callee asks whoever the caller's entry point chose.
     * @param[in] _graph_limit Empty allows any graph; otherwise `goto`, `at`
     * and `run` refuse every graph but this one (see `graph_blocked`).
     */
    CcatInterpreter(adb_api *_adb, const app_config *_cfg,
                    template_matcher _matcher,
                    std::filesystem::path _images_base,
                    std::filesystem::path _script_path = {},
                    ask_handler _ask = {},
                    std::string _graph_limit = {});

    /**
     * @brief Interpret successive statements until completion or first abnormal
     * outcome.
     * @param[in] _program Parsed `.ccat` AST executing sequential semantics
     * each iteration.
     * @param[in] _should_stop Cooperative cancellation hook polled inside
     * waits/screenshots.
     * @return Aggregate automation_cycle_result mirroring classic shell worker
     * telemetry.
     */
    automation_cycle_result run(const Program &_program,
                                const std::function<bool()> &_should_stop);

    /**
     * @brief Run anchor bundle `_bundle` against `_frame`: every `has` in it
     * reads that one frame, never the device.
     */
    anchor_check check_anchor(const std::string &_bundle, const cv::Mat &_frame,
                              const std::function<bool()> &_should_stop);

    /**
     * @brief Which anchor of graph `_graph` `_frame` is. Reads the graph as it
     * stands, problems and all, so a graph mid-build can still be asked.
     * @return `locate_kind::error` with `*_err` set when the graph does not
     * exist.
     */
    locate_hit locate_frame(const std::string &_graph, const cv::Mat &_frame,
                            const std::function<bool()> &_should_stop,
                            std::string *_err);

    /// Walk a caller-supplied graph, which may contain only approved edges.
    nav_result navigate_to(const screen_graph &_graph, const std::string &_target,
                           const std::function<bool()> &_should_stop, nav_limits _limits = {});

private:
    /**
     * @brief Dispatch polymorphic Stmt variants recursively honoring
     * `_should_stop`.
     * @param[in] _stmt Nullable subtree pointer (ignored when nullptr).
     * @param[in] _should_stop Cooperative cancel predicate mirrored from outer
     * worker thread.
     * @return Subtree outcome: ok, break consumed only inside loops, stopped,
     * or error text.
     */
    stmt_exec_outcome exec_stmt(const Stmt *_stmt,
                                const std::function<bool()> &_should_stop);

    /**
     * @brief Acquire newest framebuffer PNG honoring cooperative cancellation
     * edges.
     * @param[out] _out Destination BGR Mat populated via adb_client pipeline.
     * @param[in] _should_stop Checked before/after subprocess-heavy screenshot
     * plumbing.
     * @return False when screenshot machinery fails or cancellation asserted
     * mid-flight.
     */
    bool capture_screen(cv::Mat *_out,
                        const std::function<bool()> &_should_stop);

    /**
     * @brief Match `_rel_path` template against freshly captured frame
     * (threshold inside matcher).
     * @param[in] _rel_path Relative path merged against bundled images_base
     * unless absolute.
     * @param[in] _should_stop Cooperative cancellation piped through
     * capture_screen internals.
     * @param[out] _found Populated true when correlation surpasses configured
     * matcher threshold.
     * @param[in] _dump_debug Dump annotated match debug PNG when the feature is
     * enabled.
     * @param[out] _screen_out Optional; receives the captured frame (shallow
     * copy) for reuse.
     * @param[out] _match_out Optional; receives the best correlation payload
     * for reuse.
     * @return False only when screencap plumbing aborts; unreadable PNG yields
     * *_found=false yet true return.
     */
    bool image_matches(const std::string &_rel_path,
                       const std::function<bool()> &_should_stop, bool *_found,
                       bool _dump_debug = true, cv::Mat *_screen_out = nullptr,
                       match_result *_match_out = nullptr);

    /**
     * @brief Locate `_rel_path`, tap correlation peak, then honor tap pacing
     * hints from `_cfg`.
     * @param[in] _rel_path Template operand identical semantics as
     * image_matches.
     * @param[in] _should_stop Cooperative cancellation mirrored across
     * capture/tap phases.
     * @return std::nullopt when tap succeeds; descriptive failure otherwise
     * (including adb tap errors).
     */
    std::optional<action_failure>
    tap_image(const std::string &_rel_path,
              const std::function<bool()> &_should_stop);

    /**
     * @brief Normalize operand paths combining caller-provided images_base vs
     * absolute overrides.
     * @param[in] _rel Possibly dotted relative filename or platform-specific
     * absolute path token.
     * @return Fully qualified filesystem path forwarded into OpenCV/template
     * matcher layers.
     */
    std::filesystem::path resolve_image_path(const std::string &_rel) const;

    std::optional<action_failure>
    swipe_templates_impl(const std::string &_from_rel,
                         const std::string &_to_rel,
                         const std::function<bool()> &_should_stop);

    std::optional<action_failure>
    tap_at_impl(double _nx, double _ny,
                const std::function<bool()> &_should_stop);

    std::optional<action_failure>
    tap_offset_impl(const std::string &_rel_path, double _dx, double _dy,
                    const std::function<bool()> &_should_stop);

    std::optional<action_failure>
    swipe_at_impl(double _x1, double _y1, double _x2, double _y2,
                  const std::function<bool()> &_should_stop);

    std::optional<action_failure>
    wait_until_impl(const std::string &_rel_path, int _timeout_ms,
                    const std::function<bool()> &_should_stop);

    std::optional<action_failure>
    home_impl(const std::function<bool()> &_should_stop);

    std::optional<action_failure>
    run_script_impl(const std::string &_rel,
                    const std::function<bool()> &_should_stop,
                    bool *_value_out);

    /// Run `<config_home>/<_bundle>/main.ccat` with graph-script re-entry blocked.
    bundle_run run_graph_bundle(const std::string &_bundle,
                                const std::function<bool()> &_should_stop);

    /// The device, the anchor scripts and the bundles of graph `_graph`.
    nav_io graph_io(const std::string &_graph,
                    const std::function<bool()> &_should_stop);

    stmt_exec_outcome
    exec_program_stmts(const Program &_program,
                       const std::function<bool()> &_should_stop);

    /// Ask whoever this interpreter was built with. No handler is not an
    /// answer: the result says nobody could answer, and `ask` stops the script.
    ask_result ask(std::string_view _question) const;

    void dump_match_debug(const char *_op, const std::filesystem::path &_templ,
                          const cv::Mat &_screen, const match_result &_r);

    void audit_match(const std::filesystem::path &_path,
                     const match_result &_r);
    std::unique_ptr<replay_audit> m_audit;
    replay_step *m_step = nullptr;
    unsigned long long m_step_id = 0;
    unsigned long long m_source_id = 0;

    adb_api *m_adb;
    const app_config *m_cfg;
    template_matcher m_matcher;
    std::filesystem::path m_images_base;
    std::filesystem::path m_script_path;
    ask_handler m_ask;
    /// See the constructor: empty allows any graph.
    std::string m_graph_limit;
    std::vector<std::filesystem::path> m_run_stack;
    int m_match_debug_seq = 0;
    bool m_match_debug_enabled = false;
    /// Set while an edge, popup-close or anchor bundle is running, so it cannot
    /// call `goto` and re-enter the navigator.
    bool m_in_graph_script = false;
    /// Set by `check_anchor`: screenshots come from here instead of the device.
    const cv::Mat *m_frame = nullptr;
};

} // namespace ccat_lang
} // namespace campcat
