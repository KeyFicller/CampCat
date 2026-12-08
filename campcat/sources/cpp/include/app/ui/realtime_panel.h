#pragma once

#include "app/shell_state.h"
#include "app/ui/activity_status.h"
#include "core/app_config.h"

/**
 * @brief Draw the RealTime pipeline page (ScreenCaptureKit -> Queue ->
 *        OpenCV/YOLO -> llama.cpp -> ADB).
 */
void realtime_panel_draw(campcat::shell_state &_st,
                         const campcat::app_config &_cfg);

/// Current activity pill for the RealTime tab.
campcat::activity_status realtime_panel_activity();

/// Stop any active capture/pipeline threads and release OpenGL preview texture.
void realtime_panel_shutdown();
