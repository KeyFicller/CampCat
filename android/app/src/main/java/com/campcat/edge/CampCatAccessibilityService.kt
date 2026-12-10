package com.campcat.edge

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.GestureDescription
import android.app.KeyguardManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.res.Configuration
import android.graphics.Bitmap
import android.graphics.Path
import android.graphics.Point
import android.graphics.Region
import android.hardware.display.DisplayManager
import android.os.Build
import android.os.PowerManager
import android.view.Display
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityWindowInfo

internal class CampCatAccessibilityService : AccessibilityService(), DeviceBackend {
    private var active: DeviceSession? = null
    private val screenOff = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            active?.stop(DeviceFailure.LOCKED)
        }
    }

    override fun onCreate() {
        super.onCreate()
        val filter = IntentFilter(Intent.ACTION_SCREEN_OFF)
        if (Build.VERSION.SDK_INT >= 33) {
            registerReceiver(screenOff, filter, Context.RECEIVER_NOT_EXPORTED)
        } else {
            registerReceiver(screenOff, filter)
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

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        active?.observe()
    }

    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        active?.observe()
    }

    override fun onInterrupt() {
        active?.stop(DeviceFailure.UNAVAILABLE)
    }

    override fun onUnbind(intent: Intent?): Boolean {
        disconnect()
        return super.onUnbind(intent)
    }

    override fun onDestroy() {
        disconnect()
        unregisterReceiver(screenOff)
        super.onDestroy()
    }

    private fun disconnect() {
        active?.stop(DeviceFailure.UNAVAILABLE)
        active = null
        if (current === this) {
            current = null
            notifyConnection()
        }
    }

    @Suppress("DEPRECATION")
    override fun snapshot(): DeviceState {
        val unlocked = getSystemService(PowerManager::class.java)?.isInteractive == true &&
            getSystemService(KeyguardManager::class.java)?.isKeyguardLocked == false
        val display = getSystemService(DisplayManager::class.java)?.getDisplay(Display.DEFAULT_DISPLAY)
        val geometry = display?.let {
            val size = Point()
            it.getRealSize(size)
            DisplayGeometry(it.displayId, it.rotation, size.x, size.y)
        }
        val root = if (unlocked && current === this) rootInActiveWindow else null
        return try {
            val windowId = root?.windowId ?: -1
            DeviceState(
                current === this, unlocked, root?.packageName?.toString(), windowId, geometry,
                if (root != null && geometry != null) touchableBounds(windowId, geometry) else null,
            )
        } finally {
            root?.recycle()
        }
    }

    @Suppress("DEPRECATION")
    private fun touchableBounds(windowId: Int, display: DisplayGeometry): WindowBounds? {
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
                above.op(region, Region.Op.UNION)
            }
            return null
        } finally {
            openWindows.forEach { it.recycle() }
        }
    }

    override fun screenshot(displayId: Int, reply: (CaptureResult) -> Unit) {
        takeScreenshot(displayId, mainExecutor, object : TakeScreenshotCallback {
            override fun onSuccess(screenshot: ScreenshotResult) {
                val frame = try {
                    copyFrame(screenshot)
                } catch (_: RuntimeException) {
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

    private fun copyFrame(result: ScreenshotResult): CapturedFrame? = result.hardwareBuffer.use { buffer ->
        val hardware = Bitmap.wrapHardwareBuffer(buffer, result.colorSpace) ?: return null
        try {
            val bitmap = hardware.copy(Bitmap.Config.ARGB_8888, false) ?: return null
            try {
                val argb = IntArray(bitmap.width * bitmap.height)
                bitmap.getPixels(argb, 0, bitmap.width, 0, 0, bitmap.width, bitmap.height)
                CapturedFrame(bitmap.width, bitmap.height, argb)
            } finally {
                bitmap.recycle()
            }
        } finally {
            hardware.recycle()
        }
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
