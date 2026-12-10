#pragma once

#include "core/automation/game_automation.h"

#include <functional>
#include <string_view>

namespace campcat::ccat_lang {

/// Execute a saved bundle in the configured library and graph.
automation_cycle_result
run_saved_bundle(adb_api &_device, const app_config &_cfg,
                 std::string_view _graph, std::string_view _name,
                 const std::function<bool()> &_should_stop,
                 ask_handler _ask = {});

} // namespace campcat::ccat_lang
