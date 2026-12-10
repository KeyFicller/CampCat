package com.campcat.edge

import android.app.Activity
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Intent
import android.graphics.PixelFormat
import android.hardware.display.DisplayManager
import android.hardware.display.VirtualDisplay
import android.media.Image
import android.media.ImageReader
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.view.Surface
import java.nio.ByteOrder

internal class ProjectionCaptureService : Service() {
    private val handler = Handler(Looper.getMainLooper())
    private var projection: MediaProjection? = null
    private var display: VirtualDisplay? = null
    private var reader: ImageReader? = null
    private var pending: ((CaptureResult) -> Unit)? = null
    private var requestedGeometry: DisplayGeometry? = null
    private var pixels = IntArray(0)
    private val stopCapture = object : MediaProjection.Callback() {
        override fun onStop() = stopSelf()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    @Suppress("DEPRECATION")
    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val notifications = getSystemService(NotificationManager::class.java)
        notifications.createNotificationChannel(
            NotificationChannel("capture", "屏幕采集", NotificationManager.IMPORTANCE_LOW),
        )
        startForeground(1, Notification.Builder(this, "capture")
            .setSmallIcon(android.R.drawable.ic_menu_camera)
            .setContentTitle("CampCat 正在使用屏幕采集")
            .build())
        val consent = intent?.getParcelableExtra<Intent>("consent")
        if (consent != null && projection == null) {
            try {
                val granted = checkNotNull(getSystemService(MediaProjectionManager::class.java)
                    .getMediaProjection(Activity.RESULT_OK, consent))
                granted.registerCallback(stopCapture, handler)
                projection = granted
                current = this
            } catch (_: RuntimeException) {
                stopSelf(startId)
            }
        } else if (projection == null) {
            stopSelf(startId)
        }
        return START_NOT_STICKY
    }

    fun capture(geometry: DisplayGeometry, reply: (CaptureResult) -> Unit) {
        try {
            pending = null
            val source = prepareReader(geometry)
            // Discard a buffered image before arming the next one-shot read.
            source.acquireLatestImage()?.close()
            requestedGeometry = geometry
            pending = reply
            checkNotNull(display).surface = source.surface
        } catch (_: RuntimeException) {
            pending = null
            reply(CaptureResult.Failed())
        } catch (_: OutOfMemoryError) {
            pending = null
            reply(CaptureResult.Failed())
        }
    }

    fun cancelCapture() {
        pending = null
        display?.surface = null
    }

    private fun prepareReader(geometry: DisplayGeometry): ImageReader {
        // A quarter-turn can swap a virtual display's logical axes. A square
        // surface prevents the compositor from clipping the mirrored viewport.
        val quarterTurn = geometry.rotation == Surface.ROTATION_90 || geometry.rotation == Surface.ROTATION_270
        val side = maxOf(geometry.width, geometry.height)
        val width = if (quarterTurn) side else geometry.width
        val height = if (quarterTurn) side else geometry.height
        reader?.takeIf { it.width == width && it.height == height }?.let { return it }
        val density = resources.displayMetrics.densityDpi
        val next = ImageReader.newInstance(width, height, PixelFormat.RGBA_8888, 2)
        try {
            val previous = display
            if (previous == null) {
                display = checkNotNull(checkNotNull(projection).createVirtualDisplay(
                    "CampCat", width, height, density,
                    DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR, null, null, handler,
                ))
            } else {
                previous.resize(width, height, density)
            }
        } catch (error: RuntimeException) {
            next.close()
            throw error
        }
        reader?.close()
        reader = next
        next.setOnImageAvailableListener(::onImageAvailable, handler)
        return next
    }

    private fun onImageAvailable(source: ImageReader) {
        if (source !== reader) return
        source.acquireLatestImage()?.use { image ->
            val reply = pending ?: return
            pending = null
            val result = try {
                CaptureResult.Image(copyImage(image, checkNotNull(requestedGeometry)))
            } catch (_: RuntimeException) {
                CaptureResult.Failed()
            } catch (_: OutOfMemoryError) {
                CaptureResult.Failed()
            }
            reply(result)
        }
    }

    private fun copyImage(image: Image, geometry: DisplayGeometry): CapturedFrame {
        val plane = image.planes.single()
        check(plane.pixelStride == 4)
        val source = plane.buffer.order(ByteOrder.BIG_ENDIAN)
        check(image.width >= geometry.width && image.height >= geometry.height)
        val size = Math.multiplyExact(geometry.width, geometry.height)
        if (pixels.size != size) pixels = IntArray(size)
        val left = (image.width - geometry.width) / 2
        val top = (image.height - geometry.height) / 2
        val origin = source.position() + top * plane.rowStride + left * plane.pixelStride
        for (y in 0 until geometry.height) {
            val row = origin + y * plane.rowStride
            for (x in 0 until geometry.width) {
                pixels[y * geometry.width + x] = Integer.rotateRight(source.getInt(row + 4 * x), 8)
            }
        }
        return CapturedFrame(geometry.width, geometry.height, pixels)
    }

    override fun onDestroy() {
        if (current === this) current = null
        pending?.invoke(CaptureResult.Failed())
        pending = null
        display?.release()
        reader?.close()
        reader = null
        projection?.unregisterCallback(stopCapture)
        projection?.stop()
        super.onDestroy()
    }

    companion object {
        var current: ProjectionCaptureService? = null
            private set
    }
}
