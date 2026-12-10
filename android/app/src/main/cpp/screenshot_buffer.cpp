#include <android/hardware_buffer_jni.h>
#include <jni.h>

#include <cstddef>
#include <cstdint>
#include <limits>

extern "C" JNIEXPORT jboolean JNICALL
Java_com_campcat_edge_ScreenshotPixels_readSrgb(JNIEnv *_env, jobject,
                                              jobject _java_buffer, jintArray _pixels) {
    auto *buffer = AHardwareBuffer_fromHardwareBuffer(_env, _java_buffer);
    if (!buffer)
        return JNI_FALSE;
    AHardwareBuffer_Desc info{};
    AHardwareBuffer_describe(buffer, &info);
    const auto usage = info.usage & AHARDWAREBUFFER_USAGE_CPU_READ_MASK;
    const auto count = static_cast<std::uint64_t>(info.width) * info.height;
    if (info.format != AHARDWAREBUFFER_FORMAT_R8G8B8A8_UNORM ||
        info.layers != 1 || info.stride < info.width || count == 0 ||
        count > std::numeric_limits<jsize>::max() || !_pixels ||
        count != static_cast<std::uint64_t>(_env->GetArrayLength(_pixels)) || usage == 0 ||
        (info.usage & AHARDWAREBUFFER_USAGE_PROTECTED_CONTENT) != 0) {
        return JNI_FALSE;
    }

    void *mapped = nullptr;
    // The layout is known for RGBA8888. Use the pixel stride reported by
    // describe so this also works with older gralloc implementations.
    if (AHardwareBuffer_lock(buffer, usage, -1, nullptr, &mapped) != 0)
        return JNI_FALSE;
    struct unlock_buffer {
        AHardwareBuffer *buffer;
        ~unlock_buffer() { AHardwareBuffer_unlock(buffer, nullptr); }
    } lock{buffer};
    if (!mapped)
        return JNI_FALSE;

    auto *argb = static_cast<jint *>(_env->GetPrimitiveArrayCritical(_pixels, nullptr));
    if (!argb)
        return JNI_FALSE;

    const auto *rgba = static_cast<const std::uint8_t *>(mapped);
    for (std::size_t y = 0; y < info.height; ++y) {
        const auto *row = rgba + y * info.stride * 4;
        for (std::size_t x = 0; x < info.width; ++x) {
            const auto *pixel = row + x * 4;
            const auto packed = (static_cast<std::uint32_t>(pixel[3]) << 24) |
                                (static_cast<std::uint32_t>(pixel[0]) << 16) |
                                (static_cast<std::uint32_t>(pixel[1]) << 8) |
                                pixel[2];
            argb[y * info.width + x] = static_cast<jint>(packed);
        }
    }
    _env->ReleasePrimitiveArrayCritical(_pixels, argb, 0);
    return JNI_TRUE;
}
