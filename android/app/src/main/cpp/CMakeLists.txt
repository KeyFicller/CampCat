cmake_minimum_required(VERSION 3.20)
project(campcat_edge LANGUAGES CXX)

find_package(OpenCV REQUIRED COMPONENTS core imgproc imgcodecs)
add_subdirectory(../../../../../campcat/sources/cpp/runtime campcat_runtime)

add_library(campcat_edge SHARED android_device.cpp runtime_jni.cpp screenshot_buffer.cpp)
target_link_libraries(campcat_edge PRIVATE campcat_runtime android)
target_link_options(campcat_edge PRIVATE -Wl,--no-undefined)
