package com.campcat.edge

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.GestureDescription
import android.app.KeyguardManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.res.Configuration
import android.graphics.Path
import android.graphics.Point
import android.graphics.Region
import android.hardware.display.DisplayManager
import android.os.Build
import android.os.PowerManager
import android.view.Display
import android.view.WindowManager
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityWindowInfo
import java.util.concurrent.Executors

internal class CampCatAccessibilityService : AccessibilityService(), DeviceBackend {
    private var active: DeviceSession? = null
    private var controls: SkillControls? = null
    private val pageCache = PageCache()
    private val worker = Executors.newSingleThreadExecutor()
    private var screenshotPixels = IntArray(0)
    private var screenshotRequest = 0L
    private var projectionControls = false
    private val screenState = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            if (intent.action == Intent.ACTION_SCREEN_OFF) {
                pageCache.invalidate()
                active?.stop(DeviceFailure.LOCKED)
                if (projectionControls) closeControls()
                controls?.hide()
            } else {
                syncControls()
            }
        }
    }

    override fun onCreate() {
        super.onCreate()
        val filter = IntentFilter(Intent.ACTION_SCREEN_OFF).apply { addAction(Intent.ACTION_USER_PRESENT) }
        if (Build.VERSION.SDK_INT >= 33) {
            registerReceiver(screenState, filter, Context.RECEIVER_NOT_EXPORTED)
        } else {
            registerReceiver(screenState, filter)
        }
    }

    override fun onServiceConnected() {
        super.onServiceConnected()
        current = this
        notifyConnection()
    }

    fun openSession(target: String): DeviceSession? {
        if (current !== this || active != null) return null
        return DeviceSession(target, this, mainExecutor).also { active = it }
    }

    fun closeSession(session: DeviceSession) {
        if (active === session) active = null
        session.stop()
    }

    fun showControls(target: String, useProjection: Boolean = false): Boolean {
        if (current !== this || active != null) return false
        pageCache.invalidate()
        controls?.hide()
        projectionControls = useProjection
        controls = SkillControls(this, target, { startRun() }, { startRun(it) },
            { startRun(confirmedSkill = it) }, ::stopRun, ::closeControls)
        syncControls()
        return true
    }

    fun closeControls() {
        pageCache.invalidate()
        active?.stop()
        controls?.hide()
        controls = null
        if (projectionControls) stopService(Intent(this, ProjectionCaptureService::class.java))
        projectionControls = false
    }

    private fun syncControls() {
        val panel = controls ?: return
        if (!isUnlocked()) {
            pageCache.invalidate()
            panel.hide()
            return
        }
        val foreground = readForegroundWindow(panel.windowId(), panel.editing)
        if (foreground?.first == panel.target) {
            try {
                panel.show()
            } catch (_: WindowManager.BadTokenException) {
                closeControls()
            } catch (_: WindowManager.InvalidDisplayException) {
                closeControls()
            }
        } else {
            pageCache.invalidate()
            panel.hide()
        }
    }

    private fun startRun(text: String? = null, confirmedSkill: String? = null) {
        val panel = controls ?: return
        if (!panel.attached || readForegroundWindow(panel.windowId(), whileEditing = true)?.first != panel.target) return
        if (projectionControls && ProjectionCaptureService.current == null) {
            panel.render("屏幕采集未开启，请从 CampCat 重新授权。", running = false)
            return
        }
        val session = openSession(panel.target) ?: return
        if (text != null) panel.record("user", text)
        val history = if (text == null) emptyList() else panel.history()
        panel.render("正在定位游戏页面…", running = true)
        worker.execute {
            val result = try {
                if (session.awaitTarget(5_000)) runSkillRequest(applicationContext, session, history, confirmedSkill, pageCache) { message ->
                    mainExecutor.execute {
                        if (controls === panel && active === session && !session.shouldStop()) {
                            panel.render(message, running = true)
                        }
                    }
                }
                else SkillReply(session.failure?.description ?: "目标应用不可用")
            } catch (error: Exception) {
                SkillReply(error.message ?: "技能运行失败")
            }
            val gestures = session.completedGestures
            mainExecutor.execute {
                val reply = session.failure?.let { SkillReply(it.description) } ?: result
                ProjectionCaptureService.current?.cancelCapture()
                closeSession(session)
                if (controls === panel) {
                    if (text != null) {
                        panel.record("assistant", reply.text, reply.options, needsConfirmation = reply.confirmation != null)
                    }
                    panel.render(if (text == null) reply.text else "", running = false,
                        confirmation = reply.confirmation, gestureCount = gestures)
                }
            }
        }
    }

    private fun stopRun() {
        pageCache.invalidate()
        active?.stop()
        controls?.render("正在停止…", running = true, stopping = true)
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        active?.observe()
        syncControls()
    }

    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        pageCache.invalidate()
        active?.observe()
        controls?.adjustPosition()
        syncControls()
    }

    override fun onInterrupt() {
        pageCache.invalidate()
        active?.stop(DeviceFailure.UNAVAILABLE)
    }

    override fun onUnbind(intent: Intent?): Boolean {
        disconnect()
        return super.onUnbind(intent)
    }

    override fun onDestroy() {
        disconnect()
        worker.shutdown()
        unregisterReceiver(screenState)
        super.onDestroy()
    }

    private fun disconnect() {
        active?.stop(DeviceFailure.UNAVAILABLE)
        active = null
        closeControls()
        if (current === this) {
            current = null
            notifyConnection()
        }
    }

    private fun isUnlocked() =
        getSystemService(PowerManager::class.java)?.isInteractive == true &&
            getSystemService(KeyguardManager::class.java)?.isKeyguardLocked == false

    @Suppress("DEPRECATION")
    override fun snapshot(): DeviceState {
        val unlocked = isUnlocked()
        val authorized = current === this
        val display = getSystemService(DisplayManager::class.java)?.getDisplay(Display.DEFAULT_DISPLAY)
        val geometry = display?.let {
            val size = Point()
            it.getRealSize(size)
            DisplayGeometry(it.displayId, it.rotation, size.x, size.y)
        }
        val panel = controls?.takeIf { it.attached }
        val overlayId = panel?.windowId() ?: -1
        val overlayBounds = geometry?.let { panel?.bounds(it) }
        val foreground = if (unlocked && authorized) readForegroundWindow(overlayId) else null
        val windowId = foreground?.second ?: -1
        val bounds = if (foreground != null && geometry != null && (panel == null || overlayBounds != null)) {
            touchableBounds(windowId, geometry, overlayId, overlayBounds)
        } else {
            null
        }
        return DeviceState(authorized, unlocked, foreground?.first, windowId, geometry, bounds, overlayBounds)
    }

    @Suppress("DEPRECATION")
    private fun readForegroundWindow(overlayId: Int, whileEditing: Boolean = false): Pair<String, Int>? {
        val root = rootInActiveWindow ?: return null
        try {
            if (!whileEditing && (overlayId < 0 || root.windowId != overlayId)) {
                return root.packageName?.toString()?.let { it to root.windowId }
            }
        } finally {
            root.recycle()
        }
        // Touching CampCat's own controls can temporarily make that window active.
        // The application must still hold input focus below the non-focusable panel.
        val openWindows = windows
        try {
            val focused = if (whileEditing) openWindows.firstOrNull {
                it.type == AccessibilityWindowInfo.TYPE_APPLICATION && it.displayId == Display.DEFAULT_DISPLAY
            } else openWindows.firstOrNull { it.isFocused }
            if (focused == null) return null
            if (focused.type != AccessibilityWindowInfo.TYPE_APPLICATION ||
                focused.displayId != Display.DEFAULT_DISPLAY
            ) return null
            val app = focused.root ?: return null
            return try {
                app.packageName?.toString()?.let { it to focused.id }
            } finally {
                app.recycle()
            }
        } finally {
            openWindows.forEach { it.recycle() }
        }
    }

    @Suppress("DEPRECATION")
    private fun touchableBounds(
        windowId: Int, display: DisplayGeometry, overlayId: Int, overlay: WindowBounds?,
    ): WindowBounds? {
        // AccessibilityService.windows lists the default display from top to bottom.
        val openWindows = windows
        val above = Region()
        try {
            for (window in openWindows) {
                val region = Region()
                window.getRegionInScreen(region)
                if (window.id == windowId) {
                    if (window.displayId != display.id || window.type != AccessibilityWindowInfo.TYPE_APPLICATION) {
                        return null
                    }
                    region.op(above, Region.Op.DIFFERENCE)
                    region.op(0, 0, display.width, display.height, Region.Op.INTERSECT)
                    if (!region.isRect) return null
                    val bounds = region.bounds
                    return WindowBounds(bounds.left, bounds.top, bounds.right, bounds.bottom)
                }
                if (overlay != null && window.id == overlayId &&
                    window.type == AccessibilityWindowInfo.TYPE_ACCESSIBILITY_OVERLAY
                ) {
                    // DeviceSession excludes the panel separately from captures and gestures.
                    region.op(overlay.left, overlay.top, overlay.right, overlay.bottom, Region.Op.DIFFERENCE)
                }
                above.op(region, Region.Op.UNION)
            }
            return null
        } finally {
            openWindows.forEach { it.recycle() }
        }
    }

    override fun screenshot(displayId: Int, reply: (CaptureResult) -> Unit) {
        val session = active ?: return reply(CaptureResult.Failed(DeviceFailure.UNAVAILABLE))
        val request = ++screenshotRequest
        if (projectionControls) {
            val geometry = snapshot().display
            val projection = ProjectionCaptureService.current
            if (projection == null || geometry == null || geometry.id != displayId) {
                reply(CaptureResult.Failed())
                return
            }
            projection.capture(geometry) {
                if (active === session && !session.shouldStop() && request == screenshotRequest) reply(it)
            }
            return
        }
        takeScreenshot(displayId, mainExecutor, object : TakeScreenshotCallback {
            override fun onSuccess(screenshot: ScreenshotResult) {
                val frame = try {
                    screenshot.hardwareBuffer.use { buffer ->
                        if (active !== session || session.shouldStop() || request != screenshotRequest) {
                            return
                        }
                        // Each session consumes a frame on the worker before requesting another.
                        val size = Math.multiplyExact(buffer.width, buffer.height)
                        if (screenshotPixels.size != size) screenshotPixels = IntArray(size)
                        if (ScreenshotPixels.readArgb(buffer, screenshot.colorSpace, screenshotPixels)) {
                            CapturedFrame(buffer.width, buffer.height, screenshotPixels)
                        } else {
                            null
                        }
                    }
                } catch (_: RuntimeException) {
                    null
                } catch (_: OutOfMemoryError) {
                    screenshotPixels = IntArray(0)
                    null
                }
                reply(frame?.let { CaptureResult.Image(it) } ?: CaptureResult.Failed())
            }

            override fun onFailure(errorCode: Int) {
                reply(
                    when (errorCode) {
                        ERROR_TAKE_SCREENSHOT_INTERVAL_TIME_SHORT -> CaptureResult.Throttled
                        ERROR_TAKE_SCREENSHOT_NO_ACCESSIBILITY_ACCESS ->
                            CaptureResult.Failed(DeviceFailure.UNAVAILABLE)
                        else -> CaptureResult.Failed()
                    },
                )
            }
        })
    }

    override fun gesture(gesture: Gesture, reply: (Boolean) -> Unit) {
        val path = Path().apply {
            moveTo(gesture.x1.toFloat(), gesture.y1.toFloat())
            if (gesture.x1 != gesture.x2 || gesture.y1 != gesture.y2) {
                lineTo(gesture.x2.toFloat(), gesture.y2.toFloat())
            }
        }
        val request = GestureDescription.Builder()
            .setDisplayId(gesture.displayId)
            .addStroke(GestureDescription.StrokeDescription(path, 0L, gesture.durationMs.toLong()))
            .build()
        val accepted = dispatchGesture(request, object : GestureResultCallback() {
            override fun onCompleted(description: GestureDescription) = reply(true)
            override fun onCancelled(description: GestureDescription) = reply(false)
        }, null)
        if (!accepted) reply(false)
    }

    companion object {
        private val observers = mutableSetOf<() -> Unit>()

        @Volatile var current: CampCatAccessibilityService? = null
            private set

        fun addConnectionObserver(observer: () -> Unit) { observers += observer }
        fun removeConnectionObserver(observer: () -> Unit) { observers -= observer }
        private fun notifyConnection() { observers.forEach { it() } }
    }
}
