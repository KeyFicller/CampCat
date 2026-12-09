#include "core/script/bundle_runtime.h"

#include "ccat_driver/ccat_program_runner.h"
#include "core/app_config.h"
#include "core/script/bundle_store.h"
#include "core/script/ccat_bundle.h"
#include "core/script/ccat_graph.h"
#include "core/script/ccat_parser.h"

#include <filesystem>
#include <fstream>
#include <iterator>
#include <string>
#include <system_error>
#include <utility>

namespace campcat::ccat_lang {

automation_cycle_result
run_saved_bundle(adb_api &_device, const app_config &_cfg,
                 std::string_view _graph, std::string_view _name,
                 const std::function<bool()> &_should_stop, ask_handler _ask) {
    if (_cfg.config_home.empty() || !graph_part_name(_graph)) {
        return {.message = "a library and a valid graph are required",
                .error_code = "invalid_argument"};
    }
    const auto dot = _name.find('.');
    if (!safe_leaf_name(_name) || dot == std::string_view::npos ||
        dot + 1 == _name.size()) {
        return {.message = "expected a graph-qualified bundle name",
                .error_code = "invalid_argument"};
    }
    if (const auto why = graph_blocked(_graph, _name)) {
        return {.message = *why, .error_code = "graph_mismatch"};
    }

    if (_should_stop()) {
        return {.message = "script cancelled", .error_code = "cancelled"};
    }

    try {
        const auto library = _cfg.library_root();
        if (!std::filesystem::is_directory(library)) {
            return {.message = "bundle library is not a directory",
                    .error_code = "storage_error"};
        }
        recover_bundle(library, _name);

        const auto main = bundle_main(library, _name);
        const auto script_status = std::filesystem::symlink_status(main);
        if (std::filesystem::is_symlink(script_status) ||
            std::filesystem::is_symlink(
                std::filesystem::symlink_status(main.parent_path()))) {
            return {.message = "bundle paths must not be symbolic links",
                    .error_code = "invalid_argument"};
        }
        if (!std::filesystem::exists(script_status)) {
            return {.message = "bundle has no script: " + std::string(_name),
                    .error_code = "script_missing"};
        }
        if (!std::filesystem::is_regular_file(script_status)) {
            return {.message =
                        "bundle script is not a file: " + std::string(_name),
                    .error_code = "storage_error"};
        }
        std::ifstream file(main, std::ios::binary);
        if (!file) {
            return {.message = "cannot read script for " + std::string(_name),
                    .error_code = "storage_error"};
        }
        const std::string source{std::istreambuf_iterator<char>(file),
                                 std::istreambuf_iterator<char>()};
        const auto program = parse_program(source);
        return run_ccat_program(&_device, &_cfg, main.parent_path(), main,
                                *program, _should_stop, std::move(_ask),
                                std::string(_graph));
    } catch (const parse_error &ex) {
        return {.message = "parse error (line " + std::to_string(ex.line) +
                           ", col " + std::to_string(ex.col) +
                           "): " + ex.what(),
                .error_code = "parse_error"};
    } catch (const std::system_error &ex) {
        return {.message = ex.what(), .error_code = "storage_error"};
    }
}

} // namespace campcat::ccat_lang
