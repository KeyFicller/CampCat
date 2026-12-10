package com.campcat.edge

import android.graphics.Bitmap
import android.graphics.ColorSpace
import android.hardware.HardwareBuffer

internal object ScreenshotPixels {
    init { System.loadLibrary("campcat_edge") }

    fun readArgb(buffer: HardwareBuffer, colorSpace: ColorSpace): IntArray? {
        // Read the screenshot directly when its layout and color space are known.
        // MuMu can produce a black bitmap during GPU-backed readback.
        if (colorSpace.isSrgb) readSrgb(buffer)?.let { return it }

        val hardware = Bitmap.wrapHardwareBuffer(buffer, colorSpace) ?: return null
        try {
            val bitmap = hardware.copy(Bitmap.Config.ARGB_8888, false) ?: return null
            try {
                return IntArray(bitmap.width * bitmap.height).also { pixels ->
                    bitmap.getPixels(pixels, 0, bitmap.width, 0, 0, bitmap.width, bitmap.height)
                }
            } finally {
                bitmap.recycle()
            }
        } finally {
            hardware.recycle()
        }
    }

    private external fun readSrgb(buffer: HardwareBuffer): IntArray?
}
