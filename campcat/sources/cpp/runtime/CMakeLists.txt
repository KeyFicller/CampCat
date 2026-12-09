include(FetchContent)

FetchContent_Declare(
  json
  GIT_REPOSITORY "https://github.com/nlohmann/json.git"
  GIT_TAG        v3.11.3
  GIT_SHALLOW    TRUE
  GIT_PROGRESS   TRUE
  GIT_SUBMODULES ""
)
FetchContent_MakeAvailable(json)

find_package(Threads REQUIRED)

add_library(campcat_runtime STATIC
  ../src/ccat_driver/ccat_program_runner.cpp
  ../src/core/app/automation_log.cpp
  ../src/core/script/bundle_runtime.cpp
  ../src/core/script/bundle_store.cpp
  ../src/core/script/ccat_bundle.cpp
  ../src/core/script/ccat_graph.cpp
  ../src/core/script/ccat_interpreter.cpp
  ../src/core/script/ccat_lexer.cpp
  ../src/core/script/ccat_parser.cpp
  ../src/core/script/replay_audit.cpp
  ../src/core/vision/frame_stability.cpp
  ../src/core/vision/template_matcher.cpp
)
set_target_properties(campcat_runtime PROPERTIES POSITION_INDEPENDENT_CODE ON)
target_compile_features(campcat_runtime PUBLIC cxx_std_20)
target_include_directories(campcat_runtime PUBLIC ../include)
target_link_libraries(campcat_runtime PUBLIC
  nlohmann_json::nlohmann_json
  opencv_core
  opencv_imgproc
  opencv_imgcodecs
  PRIVATE Threads::Threads
)
