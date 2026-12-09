# CampCat Android 运行时

`libcampcat_edge.so` 为 Android 原生技能执行库。它和桌面端共用 CCAT 解析器、解释器、图定位和 OpenCV 模板匹配代码。

## 本机交叉编译

已构建验证的组合为 macOS arm64、Android NDK r30（`30.0.16248370`）、OpenCV Android SDK 4.13.0 和 CMake 4.3.2。Android 有独立的 CMake 入口，使用 NDK 自带的 Clang 和 C++20。

从仓库根目录运行。将 `ANDROID_NDK` 和 `OPENCV_ANDROID_SDK` 设为解压后的绝对路径。

```sh
cmake -S android/app/src/main/cpp -B build/android-arm64 -G Ninja \
  -DCMAKE_TOOLCHAIN_FILE="$ANDROID_NDK/build/cmake/android.toolchain.cmake" \
  -DANDROID_ABI=arm64-v8a \
  -DANDROID_PLATFORM=android-30 \
  -DOpenCV_DIR="$OPENCV_ANDROID_SDK/sdk/native/jni" \
  -DCMAKE_BUILD_TYPE=Release
cmake --build build/android-arm64 --target campcat_edge
```

首次配置会获取仓库用于桌面和 Android 的同一版 nlohmann/json。离线配置时可用 `-DFETCHCONTENT_SOURCE_DIR_JSON=/path/to/json` 指向 v3.11.3 的检出目录。

产物路径为 `build/android-arm64/libcampcat_edge.so`。用 NDK 工具链里的 `llvm-readelf -h -d` 检查，应显示 `ELF64`、`AArch64`、`DYN`。上述构建将 OpenCV 和 C++ 运行库静态链接，动态依赖为 Android 的 `libc.so`、`libdl.so`、`liblog.so`、`libm.so` 和 `libz.so`。

## JNI 调用约定

原生入口对应 `com.campcat.edge.NativeRuntime.nativeRunBundle`。设备由后续 Android 适配层持有，在同步调用返回前保持 `adb_api` 实例有效。三个字节数组按 UTF-8 传入技能库路径、图名和包名。返回的 UTF-8 JSON 有 `ok`、`message` 和 `errorCode`。入口用于运行受信任的本地技能包。

下一阶段接入 APK、设备授权和设备适配器，再在真机上测试截图与手势。

[Android NDK 下载](https://developer.android.com/ndk/downloads) · [OpenCV 4.13.0 Android SDK](https://github.com/opencv/opencv/releases/tag/4.13.0)
