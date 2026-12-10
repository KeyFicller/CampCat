# The gate's C++ half. One executable per unit under test; link it against
# campcat_core so tests use the same compile flags and OpenCV as the app.
add_executable(test_campcat_core cpp/test_approval_gate.cpp
                                 cpp/test_automation_log.cpp
                                 cpp/test_box_snap.cpp
                                 cpp/test_frame_stability.cpp
                                 cpp/test_bundle_store.cpp
                                 cpp/test_font_density.cpp
                                 cpp/test_frame_store.cpp
                                 cpp/test_device_task_lease.cpp
                                 cpp/test_llm_controller.cpp
                                 cpp/test_llm_memory.cpp
                                 cpp/test_ccat_anchor.cpp
                                 cpp/test_ccat_ask.cpp
                                 cpp/test_ccat_cond_action.cpp
                                 cpp/test_ccat_condition_walks.cpp
                                 cpp/test_ccat_graph.cpp
                                 cpp/test_ccat_return.cpp
                                 cpp/test_ccat_replay.cpp
                                 cpp/test_ccat_script_profile.cpp
                                 cpp/test_graph_tools.cpp
                                 cpp/test_llm_host.cpp
                                 cpp/test_llm_protocol.cpp
                                 cpp/test_llm_prompt_queue.cpp
                                 cpp/test_log_stamp.cpp
                                 cpp/test_mumu_wait.cpp
                                 cpp/test_recents_packages.cpp
                                 cpp/test_region_record.cpp
                                 cpp/test_script_bridge.cpp
                                 cpp/test_shapes.cpp
                                 cpp/test_smoke.cpp
                                 cpp/test_workspace_selection.cpp)
# `src` is on the path for `llm_tool_schema.h` alone: the tool schemas are what
# the model is handed, so asserting on them means reading the header that builds
# them, and that header is deliberately not public.
target_include_directories(test_campcat_core
                           PRIVATE ${CMAKE_SOURCE_DIR}/campcat/sources/cpp/src)
target_link_libraries(test_campcat_core PRIVATE campcat_core GTest::gtest_main)
if(NOT CMAKE_CXX_COMPILER_ID STREQUAL "GNU")
  target_sources(test_campcat_core PRIVATE cpp/test_chat_text.cpp)
  target_link_libraries(test_campcat_core PRIVATE imgui_lib imgui_markdown)
endif()

# Each TEST becomes its own ctest entry, so a failure names the case that broke
# rather than just the binary. This reads the test list by running the binary,
# so ctest has to come after a build -- `misc/scripts/test.sh` keeps that order.
include(GoogleTest)
gtest_discover_tests(test_campcat_core)
