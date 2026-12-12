# CampCat Android

Android 11（API 30）及更新版本的 arm64 内测 APK。用户手选目标应用后，可以通过悬浮窗发送游戏操作请求。Android 和桌面端共用 CCAT 解释器、图定位和 OpenCV 模板匹配。

## 构建内测 APK

安装 JDK 17、Android SDK 36、Build Tools 35.0.0、CMake 3.22.1 和 NDK r30（`30.0.16248370`）。设置 `JAVA_HOME`、`ANDROID_HOME` 和 `OPENCV_ANDROID_SDK`。Gradle Wrapper 固定为 8.13。 [Android Gradle 插件的兼容版本](https://developer.android.com/build/releases/agp-8-13-0-release-notes#compatibility)

### OpenCV

内测 APK 使用 OpenCV 4.13.0 的静态 Android 构建，只包含 core、imgproc 和 imgcodecs。官方预编译包在本次 Apple Silicon 模拟器测试中执行 KleidiCV SVE2 指令时触发 `SIGILL`。以下配置关闭该路径并保留 PNG 和基础 NEON。 [OpenCV 4.13.0 源码](https://github.com/opencv/opencv/releases/tag/4.13.0)

将 `OPENCV_SOURCE` 设为 OpenCV 4.13.0 源码路径，将 `OPENCV_ANDROID_SDK` 设为安装目录。以下命令从 CampCat 仓库根目录运行。

```sh
ANDROID_NDK="$ANDROID_HOME/ndk/30.0.16248370"
CMAKE="$ANDROID_HOME/cmake/3.22.1/bin/cmake"
"$CMAKE" -S "$OPENCV_SOURCE" -B build/opencv-android -G Ninja \
  -DCMAKE_TOOLCHAIN_FILE="$ANDROID_NDK/build/cmake/android.toolchain.cmake" \
  -DANDROID_ABI=arm64-v8a -DANDROID_PLATFORM=android-30 -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_INSTALL_PREFIX="$OPENCV_ANDROID_SDK" -DBUILD_LIST=core,imgproc,imgcodecs \
  -DBUILD_SHARED_LIBS=OFF -DBUILD_JAVA=OFF -DBUILD_ANDROID_PROJECTS=OFF \
  -DBUILD_ANDROID_EXAMPLES=OFF -DBUILD_TESTS=OFF -DBUILD_PERF_TESTS=OFF \
  -DBUILD_EXAMPLES=OFF -DBUILD_OPENCV_APPS=OFF \
  -DWITH_KLEIDICV=OFF -DWITH_CAROTENE=OFF -DCPU_BASELINE=NEON -DCPU_DISPATCH= \
  -DWITH_OPENCL=OFF -DWITH_ITT=OFF -DWITH_PROTOBUF=OFF -DWITH_ADE=OFF \
  -DWITH_JASPER=OFF -DWITH_JPEG=OFF -DWITH_TIFF=OFF \
  -DWITH_WEBP=OFF -DWITH_OPENEXR=OFF -DWITH_OPENJPEG=OFF -DWITH_AVIF=OFF
"$CMAKE" --build build/opencv-android
"$CMAKE" --install build/opencv-android
```

### 技能包与 Gradle

`CAMP_CAT_PACKS` 指向已审核的技能库检出或归档目录。本次内测 APK 使用提交 `166ef04f0d13ed3093354fb376bdd839ee5dcf92`。CampCat 当前默认子模块检出包含 `demo` 图，构建内测 APK 时要显式提供含 `sanguo` 的版本。

```sh
cd android
./gradlew :app:testDebugUnitTest :app:assembleDebug \
  -PcampcatPackLibrary="$CAMP_CAT_PACKS"
```

APK 位于 `app/build/outputs/apk/debug/app-debug.apk`。构建把 `sanguo` 图脚本、模板和锚点描述放进 APK，首次运行时解压到应用私有目录。

不附带技能库时可以编译并运行测试。首次构建会获取 nlohmann/json v3.11.3。已有源码检出可用 `-PcampcatJsonSource=/path/to/json`。

### 附带端侧模型

下载 [Qwen3-1.7B Q4_K_M GGUF](https://huggingface.co/ggml-org/Qwen3-1.7B-GGUF/blob/main/Qwen3-1.7B-Q4_K_M.gguf)，并把现有 Gradle 命令加上 `-PcampcatLocalModel=/absolute/path/Qwen3-1.7B-Q4_K_M.gguf`。构建核对 GGUF 的 SHA-256，下载固定提交 `a7a98e0fffed794396b3fbad4dcdbbc184963645` 的 llama.cpp 源码，并把 CPU 推理库和未压缩的 GGUF 放进 ARM64 APK。已有对应源码的离线构建可传 `-PcampcatLlamaSource=/absolute/path/llama.cpp`。该 APK 输出到 `app/build/local-model/outputs/apk/debug/app-debug.apk`。权重由 APK 首次运行本地推理时复制到应用私有目录，所以安装后还需要约 1.28 GB 可用空间。

当前使用未微调的基础权重、Qwen3 非思考模板和 GBNF。模型可返回最终技能 ID、请求澄清或报告无匹配。

### 带分类头的端侧内测版

已验收的选包方案包含对话版 Qwen3-1.7B Q4_K_M 和与之配套的线性分类头。当前页、技能图和最近对话仍交给 llama.cpp，分类头读取两个隐藏状态完成选包。先从已验收的 NPZ 导出 Android 资源，再将两个文件一起打包。

```sh
python misc/skill_routing/export_android_reference.py /path/to/qwen3-1.7b-linear-skill-head.npz /tmp/reference-head.bin
cd android
./gradlew :app:testDebugUnitTest :app:assembleDebug \
  -PcampcatPackLibrary="$CAMP_CAT_PACKS" \
  -PcampcatLocalModel=/path/to/qwen17-dialogue-Q4_K_M.gguf \
  -PcampcatReferenceHead=/tmp/reference-head.bin
```

APK 输出到 `app/build/local-reference-118997a5f87d/outputs/apk/debug/app-debug.apk`。构建核对配套文件的 SHA-256。完整的五项已审核技能可用时，端侧模式使用该分类头。招募的费用确认仍由 MCP 在执行前处理。

悬浮窗记住最后一次确认的页面和它的缩略图指纹。下一条请求用一张新截图校验，命中就跳过全图定位，画面变化时用同一张截图重新定位。比较指纹时排除悬浮窗覆盖区域，聊天记录撑高面板时仍可命中。切换应用、锁屏、移动悬浮窗或改变屏幕方向时，缓存失效或不再匹配。执行后的页面进行完整验证。设备日志的 `CampCatLocate` 区分 `Cached locate` 和 `Full locate`。

## 手机操作

1. 在 Android 手机上安装内测 APK，打开 CampCat，按「打开无障碍设置」后启用 CampCat。悬浮窗复用此授权。 [Android 无障碍悬浮窗](https://developer.android.com/reference/android/view/accessibility/AccessibilityWindowInfo#TYPE_ACCESSIBILITY_OVERLAY)
2. 打开游戏并停在 CampCat 可以定位的页面，切回 CampCat，在「目标应用」中选择该游戏。带权重的 APK 默认用「端侧 Qwen3-1.7B」选技能。若手动选择云端模型，在「云端模型设置」中填写 OpenAI 兼容 HTTPS API 地址、模型名称和密钥。
3. 按「打开悬浮窗并授权屏幕采集」，在 Android 提示中允许采集整个屏幕。CampCat 切到目标应用，在游戏画面上显示控制面板。可按住面板标题拖动。
4. 用悬浮窗发送「打开个人战报」等请求，也可按「打开战报」快捷运行。对话可以滚动，定位、选包或执行中的状态显示在输入区下方。按住标题可拖动悬浮窗，点「−」收起，点「+」展开。运行中可按「停止」，点「×」停止并关闭悬浮窗。
5. 离开目标应用时，悬浮窗隐藏，技能停止。返回游戏后可重新运行。关闭悬浮窗或锁屏会结束屏幕采集授权。权限失效或运行中显示方向变化也会停止技能。

截图屏蔽悬浮窗和目标窗口可触控区域之外的像素。手势触及这些区域时会停止。窗口或面板位置变化会使之前的截图失效。

对话和手动运行共用进程内 MCP。模型读取当前页、技能图的页面说明、已审核导航边和已安装技能的用途。页面说明每条最多 48 字符。MCP 校验模型返回的最终技能 ID，CCAT 按已审核的有向边做 BFS，每走一跳用新截图确认位置。到达起点后执行最终技能，随后验证结果页面。

目前对话目录包含打开个人战报、信件收件箱、招募页、武将卡图鉴和招募金币武将。「打开招募页」对应 `sanguo.map-recruit`，「招募金币武将」对应 `sanguo.recruit.free`。招募脚本在免费冷却时可花费 300 铜钱，CampCat 在导航前显示确认按钮。

端侧模式下对话和推理留在设备上。云端模式发送对话、当前页面标识、候选摘要和相关技能图说明，截图和手势留在设备上。云端密钥由用户配置，保存在应用私有目录。

打包旧实验用的目标页微调权重时，传入 `-PcampcatLocalModel=/absolute/path/target-Q4_K_M.gguf` 和该文件的 `-PcampcatTargetModelSha256=<小写 SHA-256>`。后一个参数启用实验权重原有的目标页协议，并将其对话目录限制为个人战报。实验 APK 输出到 `app/build/local-model-<SHA-256 前 12 位>/outputs/apk/debug/app-debug.apk`。

CampCat 用 Android 的 MediaProjection 采集屏幕。技能每次请求只消费一张新图，Android 交付的其他画面立即释放。一次技能执行结束后断开采集输出，同一授权下可以再次启动技能。目标区域只有一种颜色时会重试截图，持续空白时停止技能。 [Android 屏幕采集](https://developer.android.com/media/grow/media-projection)

内置 `sanguo` 技能包的模板参考尺寸为 2560×1440。Android 按目标窗口的可触控尺寸等比缩放模板，大地图定位、卷轴按钮和战报标题共用该比例。识别出的点击坐标沿用手机截图的原始坐标。

预期起点为 `sanguo.map`，终点为 `sanguo.reports`。若定位错误或模板未命中，记录手机型号、系统版本、分辨率、上述包版本、CampCat 提示和动作次数。MuMu 的 Android 12L、2560×1440 环境已在目标游戏里从大地图打开个人战报，悬浮窗确认完成 1 次手势。

MuMu 启用屏幕采集后，桌面窗口可能把游戏画面转成竖向。CampCat 继续使用 Android 默认屏幕的坐标识别和执行手势。

2026-12-11 在同一 MuMu 环境关闭 Wi-Fi 并开启飞行模式后，从悬浮窗发送「打开个人战报」。内置 Qwen3-1.7B Q4_K_M 选中 `sanguo.map-reports`，MCP 确认进入 `sanguo.reports`，悬浮窗显示「已打开个人战报 · 手势 1 次」。本次本地推理耗时 8.5 秒，含模型加载，首次提取权重和页面校验另计。断网时游戏战报页仍显示加载动画。

接入技能图说明后，使用带基础权重的新 APK 在 MuMu 的联网游戏环境复测。同一句通过悬浮窗交给端侧模型，选中 `sanguo.map-reports`，MCP 校验到达后再次显示「已打开个人战报 · 手势 1 次」。ADB 用于安装和读日志，选包、截图和手势均由 APK 内部完成。

2026-12-12 在 MuMu 用端侧 Qwen3-1.7B 测通双向跨页执行。从个人战报说「打开武将卡图鉴」，经大地图和招募页进入图鉴。再从图鉴说「打开战报」，经招募页和大地图回到个人战报。两次都由悬浮窗确认完成 3 次手势。「招募金币武将」选中招募脚本并提示最多花费 300 铜钱，取消前显示 0 次手势。 [最终技能选择基线](../training_data/skill_routing/terminal-results.json)

## 开发验证

2026-12-10 在 Android 15、arm64、1080×2400 模拟器上通过悬浮窗显示、截图屏蔽、应用切换、停止和关闭检查。实测图块匹配覆盖 APK 内的圆形战报按钮模板。16 项设备会话单测通过。内测 APK 的签名、最低 API 30、arm64 原生库和个人战报技能文件已核验。

在开发机上用 `./gradlew :app:testDebugUnitTest :app:connectedDebugAndroidTest :app:assembleDebug` 跑测试和 APK 构建。JNI 仪器测试使用随机彩色模板，验证 Android ARGB 转 OpenCV BGR 后的模板匹配和点击坐标。真实系统截图与手势测试使用单独的彩色测试页面。它需要测试设备上的 CampCat 无障碍服务已开启。给仪器测试传入 `campcatRequireAccessibility=true` 时，服务缺失会报失败。

Gradle 的连接测试可能重新安装应用。在独立模拟器上，可以安装应用和测试 APK，手动运行下面的测试，再在测试开始后启用 CampCat 无障碍服务。

```sh
adb -s emulator-5554 shell am instrument -w -r \
  -e class 'com.campcat.edge.AndroidDeviceTest#authorizedServiceCapturesAndTapsFixtureThenStopsOnAppSwitch' \
  -e campcatRequireAccessibility true \
  com.campcat.edge.test/androidx.test.runner.AndroidJUnitRunner
```

### 独立构建 JNI 库

若只需要 `libcampcat_edge.so`，从仓库根目录运行下列命令。

```sh
cmake -S android/app/src/main/cpp -B build/android-arm64 -G Ninja \
  -DCMAKE_TOOLCHAIN_FILE="$ANDROID_NDK/build/cmake/android.toolchain.cmake" \
  -DANDROID_ABI=arm64-v8a -DANDROID_PLATFORM=android-30 \
  -DOpenCV_DIR="$OPENCV_ANDROID_SDK/sdk/native/jni" -DCMAKE_BUILD_TYPE=Release
cmake --build build/android-arm64 --target campcat_edge
```

用 NDK 的 `llvm-readelf -h -d` 检查 `build/android-arm64/libcampcat_edge.so`，应显示 `ELF64`、`AArch64` 和 `DYN`。
