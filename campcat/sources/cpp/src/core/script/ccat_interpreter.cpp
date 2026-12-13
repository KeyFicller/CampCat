#include "core/script/ccat_interpreter.h"

#include "core/adb_client.h"
#include "core/app_config.h"
#include "core/automation_log.h"
#include "core/file_io.h"
#include "core/template_matcher.h"

#include "core/script/ccat_bundle.h"
#include "core/script/ccat_parser.h"

#include <opencv2/imgcodecs.hpp>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <sstream>
#include <stdexcept>
#include <system_error>
#include <thread>

namespace campcat::ccat_lang {

namespace {

constexpr int k_do_while_max_iters = 50000;
constexpr int k_run_max_depth = 16;

std::string read_text_file(const std::filesystem::path &_path) {
    std::ifstream in(_path, std::ios::binary);
    if (!in) {
        return {};
    }
    std::ostringstream oss;
    oss << in.rdbuf();
    return oss.str();
}

std::chrono::milliseconds pause_after_tap(const app_config &_cfg) {
    return std::chrono::milliseconds(
        std::max(_cfg.input.tap_delay_ms, _cfg.input.action_gap_ms));
}

bool coord_normalized_ok(double _v) { return _v >= 0.0 && _v <= 1.0; }

int norm_axis_to_pixel(double _n, int _dim) {
    if (_dim <= 1) {
        return 0;
    }
    const double clamped = std::clamp(_n, 0.0, 1.0);
    return static_cast<int>(
        std::lround(clamped * static_cast<double>(_dim - 1)));
}

std::optional<action_failure>
cooperative_sleep_ms(int _ms, const std::function<bool()> &_should_stop) {
    constexpr int k_slice_ms = 50;
    int remaining = _ms;
    while (remaining > 0) {
        if (_should_stop()) {
            return std::string("stopped");
        }
        const int step = std::min(remaining, k_slice_ms);
        std::this_thread::sleep_for(std::chrono::milliseconds(step));
        remaining -= step;
    }
    return std::nullopt;
}

} // namespace

CcatInterpreter::CcatInterpreter(adb_api *_adb, const app_config *_cfg,
                                 template_matcher _matcher,
                                 std::filesystem::path _images_base,
                                 std::filesystem::path _script_path,
                                 ask_handler _ask,
                                 std::string _graph_limit)
    : m_adb(_adb), m_cfg(_cfg), m_matcher(std::move(_matcher)),
      m_images_base(std::move(_images_base)),
      m_script_path(std::move(_script_path)), m_ask(std::move(_ask)),
      m_graph_limit(std::move(_graph_limit)),
      m_match_debug_enabled(_cfg && _cfg->match.debug) {
    if (!m_adb || !m_cfg) {
        throw std::invalid_argument("CcatInterpreter requires adb and cfg");
    }
}

std::filesystem::path
CcatInterpreter::resolve_image_path(const std::string &_rel) const {
    std::filesystem::path p(_rel);
    if (p.is_absolute()) {
        return p;
    }
    return m_images_base / p;
}

bool CcatInterpreter::capture_screen(
    cv::Mat *_out, const std::function<bool()> &_should_stop) {
    if (_should_stop()) {
        return false;
    }
    if (m_frame != nullptr) {
        *_out = m_frame->clone();
        if (m_step) {
            if (m_step->before.empty())
                m_step->before = _out->clone();
            else
                m_step->after = _out->clone();
        }
        return true;
    }
    if (!m_adb->screencap_bgr(_out) || _out->empty()) {
        return false;
    }
    if (_should_stop())
        return false;
    if (m_step) {
        if (m_step->before.empty())
            m_step->before = _out->clone();
        else
            m_step->after = _out->clone();
    }
    return true;
}

bool CcatInterpreter::image_matches(const std::string &_rel_path,
                                    const std::function<bool()> &_should_stop,
                                    bool *_found, bool _dump_debug,
                                    cv::Mat *_screen_out,
                                    match_result *_match_out) {
    const auto abs_path = resolve_image_path(_rel_path);
    std::error_code ec;
    if (!std::filesystem::is_regular_file(abs_path, ec)) {
        *_found = false;
        return true;
    }
    cv::Mat screen;
    if (!capture_screen(&screen, _should_stop)) {
        return false;
    }
    const auto opt = m_matcher.match_file(screen, abs_path.string(),
                                          m_cfg->match.box_threshold);
    if (!opt.has_value()) {
        *_found = false;
        return true;
    }
    audit_match(abs_path, *opt);
    if (_dump_debug) {
        dump_match_debug("if", abs_path, screen, *opt);
    }
    if (_screen_out) {
        *_screen_out = screen;
    }
    if (_match_out) {
        *_match_out = *opt;
    }
    *_found = opt->found;
    return true;
}

ask_result CcatInterpreter::ask(std::string_view _question) const {
    if (!m_ask) {
        return ask_result{std::nullopt, "ask: nobody can answer here"};
    }
    return m_ask(_question);
}

void CcatInterpreter::audit_match(const std::filesystem::path &_path,
                                  const match_result &_r) {
    if (!m_step)
        return;
    replay_match match{_path.string(), _r.confidence, _r.threshold, _r.found,
                       !m_step->after.empty(), file_fingerprint(_path)};
    const auto it =
        std::find_if(m_step->matches.begin(), m_step->matches.end(),
                     [&](const auto &m) { return m.path == match.path; });
    if (it == m_step->matches.end())
        m_step->matches.push_back(std::move(match));
    else
        *it = std::move(match);
}

void CcatInterpreter::dump_match_debug(const char *_op,
                                       const std::filesystem::path &_templ,
                                       const cv::Mat &_screen,
                                       const match_result &_r) {
    if (!m_cfg || !m_match_debug_enabled || _screen.empty()) {
        return;
    }
    std::filesystem::path dir = m_cfg->match.debug_dir;
    if (dir.empty()) {
        dir = "match_debug";
    }
    if (!dir.is_absolute()) {
        dir = m_cfg->config_home / dir;
    }
    std::error_code ec;
    std::filesystem::create_directories(dir, ec);

    const int seq = ++m_match_debug_seq;
    char conf_buf[32];
    std::snprintf(conf_buf, sizeof(conf_buf), "%.3f", _r.confidence);
    std::ostringstream name;
    name << std::setw(4) << std::setfill('0') << seq << '_' << _op << '_'
         << _templ.stem().string() << '_' << (_r.found ? "HIT" : "MISS") << "_c"
         << conf_buf << "_x" << _r.center.x << "_y" << _r.center.y << ".png";

    const cv::Mat annotated = template_matcher::annotate_debug(_screen, _r);
    const std::filesystem::path out = dir / name.str();
    if (!cv::imwrite(out.string(), annotated)) {
        automation_log::emit(std::string("[ccat] match_debug write failed: ") +
                             out.string());
        return;
    }
    std::ostringstream log;
    log << "[ccat] match_debug " << _op << ' ' << _templ.filename().string()
        << (_r.found ? " HIT" : " MISS") << " conf=" << _r.confidence << " at ("
        << _r.center.x << ',' << _r.center.y << ") -> " << out.string();
    automation_log::emit(log.str());
}

std::optional<action_failure>
CcatInterpreter::tap_image(const std::string &_rel_path,
                           const std::function<bool()> &_should_stop) {
    const auto abs_path = resolve_image_path(_rel_path);
    std::error_code ec;
    if (!std::filesystem::is_regular_file(abs_path, ec)) {
        std::ostringstream oss;
        oss << "tap: template file missing " << abs_path.string();
        return action_failure{oss.str(), false, "template_missing"};
    }
    cv::Mat screen;
    if (!capture_screen(&screen, _should_stop)) {
        if (_should_stop()) {
            return std::string("stopped");
        }
        return action_failure{"screencap failed before tap", true};
    }
    const auto opt = m_matcher.match_file(screen, abs_path.string(),
                                          m_cfg->match.box_threshold);
    if (!opt.has_value()) {
        std::ostringstream oss;
        oss << "tap: unreadable template " << abs_path.string();
        return action_failure{oss.str(), false, "template_error"};
    }
    audit_match(abs_path, *opt);
    dump_match_debug("tap", abs_path, screen, *opt);
    if (!opt->found) {
        std::ostringstream oss;
        oss << "tap: image not found " << abs_path.string()
            << match_verdict_text(*opt);
        return action_failure{oss.str(), false, "not_found"};
    }

    if (m_step)
        m_step->input_pixels = {opt->center.x, opt->center.y};
    if (!m_adb->tap(opt->center.x, opt->center.y)) {
        return action_failure{"tap: adb tap failed", true};
    }
    if (auto sl = cooperative_sleep_ms(
            static_cast<int>(pause_after_tap(*m_cfg).count()), _should_stop)) {
        return sl;
    }
    return std::nullopt;
}

std::optional<action_failure> CcatInterpreter::swipe_templates_impl(
    const std::string &_from_rel, const std::string &_to_rel,
    const std::function<bool()> &_should_stop) {
    const auto abs_from = resolve_image_path(_from_rel);
    const auto abs_to = resolve_image_path(_to_rel);
    std::error_code ec;
    if (!std::filesystem::is_regular_file(abs_from, ec)) {
        std::ostringstream oss;
        oss << "swipe: from template missing " << abs_from.string();
        return action_failure{oss.str(), false, "template_missing"};
    }
    if (!std::filesystem::is_regular_file(abs_to, ec)) {
        std::ostringstream oss;
        oss << "swipe: to template missing " << abs_to.string();
        return action_failure{oss.str(), false, "template_missing"};
    }
    cv::Mat screen;
    if (!capture_screen(&screen, _should_stop)) {
        if (_should_stop()) {
            return std::string("stopped");
        }
        return action_failure{"swipe: screencap failed", true};
    }
    const auto m_from = m_matcher.match_file(screen, abs_from.string(),
                                             m_cfg->match.box_threshold);
    const auto m_to = m_matcher.match_file(screen, abs_to.string(),
                                           m_cfg->match.box_threshold);
    if (!m_from.has_value() || !m_to.has_value()) {
        return action_failure{"swipe: template unreadable", false,
                              "template_error"};
    }
    audit_match(abs_from, *m_from);
    audit_match(abs_to, *m_to);
    if (!m_from->found || !m_to->found) {
        // Which one failed, and how close each came: the old sentence named
        // neither, and a swipe has two templates to tell apart.
        std::ostringstream oss;
        oss << "swipe: not found on the current screen:";
        if (!m_from->found) {
            oss << ' ' << _from_rel << match_verdict_text(*m_from);
        }
        if (!m_to->found) {
            oss << ' ' << _to_rel << match_verdict_text(*m_to);
        }
        return action_failure{oss.str(), false, "not_found"};
    }
    if (m_step)
        m_step->input_pixels = {m_from->center.x, m_from->center.y,
                                m_to->center.x, m_to->center.y};
    if (!m_adb->swipe(m_from->center.x, m_from->center.y, m_to->center.x,
                      m_to->center.y, m_cfg->input.swipe_duration_ms)) {
        return action_failure{"swipe: adb swipe failed", true};
    }
    if (auto sl = cooperative_sleep_ms(
            static_cast<int>(pause_after_tap(*m_cfg).count()), _should_stop)) {
        return sl;
    }
    return std::nullopt;
}

std::optional<action_failure>
CcatInterpreter::tap_at_impl(double _nx, double _ny,
                             const std::function<bool()> &_should_stop) {
    if (!coord_normalized_ok(_nx) || !coord_normalized_ok(_ny)) {
        return action_failure{"tap_at: coordinates must be normalized [0,1]",
                              false, "out_of_bounds"};
    }
    cv::Mat screen;
    if (!capture_screen(&screen, _should_stop)) {
        if (_should_stop()) {
            return std::string("stopped");
        }
        return action_failure{"tap_at: screencap failed", true};
    }
    const int px = norm_axis_to_pixel(_nx, screen.cols);
    const int py = norm_axis_to_pixel(_ny, screen.rows);
    if (m_step)
        m_step->input_pixels = {px, py};
    if (!m_adb->tap(px, py)) {
        return action_failure{"tap_at: adb tap failed", true};
    }
    if (auto sl = cooperative_sleep_ms(
            static_cast<int>(pause_after_tap(*m_cfg).count()), _should_stop)) {
        return sl;
    }
    return std::nullopt;
}

std::optional<action_failure>
CcatInterpreter::tap_offset_impl(const std::string &_rel_path, double _dx,
                                 double _dy,
                                 const std::function<bool()> &_should_stop) {
    const auto abs_path = resolve_image_path(_rel_path);
    std::error_code ec;
    if (!std::filesystem::is_regular_file(abs_path, ec)) {
        std::ostringstream oss;
        oss << "tap_offset: template file missing " << abs_path.string();
        return action_failure{oss.str(), false, "template_missing"};
    }
    cv::Mat screen;
    if (!capture_screen(&screen, _should_stop)) {
        if (_should_stop()) {
            return std::string("stopped");
        }
        return action_failure{"tap_offset: screencap failed before match", true};
    }
    const auto opt = m_matcher.match_file(screen, abs_path.string(),
                                          m_cfg->match.box_threshold);
    if (!opt.has_value()) {
        std::ostringstream oss;
        oss << "tap_offset: unreadable template " << abs_path.string();
        return action_failure{oss.str(), false, "template_error"};
    }
    audit_match(abs_path, *opt);
    dump_match_debug("tap_offset", abs_path, screen, *opt);
    if (!opt->found) {
        std::ostringstream oss;
        oss << "tap_offset: image not found " << abs_path.string()
            << match_verdict_text(*opt);
        return action_failure{oss.str(), false, "not_found"};
    }

    const int px =
        opt->center.x +
        static_cast<int>(std::lround(_dx * static_cast<double>(screen.cols)));
    const int py =
        opt->center.y +
        static_cast<int>(std::lround(_dy * static_cast<double>(screen.rows)));
    if (px < 0 || px >= screen.cols || py < 0 || py >= screen.rows) {
        std::ostringstream oss;
        oss << "tap_offset: point (" << px << "," << py << ") out of screen "
            << screen.cols << "x" << screen.rows;
        return action_failure{oss.str(), false, "out_of_bounds"};
    }
    if (m_step)
        m_step->input_pixels = {px, py};
    if (!m_adb->tap(px, py)) {
        return action_failure{"tap_offset: adb tap failed", true};
    }
    if (auto sl = cooperative_sleep_ms(
            static_cast<int>(pause_after_tap(*m_cfg).count()), _should_stop)) {
        return sl;
    }
    return std::nullopt;
}

std::optional<action_failure>
CcatInterpreter::swipe_at_impl(double _x1, double _y1, double _x2, double _y2,
                               const std::function<bool()> &_should_stop) {
    if (!coord_normalized_ok(_x1) || !coord_normalized_ok(_y1) ||
        !coord_normalized_ok(_x2) || !coord_normalized_ok(_y2)) {
        return action_failure{"swipe_at: coordinates must be normalized [0,1]",
                              false, "out_of_bounds"};
    }
    cv::Mat screen;
    if (!capture_screen(&screen, _should_stop)) {
        if (_should_stop()) {
            return std::string("stopped");
        }
        return action_failure{"swipe_at: screencap failed", true};
    }
    const int ax = norm_axis_to_pixel(_x1, screen.cols);
    const int ay = norm_axis_to_pixel(_y1, screen.rows);
    const int bx = norm_axis_to_pixel(_x2, screen.cols);
    const int by = norm_axis_to_pixel(_y2, screen.rows);
    if (m_step)
        m_step->input_pixels = {ax, ay, bx, by};
    if (!m_adb->swipe(ax, ay, bx, by, m_cfg->input.swipe_duration_ms)) {
        return action_failure{"swipe_at: adb swipe failed", true};
    }
    if (auto sl = cooperative_sleep_ms(
            static_cast<int>(pause_after_tap(*m_cfg).count()), _should_stop)) {
        return sl;
    }
    return std::nullopt;
}

std::optional<action_failure>
CcatInterpreter::home_impl(const std::function<bool()> &_should_stop) {
    if (_should_stop()) {
        return std::string("stopped");
    }
    const int gap_ms = std::max(0, m_cfg->input.tap_delay_ms);
    if (!m_adb->home_and_kill_all(gap_ms)) {
        return action_failure{
            "home: KEYCODE_HOME / dumpsys recents / am force-stop failed",
            true};
    }
    if (_should_stop()) {
        return std::string("stopped");
    }
    return std::nullopt;
}

stmt_exec_outcome
CcatInterpreter::exec_program_stmts(const Program &_program,
                                    const std::function<bool()> &_should_stop) {
    struct source_guard {
        unsigned long long &id;
        unsigned long long saved;
        ~source_guard() { id = saved; }
    } restore{m_source_id, m_source_id};
    if (m_audit) {
        try {
            m_source_id = m_audit->source(
                m_script_path.empty() ? "<inline>" : m_script_path.string(),
                _program.source);
        } catch (const std::exception &ex) {
            return stmt_exec_outcome::make_error(ex.what(), false, true,
                                                 "storage_error");
        }
    }
    for (const auto &st : _program.stmts) {
        stmt_exec_outcome o = exec_stmt(st.get(), _should_stop);
        if (o.kind == stmt_exec_outcome::tag::returned) {
            return o;
        }
        if (o.kind == stmt_exec_outcome::tag::break_loop) {
            return stmt_exec_outcome::make_error("break outside loop");
        }
        if (!o.is_ok()) {
            return o;
        }
    }
    return stmt_exec_outcome::make_ok();
}

std::optional<action_failure>
CcatInterpreter::run_script_impl(const std::string &_rel,
                                 const std::function<bool()> &_should_stop,
                                 bool *_value_out) {
    if (_should_stop()) {
        return std::string("stopped");
    }
    if (static_cast<int>(m_run_stack.size()) >= k_run_max_depth) {
        return std::string("run: max call depth exceeded");
    }

    const std::filesystem::path abs =
        resolve_script_path_from(m_images_base, _rel);
    for (const auto &frame : m_run_stack) {
        if (frame == abs) {
            return std::string("run: cyclic call to ") + abs.string();
        }
    }

    if (!std::filesystem::is_regular_file(abs)) {
        return action_failure{"run: cannot read " + abs.string(), false,
                              "script_missing"};
    }
    const std::string source = read_text_file(abs);

    std::unique_ptr<Program> prog;
    try {
        prog = parse_program(source);
    } catch (const parse_error &ex) {
        std::ostringstream oss;
        oss << "run: parse error in " << abs.string() << ": " << ex.what()
            << " (line " << ex.line << ", col " << ex.col << ")";
        return action_failure{oss.str(), false, "parse_error"};
    }

    struct frame_guard {
        CcatInterpreter &interp;
        std::filesystem::path saved_base;
        std::filesystem::path saved_script;
        ~frame_guard() {
            interp.m_run_stack.pop_back();
            interp.m_images_base = std::move(saved_base);
            interp.m_script_path = std::move(saved_script);
        }
    } guard{*this, m_images_base, m_script_path};

    m_images_base = abs.parent_path();
    m_script_path = abs;
    m_run_stack.push_back(abs);

    stmt_exec_outcome o = exec_program_stmts(*prog, _should_stop);

    if (o.kind == stmt_exec_outcome::tag::returned || o.is_ok()) {
        // The callee's `return` ends the callee only: its answer surfaces as a
        // value here, and the caller decides -- nothing at all, unless it wrapped
        // the run in an `if`.
        if (_value_out != nullptr) {
            *_value_out = o.value;
        }
        return std::nullopt;
    }
    if (o.kind == stmt_exec_outcome::tag::stopped) {
        return std::string("stopped");
    }
    return action_failure{o.message.empty() ? std::string("run: error")
                                            : std::move(o.message),
                          o.device, std::move(o.error_code), o.fatal};
}

std::optional<action_failure>
CcatInterpreter::wait_until_impl(const std::string &_rel_path, int _timeout_ms,
                                 const std::function<bool()> &_should_stop) {
    const auto abs_path = resolve_image_path(_rel_path);
    std::error_code ec;
    if (!std::filesystem::is_regular_file(abs_path, ec)) {
        std::ostringstream oss;
        oss << "wait_until: template missing " << abs_path.string();
        return action_failure{oss.str(), false, "template_missing"};
    }
    const auto deadline = std::chrono::steady_clock::now() +
                          std::chrono::milliseconds(std::max(_timeout_ms, 1));
    for (;;) {
        if (_should_stop()) {
            return std::string("stopped");
        }
        bool found = false;
        cv::Mat screen;
        match_result mr{};
        if (!image_matches(_rel_path, _should_stop, &found,
                           /*_dump_debug=*/false, &screen, &mr)) {
            if (_should_stop()) {
                return std::string("stopped");
            }
            return action_failure{"wait_until: screencap failed", true};
        }
        if (found) {
            dump_match_debug("wait_until", abs_path, screen, mr);
            return std::nullopt;
        }
        if (std::chrono::steady_clock::now() >= deadline) {
            dump_match_debug("wait_until", abs_path, screen, mr);
            std::ostringstream oss;
            oss << "wait_until: timeout after " << _timeout_ms << " ms for "
                << _rel_path << match_verdict_text(mr);
            return action_failure{oss.str(), false, "deadline"};
        }
        if (auto sl = cooperative_sleep_ms(50, _should_stop)) {
            return sl;
        }
    }
}

stmt_exec_outcome
CcatInterpreter::exec_stmt(const Stmt *_stmt,
                           const std::function<bool()> &_should_stop) {
    if (!_stmt) {
        return stmt_exec_outcome::make_ok();
    }
    if (_should_stop()) {
        return stmt_exec_outcome::make_stopped();
    }
    if (!m_audit || dynamic_cast<const BlockStmt *>(_stmt) ||
        dynamic_cast<const IfStmt *>(_stmt) ||
        dynamic_cast<const LoopStmt *>(_stmt) ||
        dynamic_cast<const DoWhileStmt *>(_stmt))
        return _stmt->exec(*this, _should_stop);

    replay_step step;
    step.id = ++m_step_id;
    step.source_id = m_source_id;
    step.script = m_script_path.empty() ? "<inline>" : m_script_path.string();
    step.line = _stmt->line;
    step.column = _stmt->column;
    step.action = _stmt->operation;
    if (const auto *s = dynamic_cast<const TapStmt *>(_stmt))
        step.operands = {s->image_path};
    if (const auto *s = dynamic_cast<const HasStmt *>(_stmt))
        step.operands = {s->image_path};
    if (const auto *s = dynamic_cast<const RunStmt *>(_stmt))
        step.operands = {s->script_rel};
    if (const auto *s = dynamic_cast<const GotoStmt *>(_stmt))
        step.operands = {s->target};
    if (const auto *s = dynamic_cast<const AtStmt *>(_stmt))
        step.operands = {s->target};
    if (const auto *s = dynamic_cast<const LogStmt *>(_stmt))
        step.operands = {s->message};
    if (const auto *s = dynamic_cast<const AskStmt *>(_stmt))
        step.operands = {s->message};
    if (const auto *s = dynamic_cast<const TapAtStmt *>(_stmt))
        step.coordinates = {s->nx, s->ny};
    if (const auto *s = dynamic_cast<const TapOffsetStmt *>(_stmt)) {
        step.operands = {s->image_path};
        step.coordinates = {s->dx, s->dy};
    }
    if (const auto *s = dynamic_cast<const SwipeTemplatesStmt *>(_stmt))
        step.operands = {s->from_image_path, s->to_image_path};
    if (const auto *s = dynamic_cast<const SwipeAtStmt *>(_stmt))
        step.coordinates = {s->x1, s->y1, s->x2, s->y2};
    if (const auto *s = dynamic_cast<const WaitStmt *>(_stmt))
        step.duration_ms = s->milliseconds;
    if (const auto *s = dynamic_cast<const WaitUntilStmt *>(_stmt)) {
        step.operands = {s->image_path};
        step.duration_ms = s->timeout_ms;
    }
    step.compare = dynamic_cast<const TapStmt *>(_stmt) ||
                   dynamic_cast<const TapAtStmt *>(_stmt) ||
                   dynamic_cast<const TapOffsetStmt *>(_stmt) ||
                   dynamic_cast<const SwipeTemplatesStmt *>(_stmt) ||
                   dynamic_cast<const SwipeAtStmt *>(_stmt);
    try {
        m_audit->start(step);
    } catch (const std::exception &ex) {
        return stmt_exec_outcome::make_error(ex.what(), false, true,
                                             "storage_error");
    }
    const auto started = std::chrono::steady_clock::now();
    struct restore_step {
        replay_step *&slot;
        replay_step *previous;
        ~restore_step() { slot = previous; }
    } restore{m_step, m_step};
    m_step = &step;
    stmt_exec_outcome outcome = _stmt->exec(*this, _should_stop);
    if (outcome.is_ok() && step.compare) {
        if (_should_stop())
            outcome = stmt_exec_outcome::make_stopped();
        else {
            cv::Mat after;
            if (!capture_screen(&after, _should_stop))
                outcome = _should_stop()
                              ? stmt_exec_outcome::make_stopped()
                              : stmt_exec_outcome::make_error(
                                    "post-action screencap failed", true);
        }
    }
    step.ok = outcome.is_ok() ||
              outcome.kind == stmt_exec_outcome::tag::returned ||
              outcome.kind == stmt_exec_outcome::tag::break_loop;
    step.value = outcome.value;
    if (outcome.kind == stmt_exec_outcome::tag::stopped)
        outcome.error_code = "cancelled";
    else if (!step.ok && outcome.error_code.empty())
        outcome.error_code = outcome.device  ? "device_error"
                             : outcome.fatal ? "script_fatal"
                                             : "script_failed";
    step.error_code = outcome.error_code;
    step.message = outcome.message;
    step.elapsed_ms = std::chrono::duration<double, std::milli>(
                          std::chrono::steady_clock::now() - started)
                          .count();
    try {
        m_audit->record(step);
    } catch (const std::exception &ex) {
        automation_log::emit("[ccat] replay audit failed: " +
                             std::string(ex.what()));
        return stmt_exec_outcome::make_error(ex.what(), false, true,
                                             "storage_error");
    }
    return outcome;
}

stmt_exec_outcome
BlockStmt::exec(CcatInterpreter &_interp,
                const std::function<bool()> &_should_stop) const {
    for (const auto &child : body) {
        stmt_exec_outcome o = _interp.exec_stmt(child.get(), _should_stop);
        if (!o.is_ok()) {
            return o;
        }
    }
    return stmt_exec_outcome::make_ok();
}

stmt_exec_outcome BreakStmt::exec(CcatInterpreter &,
                                  const std::function<bool()> &) const {
    return stmt_exec_outcome::make_break();
}

stmt_exec_outcome ReturnStmt::exec(CcatInterpreter &,
                                   const std::function<bool()> &) const {
    return stmt_exec_outcome::make_returned(value);
}

stmt_exec_outcome
HomeStmt::exec(CcatInterpreter &_interp,
               const std::function<bool()> &_should_stop) const {
    return outcome_from_opt(_interp.home_impl(_should_stop));
}

stmt_exec_outcome
DebugStmt::exec(CcatInterpreter &_interp,
                const std::function<bool()> & /*_should_stop*/) const {
    _interp.m_match_debug_enabled = enabled;
    automation_log::emit(std::string("[ccat] $Debug ") +
                         (enabled ? "On" : "Off"));
    return stmt_exec_outcome::make_ok();
}

stmt_exec_outcome
RunStmt::exec(CcatInterpreter &_interp,
              const std::function<bool()> &_should_stop) const {
    const std::filesystem::path abs =
        resolve_script_path_from(_interp.m_images_base, script_rel);
    std::error_code ec;
    const std::filesystem::path home =
        std::filesystem::weakly_canonical(_interp.m_cfg->config_home, ec);
    if (!ec && abs.filename() == "main.ccat" &&
        abs.parent_path().parent_path() == home) {
        const std::string bundle = abs.parent_path().filename().string();
        if (const auto why = graph_blocked(_interp.m_graph_limit, bundle)) {
            return stmt_exec_outcome::make_error(
                "run " + bundle + ": " + *why, false, true);
        }
        const bundle_tag tag = bundle_tags(home, bundle);
        if (!tag.edge_of.empty()) {
            const loaded_graph loaded = load_graph(
                std::filesystem::path(_interp.m_cfg->config_home), tag.edge_of);
            if (!loaded.ok) {
                return stmt_exec_outcome::make_error("run " + bundle + ": " +
                                                     loaded.error);
            }
            const auto edge = std::find_if(
                loaded.graph.edges.begin(), loaded.graph.edges.end(),
                [&](const graph_edge &_e) { return _e.script == bundle; });
            const nav_result got = run_edge(
                loaded.graph, *edge,
                _interp.graph_io(tag.edge_of, _should_stop));
            if (got.stopped) {
                return stmt_exec_outcome::make_stopped();
            }
            if (!got.ok) {
                return stmt_exec_outcome::make_error(got.message, got.device,
                                                     got.fatal, got.error_code);
            }
            return stmt_exec_outcome::make_ok();
        }
        if (!tag.action_of.empty()) {
            const loaded_graph loaded = load_graph(
                std::filesystem::path(_interp.m_cfg->config_home),
                tag.action_of);
            if (!loaded.ok) {
                return stmt_exec_outcome::make_error("run " + bundle + ": " +
                                                     loaded.error);
            }
            const auto action = std::find_if(
                loaded.graph.actions.begin(), loaded.graph.actions.end(),
                [&](const graph_action &_a) { return _a.script == bundle; });
            const nav_result got = run_action(
                loaded.graph, *action,
                _interp.graph_io(tag.action_of, _should_stop));
            if (got.stopped) {
                return stmt_exec_outcome::make_stopped();
            }
            if (!got.ok) {
                return stmt_exec_outcome::make_error(got.message, got.device,
                                                     got.fatal, got.error_code);
            }
            return stmt_exec_outcome::make_ok();
        }
    }
    bool value = true;
    stmt_exec_outcome o = outcome_from_opt(
        _interp.run_script_impl(script_rel, _should_stop, &value));
    // A callee that answered false is not a failure: the caller carries on, and
    // only an `if` / `while` reads the answer. `message` is left empty on
    // purpose -- nothing prints it, because the interpreter logs nothing; the
    // answer is the only thing that travels.
    if (o.is_ok() && !value) {
        o.value = false;
    }
    return o;
}

stmt_exec_outcome
TapStmt::exec(CcatInterpreter &_interp,
              const std::function<bool()> &_should_stop) const {
    return outcome_from_opt(_interp.tap_image(image_path, _should_stop));
}

stmt_exec_outcome
WaitStmt::exec(CcatInterpreter &_interp,
               const std::function<bool()> &_should_stop) const {
    return outcome_from_opt(cooperative_sleep_ms(milliseconds, _should_stop));
}

stmt_exec_outcome
LogStmt::exec(CcatInterpreter &_interp,
              const std::function<bool()> & /*_should_stop*/) const {
    automation_log::emit(std::string(automation_log::k_script_log_tag) + message);
    return stmt_exec_outcome::make_ok();
}

stmt_exec_outcome
IfStmt::exec(CcatInterpreter &_interp,
             const std::function<bool()> &_should_stop) const {
    // The condition is its own statement: it runs either way, and a failure picks
    // `else` instead of stopping the script. Every failure is false here, which is
    // the whole point of writing one in this position -- and what keeps a bare
    // `tap` hard.
    //
    // `stopped` has to pass through: a user who stopped the script must not be
    // routed into `else` and have it carry on. The other three tags cannot arrive
    // from these statements.
    const stmt_exec_outcome o = _interp.exec_stmt(action.get(), _should_stop);
    if (o.kind == stmt_exec_outcome::tag::stopped) {
        return o;
    }
    // A device failure is not a screen state: let it stop the script rather than
    // read it as `false` and take `else`.
    if (o.kind == stmt_exec_outcome::tag::error && (o.device || o.fatal)) {
        return o;
    }
    // `o.value` is what a `run` that answered false -- or a `has` that did not
    // find its template -- carries, so `if (run("check.ccat"))` reads the callee's
    // answer.
    const Stmt *branch =
        (o.is_ok() && o.value) ? then_branch.get() : else_branch.get();
    return _interp.exec_stmt(branch, _should_stop);
}

stmt_exec_outcome
HasStmt::exec(CcatInterpreter &_interp,
              const std::function<bool()> &_should_stop) const {
    bool found = false;
    if (!_interp.image_matches(image_path, _should_stop, &found)) {
        if (_should_stop()) {
            return stmt_exec_outcome::make_stopped();
        }
        // A device failure rather than a screen state, so it is tagged: the
        // condition slot lets it through instead of reading it as `false`.
        return stmt_exec_outcome::make_error("has: screencap failed",
                                             /*_device=*/true);
    }
    // A missing or unreadable template is a plain `false` -- exactly what the old
    // bare-string condition meant.
    return stmt_exec_outcome::make_ok(found);
}

stmt_exec_outcome
AskStmt::exec(CcatInterpreter &_interp,
              const std::function<bool()> &_should_stop) const {
    if (_should_stop()) {
        return stmt_exec_outcome::make_stopped();
    }
    const ask_result answer = _interp.ask(message);
    if (!answer.value) {
        // Fatal, not false: a question nobody answered is not a screen state,
        // and guessing a branch here is the one mistake this statement exists
        // to prevent.
        return stmt_exec_outcome::make_error(
            answer.error.empty() ? "ask: no answer" : answer.error,
            /*_device=*/false, /*_fatal=*/true);
    }
    return stmt_exec_outcome::make_ok(*answer.value);
}

stmt_exec_outcome
SwipeTemplatesStmt::exec(CcatInterpreter &_interp,
                         const std::function<bool()> &_should_stop) const {
    return outcome_from_opt(_interp.swipe_templates_impl(
        from_image_path, to_image_path, _should_stop));
}

stmt_exec_outcome
TapAtStmt::exec(CcatInterpreter &_interp,
                const std::function<bool()> &_should_stop) const {
    return outcome_from_opt(_interp.tap_at_impl(nx, ny, _should_stop));
}

stmt_exec_outcome
TapOffsetStmt::exec(CcatInterpreter &_interp,
                    const std::function<bool()> &_should_stop) const {
    return outcome_from_opt(
        _interp.tap_offset_impl(image_path, dx, dy, _should_stop));
}

stmt_exec_outcome
SwipeAtStmt::exec(CcatInterpreter &_interp,
                  const std::function<bool()> &_should_stop) const {
    return outcome_from_opt(
        _interp.swipe_at_impl(x1, y1, x2, y2, _should_stop));
}

stmt_exec_outcome
WaitUntilStmt::exec(CcatInterpreter &_interp,
                    const std::function<bool()> &_should_stop) const {
    return outcome_from_opt(
        _interp.wait_until_impl(image_path, timeout_ms, _should_stop));
}

stmt_exec_outcome
DoWhileStmt::exec(CcatInterpreter &_interp,
                  const std::function<bool()> &_should_stop) const {
    if (!body) {
        return stmt_exec_outcome::make_ok();
    }
    for (int iter = 0;; ++iter) {
        if (iter >= k_do_while_max_iters) {
            return stmt_exec_outcome::make_error(
                "do_while: iteration limit exceeded");
        }
        if (_should_stop()) {
            return stmt_exec_outcome::make_stopped();
        }
        stmt_exec_outcome body_o = _interp.exec_stmt(body.get(), _should_stop);
        if (body_o.kind == stmt_exec_outcome::tag::break_loop) {
            return stmt_exec_outcome::make_ok();
        }
        if (!body_o.is_ok()) {
            return body_o;
        }

        // The same soft-failure contract `if` has: the condition runs either
        // way, failing only ends the loop, and `stopped` still passes through.
        // No logging either.
        bool again = false;
        if (condition_action) {
            const stmt_exec_outcome o =
                _interp.exec_stmt(condition_action.get(), _should_stop);
            if (o.kind == stmt_exec_outcome::tag::stopped) {
                return o;
            }
            // Same device check as `if`: a broken device is not a screen state,
            // so the loop stops instead of quietly ending. `fatal` rides the
            // same rule for `ask` that nobody answered.
            if (o.kind == stmt_exec_outcome::tag::error &&
                (o.device || o.fatal)) {
                return o;
            }
            again = o.is_ok() && o.value;
        } else {
            // The parser guarantees exactly one of the two is set.
            again = *condition_literal;
        }
        if (!again) {
            return stmt_exec_outcome::make_ok();
        }
    }
}

stmt_exec_outcome
LoopStmt::exec(CcatInterpreter &_interp,
               const std::function<bool()> &_should_stop) const {
    if (!body) {
        return stmt_exec_outcome::make_ok();
    }
    for (int i = 0; i < repetitions; ++i) {
        if (_should_stop()) {
            return stmt_exec_outcome::make_stopped();
        }
        stmt_exec_outcome o = _interp.exec_stmt(body.get(), _should_stop);
        if (o.kind == stmt_exec_outcome::tag::break_loop) {
            return stmt_exec_outcome::make_ok();
        }
        if (!o.is_ok()) {
            return o;
        }
    }
    return stmt_exec_outcome::make_ok();
}

automation_cycle_result
CcatInterpreter::run(const Program &_program,
                     const std::function<bool()> &_should_stop) {
    automation_cycle_result r{};
    m_step_id = 0;
    m_audit.reset();
    if (m_cfg->replay.enabled && !m_cfg->library_root().empty()) {
        try {
            m_audit = std::make_unique<replay_audit>(
                m_cfg->project_root() / "logs/replay", m_cfg->replay.keep_runs,
                static_cast<unsigned long long>(m_cfg->replay.max_run_mb) *
                    1024 * 1024);
            r.audit_path = m_audit->path().string();
            automation_log::emit("[ccat] replay audit " + r.audit_path);
        } catch (const std::exception &ex) {
            r.error_code = "storage_error";
            r.message = ex.what();
            return r;
        }
    }
    const auto complete = [&] {
        if (m_audit) {
            try {
                m_audit->finish(r.ok, r.error_code, r.message);
            } catch (const std::exception &ex) {
                r.ok = false;
                r.error_code = "storage_error";
                r.message = ex.what();
            }
        }
        return r;
    };
    const bool pushed_entry = !m_script_path.empty();
    std::error_code ec;
    const std::filesystem::path entry =
        std::filesystem::weakly_canonical(m_script_path, ec);
    if (pushed_entry) {
        m_run_stack.push_back(ec ? m_script_path : entry);
    }

    struct pop_guard {
        std::vector<std::filesystem::path> &stack;
        bool active;
        ~pop_guard() {
            if (active) {
                stack.pop_back();
            }
        }
    } guard{m_run_stack, pushed_entry};

    stmt_exec_outcome o;
    try {
        o = exec_program_stmts(_program, _should_stop);
    } catch (const std::exception &ex) {
        o = stmt_exec_outcome::make_error(ex.what(), false, true,
                                          "script_fatal");
    }

    if (o.kind == stmt_exec_outcome::tag::returned || o.is_ok()) {
        // The answer lands on `ok`, so `automation_cycle_result` keeps its two
        // fields and every existing consumer -- `run_script`, the scheduled
        // task, `[console] ok=...` -- reports a false answer without a new one.
        r.ok = o.value;
        if (!o.value) r.error_code = "script_false";
        r.message = o.value ? "ok" : std::string("the script returned false");
        return complete();
    }
    r.ok = false;
    r.error_code = o.kind == stmt_exec_outcome::tag::stopped ? "cancelled"
                   : !o.error_code.empty()                   ? o.error_code
                   : o.device                                ? "device_error"
                   : o.fatal                                 ? "script_fatal"
                                                             : "script_failed";
    r.message = o.message.empty() ? std::string("error") : std::move(o.message);
    return complete();
}

bundle_run
CcatInterpreter::run_graph_bundle(const std::string &_bundle,
                                  const std::function<bool()> &_should_stop) {
    bundle_run ran;
    if (_should_stop()) {
        ran.stopped = true;
        return ran;
    }
    if (!safe_leaf_name(_bundle)) {
        ran.failed = true;
        ran.message = "\"" + _bundle + "\" is not a bundle name";
        return ran;
    }
    const std::filesystem::path main = std::filesystem::path(m_cfg->config_home) /
                                       _bundle / "main.ccat";
    bool value = true;
    // Held for the whole callee, including anything it `run()`s, so none of
    // them can start a second navigation.
    const bool was_in_graph = m_in_graph_script;
    m_in_graph_script = true;
    const std::optional<action_failure> err =
        run_script_impl(main.string(), _should_stop, &value);
    m_in_graph_script = was_in_graph;
    if (err) {
        if (err->message == "stopped") {
            ran.stopped = true;
        } else {
            ran.failed = true;
            ran.message = err->message;
            ran.device = err->device;
            ran.fatal = err->fatal;
            ran.error_code = err->error_code;
        }
        return ran;
    }
    if (!value) {
        ran.failed = true;
        ran.message = "returned false";
    }
    return ran;
}

anchor_check
CcatInterpreter::check_anchor(const std::string &_bundle, const cv::Mat &_frame,
                              const std::function<bool()> &_should_stop) {
    struct restore {
        CcatInterpreter &interp;
        const cv::Mat *frame;
        bool in_graph;
        ~restore() {
            interp.m_frame = frame;
            interp.m_in_graph_script = in_graph;
        }
    } guard{*this, m_frame, m_in_graph_script};
    if (!safe_leaf_name(_bundle)) {
        return {false, "\"" + _bundle + "\" is not a bundle name"};
    }
    m_frame = &_frame;
    m_in_graph_script = true;
    const std::filesystem::path main = std::filesystem::path(m_cfg->config_home) /
                                       _bundle / "main.ccat";
    bool value = true;
    const std::optional<action_failure> err =
        run_script_impl(main.string(), _should_stop, &value);
    if (err) {
        return {false, err->message, err->device, err->fatal, err->error_code};
    }
    return {value, {}};
}

nav_io CcatInterpreter::graph_io(const std::string &_graph,
                                 const std::function<bool()> &_should_stop) {
    nav_io io;
    io.capture = [this, _should_stop](cv::Mat *_out) {
        return capture_screen(_out, _should_stop);
    };
    io.should_stop = _should_stop;
    io.check = [this, _graph, _should_stop](const anchor_def &_a,
                                            const cv::Mat &_frame) {
        return check_anchor(_graph + "." + _a.id, _frame, _should_stop);
    };
    io.log = [](const std::string &_line) {
        automation_log::emit(std::string(automation_log::k_script_log_tag) +
                             _line);
    };
    io.run_bundle = [this, _should_stop](const std::string &_bundle) {
        return run_graph_bundle(_bundle, _should_stop);
    };
    return io;
}

nav_result CcatInterpreter::navigate_to(const screen_graph &_graph, const std::string &_target,
                                       const std::function<bool()> &_should_stop, nav_limits _limits) {
    return navigate(_graph, _target, graph_io(_graph.name, _should_stop), _limits);
}

locate_hit
CcatInterpreter::locate_frame(const std::string &_graph, const cv::Mat &_frame,
                              const std::function<bool()> &_should_stop,
                              std::string *_err) {
    const scanned_graph scanned =
        scan_graph(std::filesystem::path(m_cfg->config_home), _graph);
    if (!scanned.exists) {
        locate_hit hit;
        hit.kind = locate_kind::error;
        *_err = "graph \"" + _graph + "\" does not exist";
        hit.detail = *_err;
        return hit;
    }
    return locate(scanned.graph, graph_io(_graph, _should_stop).check, _frame);
}

stmt_exec_outcome
GotoStmt::exec(CcatInterpreter &_interp,
               const std::function<bool()> &_should_stop) const {
    if (_interp.m_in_graph_script) {
        return stmt_exec_outcome::make_error("goto inside a graph script");
    }
    std::string graph_name;
    std::string anchor;
    if (!split_anchor_ref(target, &graph_name, &anchor)) {
        return stmt_exec_outcome::make_error(
            "goto target must be \"graph:anchor\"");
    }
    if (const auto why = graph_blocked(_interp.m_graph_limit, graph_name)) {
        // Fatal: an `if` must not read a refusal as "not here" and carry on.
        return stmt_exec_outcome::make_error("goto: " + *why, false, true);
    }
    const loaded_graph loaded = load_graph(
        std::filesystem::path(_interp.m_cfg->config_home), graph_name);
    if (!loaded.ok) {
        return stmt_exec_outcome::make_error(loaded.error);
    }
    const nav_result got = _interp.navigate_to(loaded.graph, anchor, _should_stop);
    if (got.stopped) {
        return stmt_exec_outcome::make_stopped();
    }
    if (!got.ok) {
        return stmt_exec_outcome::make_error(got.message, got.device, got.fatal,
                                             got.error_code);
    }
    return stmt_exec_outcome::make_ok();
}

stmt_exec_outcome
AtStmt::exec(CcatInterpreter &_interp,
             const std::function<bool()> &_should_stop) const {
    std::string graph_name;
    std::string anchor;
    if (!split_anchor_ref(target, &graph_name, &anchor)) {
        return stmt_exec_outcome::make_error(
            "at target must be \"graph:anchor\"");
    }
    if (const auto why = graph_blocked(_interp.m_graph_limit, graph_name)) {
        return stmt_exec_outcome::make_error("at: " + *why, false, true);
    }
    const loaded_graph loaded = load_graph(
        std::filesystem::path(_interp.m_cfg->config_home), graph_name);
    if (!loaded.ok) {
        return stmt_exec_outcome::make_error(loaded.error);
    }
    cv::Mat frame;
    if (!_interp.capture_screen(&frame, _should_stop)) {
        if (_should_stop()) {
            return stmt_exec_outcome::make_stopped();
        }
        return stmt_exec_outcome::make_error("at: screencap failed",
                                             /*_device=*/true);
    }
    const locate_hit hit =
        locate(loaded.graph,
               _interp.graph_io(graph_name, _should_stop).check, frame);
    if (hit.kind == locate_kind::error || hit.kind == locate_kind::ambiguous) {
        return stmt_exec_outcome::make_error("at " + target + " " + hit.detail,
                                             hit.device, hit.fatal,
                                             hit.error_code);
    }
    const bool here = hit.id == anchor && (hit.kind == locate_kind::page ||
                                           hit.kind == locate_kind::transient ||
                                           hit.kind == locate_kind::interrupt);
    return stmt_exec_outcome::make_ok(here);
}

} // namespace campcat::ccat_lang
