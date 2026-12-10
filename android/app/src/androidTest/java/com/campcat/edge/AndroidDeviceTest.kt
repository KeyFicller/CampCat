package com.campcat.edge

import android.app.UiAutomation
import android.content.ComponentName
import android.content.Intent
import android.graphics.Bitmap
import android.os.SystemClock
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import java.io.File
import java.nio.file.Files
import kotlin.random.Random
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeNotNull
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class AndroidDeviceTest {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()

    @Test fun nativeRuntimeMatchesArgbScreenshotsAndTapsTheTemplateCenter() {
        val folder = Files.createTempDirectory(instrumentation.targetContext.cacheDir.toPath(), "ccat").toFile()
        try {
            val source = pattern(17)
            val destination = pattern(82)
            writeAnchor(folder, "entry", source)
            writeAnchor(folder, "reports", destination)
            val edge = File(folder, "demo.entry-reports").apply { mkdir() }
            File(edge, "main.ccat").writeText("tap(\"button.png\")\nwait_until(\"title.png\", 1000)\n")
            writeTemplate(edge, "button.png", source)
            writeTemplate(edge, "title.png", destination)

            var pixels = frame(source, 7, 6)
            val gestures = mutableListOf<Gesture>()
            val backend = object : DeviceBackend {
                override fun snapshot() =
                    DeviceState(true, true, "test.fixture", 1, DisplayGeometry(0, 0, 32, 24), WindowBounds(0, 0, 32, 24))

                override fun screenshot(displayId: Int, reply: (CaptureResult) -> Unit) =
                    reply(CaptureResult.Image(CapturedFrame(32, 24, pixels)))

                override fun gesture(gesture: Gesture, reply: (Boolean) -> Unit) {
                    gestures += gesture
                    pixels = frame(destination, 13, 4)
                    reply(true)
                }
            }
            val session = DeviceSession("test.fixture", backend) { it.run() }
            assertTrue(session.awaitTarget(500))
            val runtime = NativeRuntime(folder, "demo", session)
            assertEquals(Located(LocateKind.PAGE, "demo.entry"), runtime.locate())

            val result = runtime.runBundle("demo.entry-reports")
            assertTrue(result.message, result.ok)
            assertEquals("demo.reports", result.finalAnchor)
            assertEquals(Gesture(0, 11, 10, 11, 10, 40), gestures.single())

            runtime.stop()
            assertFalse(runtime.runBundle("demo.entry-reports").ok)
            assertEquals(1, gestures.size)
        } finally {
            folder.deleteRecursively()
        }
    }

    @Test fun authorizedServiceCapturesAndTapsFixtureThenStopsOnAppSwitch() {
        instrumentation.getUiAutomation(UiAutomation.FLAG_DONT_SUPPRESS_ACCESSIBILITY_SERVICES)
        val required = InstrumentationRegistry.getArguments().getString("campcatRequireAccessibility") == "true"
        val service = waitForService(if (required) 12_000 else 3_000)
        if (!required) assumeNotNull(service)
        checkNotNull(service) { "Enable CampCat accessibility service on the test device" }

        val testContext = instrumentation.context
        val fixture = Intent()
            .setComponent(ComponentName(testContext.packageName, DeviceFixtureActivity::class.java.name))
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        testContext.startActivity(fixture)
        var opened: DeviceSession? = null
        instrumentation.runOnMainSync { opened = service.openSession(testContext.packageName) }
        val session = checkNotNull(opened)
        try {
            val ready = session.awaitTarget(8_000)
            assertTrue(session.failure.toString(), ready)
            val before = awaitColor(session, DeviceFixtureActivity.BEFORE)
            assertNotNull(session.failure.toString(), before)
            requireNotNull(before)
            val firstButtonPixel = before.argb.indexOf(DeviceFixtureActivity.BUTTON)
            assertTrue("Fixture button is visible in the captured window", firstButtonPixel >= 0)
            val left = firstButtonPixel % before.width
            val top = firstButtonPixel / before.width
            val right = (left until before.width).firstOrNull {
                before.argb[top * before.width + it] != DeviceFixtureActivity.BUTTON
            } ?: before.width
            val x = (left + right) / 2
            val bottom = (top until before.height).firstOrNull {
                before.argb[it * before.width + x] != DeviceFixtureActivity.BUTTON
            } ?: before.height
            val y = (top + bottom) / 2
            val tapped = session.gesture(x, y, x, y, 50)
            assertTrue(session.failure.toString(), tapped)
            assertNotNull(session.failure.toString(), awaitColor(session, DeviceFixtureActivity.AFTER))

            val activity = Intent(instrumentation.targetContext, MainActivity::class.java)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            instrumentation.targetContext.startActivity(activity)
            val deadline = SystemClock.uptimeMillis() + 5_000
            while (!session.shouldStop() && SystemClock.uptimeMillis() < deadline) {
                SystemClock.sleep(50)
            }
            assertEquals(DeviceFailure.TARGET_CHANGED, session.failure)
            assertFalse(session.gesture(x, y, x, y, 50))
        } finally {
            instrumentation.runOnMainSync { service.closeSession(session) }
        }
    }

    private fun waitForService(timeoutMs: Int): CampCatAccessibilityService? {
        val deadline = SystemClock.uptimeMillis() + timeoutMs
        while (SystemClock.uptimeMillis() < deadline) {
            CampCatAccessibilityService.current?.let { return it }
            SystemClock.sleep(50)
        }
        return null
    }

    private fun awaitColor(session: DeviceSession, color: Int): CapturedFrame? {
        val deadline = SystemClock.uptimeMillis() + 5_000
        while (SystemClock.uptimeMillis() < deadline && !session.shouldStop()) {
            val frame = session.capture(2000) ?: return null
            if (frame.argb[frame.width * (frame.height / 2) + frame.width / 2] == color) return frame
            SystemClock.sleep(100)
        }
        return null
    }

    private fun writeAnchor(folder: File, name: String, pixels: IntArray) {
        val bundle = File(folder, "demo.$name").apply { mkdir() }
        File(bundle, "main.ccat").writeText("if (has(\"anchor.png\")) { return true }\nreturn false\n")
        File(bundle, "golden.md").writeText("---\nkind: page\n---\n$name\n")
        writeTemplate(bundle, "anchor.png", pixels)
    }

    private fun writeTemplate(folder: File, name: String, pixels: IntArray) {
        val bitmap = Bitmap.createBitmap(pixels, 8, 8, Bitmap.Config.ARGB_8888)
        try {
            File(folder, name).outputStream().use { assertTrue(bitmap.compress(Bitmap.CompressFormat.PNG, 100, it)) }
        } finally {
            bitmap.recycle()
        }
    }

    private fun pattern(seed: Int): IntArray {
        val random = Random(seed)
        return IntArray(64) { 0xff000000.toInt() or random.nextInt(0x1000000) }
    }

    private fun frame(pattern: IntArray, x: Int, y: Int) = IntArray(32 * 24) { 0xff181818.toInt() }.also {
        for (row in 0 until 8) {
            pattern.copyInto(it, (y + row) * 32 + x, row * 8, (row + 1) * 8)
        }
    }
}
