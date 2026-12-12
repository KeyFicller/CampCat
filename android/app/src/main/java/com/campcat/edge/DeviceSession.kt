package com.campcat.edge

import java.util.concurrent.CompletableFuture
import java.util.concurrent.ExecutionException
import java.util.concurrent.Executor
import java.util.concurrent.TimeUnit
import java.util.concurrent.TimeoutException
import java.util.concurrent.atomic.AtomicReference

internal data class DisplayGeometry(val id: Int, val rotation: Int, val width: Int, val height: Int)

internal data class WindowBounds(val left: Int, val top: Int, val right: Int, val bottom: Int) {
    fun contains(x: Int, y: Int) = x in left until right && y in top until bottom

    fun fits(display: DisplayGeometry) =
        left >= 0 && top >= 0 && right > left && bottom > top &&
            right <= display.width && bottom <= display.height

    fun intersectsLine(x1: Int, y1: Int, x2: Int, y2: Int): Boolean {
        if (maxOf(x1, x2) < left || minOf(x1, x2) >= right ||
            maxOf(y1, y2) < top || minOf(y1, y2) >= bottom
        ) return false
        // The rectangles' axes were checked above. The remaining separating axis
        // is perpendicular to the gesture line.
        val dx = (x2 - x1).toLong()
        val dy = (y2 - y1).toLong()
        fun side(x: Int, y: Int) = dx * (y - y1) - dy * (x - x1)
        val a = side(left, top)
        val b = side(right, top)
        val c = side(left, bottom)
        val d = side(right, bottom)
        return minOf(a, b, c, d) <= 0 && maxOf(a, b, c, d) >= 0
    }
}

internal data class DeviceState(
    val authorized: Boolean,
    val unlocked: Boolean,
    val packageName: String?,
    val windowId: Int,
    val display: DisplayGeometry?,
    val windowBounds: WindowBounds?,
    val floatingControls: WindowBounds? = null,
)

internal data class CapturedFrame(
    @JvmField val width: Int,
    @JvmField val height: Int,
    @JvmField val argb: IntArray,
) {
    @JvmField var excludedControls: IntArray? = null
}

internal data class Gesture(
    val displayId: Int, val x1: Int, val y1: Int, val x2: Int, val y2: Int, val durationMs: Int,
)

internal enum class DeviceFailure(val code: String, val description: String) {
    STOPPED("cancelled", "已停止"),
    UNAVAILABLE("device_unavailable", "无障碍服务不可用"),
    LOCKED("device_locked", "屏幕已锁定或熄灭"),
    TARGET_TIMEOUT("target_timeout", "等待目标应用进入前台超时"),
    TARGET_CHANGED("target_changed", "已离开目标应用"),
    DISPLAY_CHANGED("display_changed", "屏幕方向或尺寸已变化"),
    WINDOW_UNAVAILABLE("window_unavailable", "默认屏幕上的目标窗口不可操作"),
    FRAME_CHANGED("frame_changed", "当前窗口与最近截图不一致"),
    CONTROLS_IN_WAY("controls_in_way", "操作位置被悬浮窗挡住，请移动后重试"),
    CAPTURE_FAILED("capture_failed", "系统未能截取当前屏幕"),
    CAPTURE_TIMEOUT("capture_timeout", "等待新截图超时"),
    BLANK_CAPTURE("capture_blank", "游戏截图为空，请等待画面恢复"),
    GESTURE_CANCELLED("gesture_cancelled", "系统取消了触控操作"),
}

internal sealed interface CaptureResult {
    data class Image(val frame: CapturedFrame) : CaptureResult
    data object Throttled : CaptureResult
    data object Blank : CaptureResult
    data class Failed(val reason: DeviceFailure = DeviceFailure.CAPTURE_FAILED) : CaptureResult
}

internal interface DeviceBackend {
    fun snapshot(): DeviceState
    fun screenshot(displayId: Int, reply: (CaptureResult) -> Unit)
    fun gesture(gesture: Gesture, reply: (Boolean) -> Unit)
}

/** The worker awaits requests. The frame and display identity belong to the main thread. */
internal class DeviceSession(
    val targetPackage: String,
    private val backend: DeviceBackend,
    private val main: Executor,
) {
    private val interruption = AtomicReference<DeviceFailure?>()
    private var initialWindow: DeviceState? = null
    private var observedWindow: DeviceState? = null
    private var windowRevision = 0L
    private var lastFrame: DeviceState? = null

    val failure: DeviceFailure? get() = interruption.get()
    var completedGestures: Int = 0
        private set

    fun shouldStop(): Boolean = failure != null

    fun stop(reason: DeviceFailure = DeviceFailure.STOPPED) {
        interruption.compareAndSet(null, reason)
    }

    fun awaitTarget(timeoutMs: Int): Boolean {
        val deadline = deadline(timeoutMs)
        var observed: DeviceState? = null
        while (timeLeft(deadline) > 0 && !shouldStop()) {
            val ready = onMain<Boolean>(deadline) { finish ->
                val state = backend.snapshot()
                when {
                    !state.authorized -> stop(DeviceFailure.UNAVAILABLE)
                    !state.unlocked -> stop(DeviceFailure.LOCKED)
                    state.packageName == targetPackage && state.display != null &&
                        state.windowBounds?.fits(state.display) == true -> {
                        // Wait for the target and its controls to settle after an app or display change.
                        if (state == observed) initialWindow = state
                        observed = state
                    }
                    else -> observed = null
                }
                finish(initialWindow != null)
            }
            if (ready == true) return !shouldStop()
            pause(deadline, 100)
        }
        stop(DeviceFailure.TARGET_TIMEOUT)
        return false
    }

    fun observe() {
        if (initialWindow != null && !shouldStop()) checkedState()
    }

    fun templateScale(referenceWidth: Int, referenceHeight: Int): Double {
        require(referenceWidth > 0 && referenceHeight > 0)
        val bounds = checkNotNull(initialWindow?.windowBounds)
        val width = bounds.right - bounds.left
        val height = bounds.bottom - bounds.top
        return minOf(width.toDouble() / referenceWidth, height.toDouble() / referenceHeight)
    }

    fun pageCacheScope(): DeviceState? = initialWindow.takeUnless { shouldStop() }

    /** The worker consumes the pixels before requesting the next capture. */
    fun capture(timeoutMs: Int): CapturedFrame? {
        val deadline = deadline(timeoutMs)
        var sawBlank = false
        while (timeLeft(deadline) > 0 && !shouldStop()) {
            val result = onMain<CaptureResult>(deadline) { finish ->
                lastFrame = null
                val before = checkedState()
                if (before != null) {
                    val revision = windowRevision
                    backend.screenshot(checkNotNull(before.display).id) captureReply@{ response ->
                        if (response is CaptureResult.Image && !shouldStop()) {
                            val frame = response.frame
                            val after = checkedState()
                            if (after == before && revision == windowRevision &&
                                frame.width == before.display.width &&
                                frame.height == before.display.height &&
                                frame.width.toLong() * frame.height == frame.argb.size.toLong()
                            ) {
                                val bounds = checkNotNull(before.windowBounds)
                                if (!hasImageDetail(frame, bounds, before.floatingControls)) {
                                    finish(CaptureResult.Blank)
                                    return@captureReply
                                }
                                maskOutsideWindow(frame, bounds)
                                before.floatingControls?.let { maskControls(frame, it) }
                                frame.excludedControls = before.floatingControls?.let {
                                    intArrayOf(it.left, it.top, it.right, it.bottom)
                                }
                                lastFrame = before
                            } else {
                                stop(DeviceFailure.FRAME_CHANGED)
                            }
                        }
                        finish(response)
                    }
                }
            }
            if (shouldStop()) return null
            when (result) {
                is CaptureResult.Image -> return result.frame
                is CaptureResult.Failed -> {
                    stop(result.reason)
                    return null
                }
                CaptureResult.Throttled -> pause(deadline, 100)
                CaptureResult.Blank -> {
                    sawBlank = true
                    pause(deadline, 100)
                }
                null -> break
            }
        }
        stop(if (sawBlank) DeviceFailure.BLANK_CAPTURE else DeviceFailure.CAPTURE_TIMEOUT)
        return null
    }

    fun gesture(x1: Int, y1: Int, x2: Int, y2: Int, durationMs: Int): Boolean {
        if (durationMs !in 1..60_000) {
            stop(DeviceFailure.GESTURE_CANCELLED)
            return false
        }
        val completed = onMain<Boolean>(deadline(durationMs + 2_000)) { finish ->
            val current = checkedState()
            if (current != null) {
                val geometry = checkNotNull(current.display)
                val bounds = checkNotNull(current.windowBounds)
                if (current != lastFrame || !bounds.contains(x1, y1) || !bounds.contains(x2, y2)) {
                    stop(DeviceFailure.FRAME_CHANGED)
                } else if (current.floatingControls?.intersectsLine(x1, y1, x2, y2) == true) {
                    stop(DeviceFailure.CONTROLS_IN_WAY)
                } else {
                    lastFrame = null
                    if (!shouldStop()) {
                        backend.gesture(Gesture(geometry.id, x1, y1, x2, y2, durationMs)) { success ->
                            finish(success && checkedState() != null)
                        }
                    }
                }
            }
        }
        if (completed == true && !shouldStop()) {
            completedGestures++
            return true
        }
        stop(DeviceFailure.GESTURE_CANCELLED)
        return false
    }

    private fun checkedState(): DeviceState? {
        if (shouldStop()) return null
        val state = backend.snapshot()
        val geometry = state.display
        val bounds = state.windowBounds
        val reason = when {
            !state.authorized -> DeviceFailure.UNAVAILABLE
            !state.unlocked -> DeviceFailure.LOCKED
            state.packageName != targetPackage -> DeviceFailure.TARGET_CHANGED
            geometry == null || geometry != initialWindow?.display -> DeviceFailure.DISPLAY_CHANGED
            bounds == null || !bounds.fits(geometry) ||
                state.floatingControls?.fits(geometry) == false -> DeviceFailure.WINDOW_UNAVAILABLE
            else -> {
                if (state != observedWindow) {
                    observedWindow = state
                    windowRevision++
                    lastFrame = null
                }
                return state
            }
        }
        stop(reason)
        return null
    }

    private fun maskOutsideWindow(frame: CapturedFrame, bounds: WindowBounds) {
        if (bounds == WindowBounds(0, 0, frame.width, frame.height)) return
        for (y in 0 until frame.height) {
            val row = y * frame.width
            if (y in bounds.top until bounds.bottom) {
                frame.argb.fill(0xff000000.toInt(), row, row + bounds.left)
                frame.argb.fill(0xff000000.toInt(), row + bounds.right, row + frame.width)
            } else {
                frame.argb.fill(0xff000000.toInt(), row, row + frame.width)
            }
        }
    }

    private fun hasImageDetail(frame: CapturedFrame, bounds: WindowBounds, controls: WindowBounds?): Boolean {
        var firstColor = -1
        for (y in bounds.top until bounds.bottom) {
            val row = y * frame.width
            for (x in bounds.left until bounds.right) {
                if (controls?.contains(x, y) == true) continue
                val color = frame.argb[row + x] and 0x00ffffff
                if (firstColor == -1) firstColor = color
                if (color != firstColor) return true
            }
        }
        return false
    }

    private fun maskControls(frame: CapturedFrame, bounds: WindowBounds) {
        for (y in bounds.top until bounds.bottom) {
            val row = y * frame.width
            frame.argb.fill(0xff000000.toInt(), row + bounds.left, row + bounds.right)
        }
    }

    private fun <T : Any> onMain(deadline: Long, begin: ((T) -> Unit) -> Unit): T? {
        val result = CompletableFuture<T>()
        try {
            main.execute {
                if (!result.isDone && !shouldStop() && timeLeft(deadline) > 0) {
                    try {
                        begin { result.complete(it) }
                    } catch (failure: RuntimeException) {
                        result.completeExceptionally(failure)
                    }
                }
            }
            while (!shouldStop()) {
                val remaining = minOf(timeLeft(deadline), TimeUnit.MILLISECONDS.toNanos(40))
                if (remaining <= 0) return null
                try {
                    return result.get(remaining, TimeUnit.NANOSECONDS)
                } catch (_: TimeoutException) {
                    // Check cancellation even if the platform never returns a callback.
                }
            }
        } catch (_: InterruptedException) {
            Thread.currentThread().interrupt()
            stop()
        } catch (_: ExecutionException) {
            stop(DeviceFailure.UNAVAILABLE)
        } finally {
            result.cancel(false)
        }
        return null
    }

    private fun pause(deadline: Long, millis: Int) {
        val remaining = minOf(timeLeft(deadline), TimeUnit.MILLISECONDS.toNanos(millis.toLong()))
        if (remaining <= 0 || shouldStop()) return
        try {
            TimeUnit.NANOSECONDS.sleep(remaining)
        } catch (_: InterruptedException) {
            Thread.currentThread().interrupt()
            stop()
        }
    }

    private fun deadline(millis: Int) = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(millis.toLong())
    private fun timeLeft(deadline: Long) = deadline - System.nanoTime()
}
