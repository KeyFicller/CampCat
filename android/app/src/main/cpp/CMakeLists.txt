cmake_minimum_required(VERSION 3.20)
project(campcat_edge LANGUAGES CXX)

find_package(OpenCV REQUIRED COMPONENTS core imgproc imgcodecs)
add_subdirectory(../../../../../campcat/sources/cpp/runtime campcat_runtime)

add_library(campcat_edge SHARED android_device.cpp runtime_jni.cpp screenshot_buffer.cpp)
target_link_libraries(campcat_edge PRIVATE campcat_runtime android)
target_link_options(campcat_edge PRIVATE -Wl,--no-undefined)

if(CAMPCAT_LOCAL_MODEL)
    include(FetchContent)
    set(BUILD_SHARED_LIBS OFF)
    set(LLAMA_BUILD_COMMON OFF)
    set(LLAMA_BUILD_NUMBER 6500)
    set(LLAMA_BUILD_COMMIT a7a98e0)
    set(GGML_NATIVE OFF)
    set(GGML_OPENMP OFF)
    set(GGML_LLAMAFILE OFF)
    set(GGML_CPU_REPACK OFF)
    FetchContent_Declare(llama
        URL https://codeload.github.com/ggml-org/llama.cpp/tar.gz/a7a98e0fffed794396b3fbad4dcdbbc184963645
        URL_HASH SHA256=4d78e6aa4a9124b58dff994416525294fbab2990fe905a640d4cbd26bf563a31)
    FetchContent_MakeAvailable(llama)
    # The internal APK is debug-signed, but inference still needs optimized CPU kernels.
    foreach(target IN ITEMS llama ggml ggml-base ggml-cpu)
        target_compile_options(${target} PRIVATE $<$<CONFIG:Debug>:-O3>)
    endforeach()
    add_library(campcat_llama SHARED llama_jni.cpp)
    target_compile_features(campcat_llama PRIVATE cxx_std_17)
    target_link_libraries(campcat_llama PRIVATE llama log)
    target_link_options(campcat_llama PRIVATE -Wl,--no-undefined)
endif()
