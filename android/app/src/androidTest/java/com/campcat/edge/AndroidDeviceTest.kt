package com.campcat.edge

import android.app.UiAutomation
import android.accessibilityservice.AccessibilityServiceInfo
import android.content.ComponentName
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Rect
import android.os.ParcelFileDescriptor
import android.os.SystemClock
import android.view.InputDevice
import android.view.MotionEvent
import android.view.accessibility.AccessibilityNodeInfo
import android.view.accessibility.AccessibilityWindowInfo
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import java.io.File
import java.nio.file.Files
import kotlin.random.Random
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Assume.assumeNotNull
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class AndroidDeviceTest {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()

    @Test fun nativeRuntimeMatchesArgbScreenshotsAndTapsTheTemplateCenter() = verifyRuntime(1)

    @Test fun nativeRuntimeScalesAnchorsAndActionsToTheTargetWindow() = verifyRuntime(2)

    @Test fun pageCacheReusesTheSameFrameSignatureAcrossRequestsAndRelocatesOnChange() {
        val folder = Files.createTempDirectory(instrumentation.targetContext.cacheDir.toPath(), "page-cache").toFile()
        try {
            val entry = pattern(17)
            val reports = pattern(82)
            writeAnchor(folder, "entry", entry)
            writeAnchor(folder, "reports", reports)
            var pixels = frame(entry, 7, 6)
            var captures = 0
            var window = DeviceState(true, true, "test.fixture", 1, DisplayGeometry(0, 0, 32, 24),
                WindowBounds(0, 0, 32, 24), WindowBounds(27, 0, 32, 6))
            val backend = object : DeviceBackend {
                override fun snapshot() = window
                override fun screenshot(displayId: Int, reply: (CaptureResult) -> Unit) {
                    captures++
                    reply(CaptureResult.Image(CapturedFrame(32, 24, pixels.copyOf())))
                }
                override fun gesture(gesture: Gesture, reply: (Boolean) -> Unit) = error("Locate must not tap")
            }
            val cache = PageCache()
            fun locate(): Located {
                val session = DeviceSession("test.fixture", backend) { it.run() }
                assertTrue(session.awaitTarget(500))
                return NativeRuntime(folder, "demo", session, pageCache = cache).locate()
            }
            assertEquals(Located(LocateKind.PAGE, "demo.entry"), locate())
            val remembered = checkNotNull(cache.lookup(window).page)
            window = window.copy(floatingControls = WindowBounds(27, 0, 32, 12))
            assertEquals(Located(LocateKind.PAGE, "demo.entry"), locate())
            assertSame(remembered, cache.lookup(window).page)
            pixels = frame(reports, 13, 4)
            assertEquals(Located(LocateKind.PAGE, "demo.reports"), locate())
            assertEquals("demo.reports", cache.lookup(window).page?.anchor)
            assertEquals(3, captures)
        } finally {
            folder.deleteRecursively()
        }
    }

    @Test fun packagedReferenceModelSelectsSkillsThroughLlamaOnAndroid() {
        assumeTrue("Reference model APK required", BuildConfig.LOCAL_REFERENCE_ROUTING)
        val context = instrumentation.targetContext
        val backend = object : DeviceBackend {
            override fun snapshot(): DeviceState = error("Selection does not need a screenshot")
            override fun screenshot(displayId: Int, reply: (CaptureResult) -> Unit) = error("Selection does not capture")
            override fun gesture(gesture: Gesture, reply: (Boolean) -> Unit) = error("Selection does not tap")
        }
        val session = DeviceSession("test.fixture", backend) { it.run() }
        val runtime = NativeRuntime(SkillLibrary.install(context), SkillLibrary.GRAPH, session)
        val graph = kotlinx.serialization.json.Json.parseToJsonElement(runtime.describe()) as kotlinx.serialization.json.JsonObject
        val skills = candidates(graph, graph, reviewedSkills)
        val router = context.assets.open(ReferenceSkillRouter.ASSET_PATH).use {
            ReferenceSkillRouter(it.readBytes(), BuildConfig.LOCAL_MODEL_SHA256)
        }
        assertTrue(router.supports(skills))
        val model = LocalSkillModel(context, session)
        fun selected(vararg history: ChatMessage): String {
            val request = router.request(history.toList(), "sanguo.map", skills, graph, reviewedNavigation)
            val decision = router.choose(request, model.features(request.prompts), skills) as SkillDecision.Run
            return skills[decision.candidate - 1].name
        }
        assertEquals("sanguo.map-reports", selected(ChatMessage("user", "打开个人战报")))
        assertEquals("sanguo.map-recruit", selected(ChatMessage("user", "先打开招募页面，只看不要抽。")))
        assertEquals("sanguo.map-mail", selected(ChatMessage("assistant", "可以打开个人战报，也可以打开信件收件箱。"),
            ChatMessage("user", "打开第二项。")))
        assertEquals(0, session.completedGestures)
    }

    private fun verifyRuntime(referenceMagnification: Int) {
        val folder = Files.createTempDirectory(instrumentation.targetContext.cacheDir.toPath(), "ccat").toFile()
        try {
            val source = pattern(17)
            val destination = pattern(82)
            writeAnchor(folder, "entry", source, referenceMagnification)
            writeAnchor(folder, "reports", destination, referenceMagnification)
            val edge = File(folder, "demo.entry-reports").apply { mkdir() }
            File(edge, "main.ccat").writeText("tap(\"button.png\")\nwait_until(\"title.png\", 1000)\n")
            writeTemplate(edge, "button.png", source, referenceMagnification)
            writeTemplate(edge, "title.png", destination, referenceMagnification)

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
            val templateScale = session.templateScale(32 * referenceMagnification, 24 * referenceMagnification)
            val runtime = NativeRuntime(folder, "demo", session, templateScale)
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

    @Test fun nativeRuntimeMatchesPackagedRoundButtonAtPhoneResolution() {
        val context = instrumentation.targetContext
        assumeTrue("Packaged skill is required", SkillLibrary.isPackaged(context))
        val library = SkillLibrary.install(context)
        val original = File(File(library, SkillLibrary.BUNDLE), "reports_scroll_btn.png")
        val folder = Files.createTempDirectory(context.cacheDir.toPath(), "round-ccat").toFile()
        try {
            val anchor = pattern(19)
            writeAnchor(folder, "entry", anchor)
            val edge = File(folder, "demo.entry-reports").apply { mkdir() }
            original.copyTo(File(edge, original.name))
            File(edge, "main.ccat").writeText("tap(\"reports_scroll_btn.png\")\n")
            val width = 2400
            val height = 1080
            val left = 250
            val top = 800
            val pixels = IntArray(width * height) { 0xff254060.toInt() }
            for (y in 0 until 8) {
                anchor.copyInto(pixels, (80 + y) * width + 50, y * 8, (y + 1) * 8)
            }
            val button = checkNotNull(BitmapFactory.decodeFile(original.path))
            val buttonWidth = button.width
            val buttonHeight = button.height
            val crop = IntArray(buttonWidth * buttonHeight)
            try {
                button.getPixels(crop, 0, buttonWidth, 0, 0, buttonWidth, buttonHeight)
            } finally {
                button.recycle()
            }
            for (y in 0 until buttonHeight) {
                for (x in 0 until buttonWidth) {
                    val pixel = crop[y * buttonWidth + x]
                    if (pixel ushr 24 == 255) pixels[(top + y) * width + left + x] = pixel
                }
            }
            val gestures = mutableListOf<Gesture>()
            val backend = object : DeviceBackend {
                override fun snapshot() = DeviceState(
                    true, true, "test.fixture", 1, DisplayGeometry(0, 1, width, height),
                    WindowBounds(0, 0, width, height),
                )
                override fun screenshot(displayId: Int, reply: (CaptureResult) -> Unit) =
                    reply(CaptureResult.Image(CapturedFrame(width, height, pixels)))
                override fun gesture(gesture: Gesture, reply: (Boolean) -> Unit) {
                    gestures += gesture
                    reply(true)
                }
            }
            val session = DeviceSession("test.fixture", backend) { it.run() }
            assertTrue(session.awaitTarget(1_000))
            val result = NativeRuntime(folder, "demo", session).runBundle("demo.entry-reports")
            assertTrue(result.message, result.ok)
            assertEquals("demo.entry", result.finalAnchor)
            assertEquals(
                result.message, listOf(Gesture(0, left + buttonWidth / 2, top + buttonHeight / 2,
                    left + buttonWidth / 2, top + buttonHeight / 2, 40)),
                gestures,
            )
        } finally {
            folder.deleteRecursively()
        }
    }

    @Test fun authorizedServiceCapturesAndTapsFixtureThenStopsOnAppSwitch() {
        val automation = instrumentation.getUiAutomation(UiAutomation.FLAG_DONT_SUPPRESS_ACCESSIBILITY_SERVICES)
        automation.serviceInfo = automation.serviceInfo.apply {
            flags = flags or AccessibilityServiceInfo.FLAG_RETRIEVE_INTERACTIVE_WINDOWS
        }
        val required = InstrumentationRegistry.getArguments().getString("campcatRequireAccessibility") == "true"
        val service = waitForService(if (required) 12_000 else 3_000)
        if (!required) assumeNotNull(service)
        checkNotNull(service) { "Enable CampCat accessibility service on the test device" }

        val testContext = instrumentation.context
        val fixture = Intent()
            .setComponent(ComponentName(testContext.packageName, DeviceFixtureActivity::class.java.name))
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        testContext.startActivity(Intent(fixture).addFlags(Intent.FLAG_ACTIVITY_CLEAR_TASK))
        var opened: DeviceSession? = null
        instrumentation.runOnMainSync {
            assertTrue(service.showControls(testContext.packageName))
            opened = service.openSession(testContext.packageName)
        }
        val session = checkNotNull(opened)
        try {
            assertNotNull("Controls should appear on the fixture", awaitControl(automation, "输入请求"))
            automation.waitForIdle(500, 8_000)
            val input = checkNotNull(awaitControl(automation, "输入请求"))
            val ready = session.awaitTarget(8_000)
            assertTrue(session.failure.toString(), ready)
            val before = awaitColor(session, DeviceFixtureActivity.BEFORE)
            assertNotNull(session.failure.toString(), before)
            requireNotNull(before)
            assertEquals(
                0xff000000.toInt(), before.argb[input.centerY() * before.width + input.centerX()],
            )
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
            val after = awaitColor(session, DeviceFixtureActivity.AFTER)
            assertNotNull(session.failure.toString(), after)
            assertSame(before.argb, checkNotNull(after).argb)

            val activity = Intent(instrumentation.targetContext, MainActivity::class.java)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            instrumentation.targetContext.startActivity(activity)
            val deadline = SystemClock.uptimeMillis() + 5_000
            while (!session.shouldStop() && SystemClock.uptimeMillis() < deadline) {
                SystemClock.sleep(50)
            }
            assertEquals(DeviceFailure.TARGET_CHANGED, session.failure)
            assertFalse(session.gesture(x, y, x, y, 50))
            assertTrue("Controls should hide when leaving the target", awaitHidden(automation))
            instrumentation.runOnMainSync { service.closeSession(session) }

            testContext.startActivity(fixture)
            val originalInput = checkNotNull(awaitControl(automation, "输入请求"))
            val title = checkNotNull(awaitControl(automation, "CampCat"))
            dragUp(automation, title)
            assertNotNull(awaitControl(automation, "输入请求", originalInput))

            val close = checkNotNull(awaitControl(automation, "关闭"))
            tap(automation, close)
            assertTrue("Closing should remove the floating controls", awaitHidden(automation))
        } finally {
            instrumentation.runOnMainSync {
                service.closeSession(session)
                service.closeControls()
            }
        }
    }

    @Test fun compactOverlayCanCollapseSendStopAndConfirm() {
        val automation = instrumentation.getUiAutomation(UiAutomation.FLAG_DONT_SUPPRESS_ACCESSIBILITY_SERVICES)
        automation.serviceInfo = automation.serviceInfo.apply {
            flags = flags or AccessibilityServiceInfo.FLAG_RETRIEVE_INTERACTIVE_WINDOWS
        }
        val required = InstrumentationRegistry.getArguments().getString("campcatRequireAccessibility") == "true"
        val current = waitForService(if (required) 12_000 else 3_000)
        if (!required) assumeNotNull(current)
        val service = checkNotNull(current) { "Enable CampCat accessibility service on the test device" }
        val testContext = instrumentation.context
        val fixture = Intent().setComponent(ComponentName(testContext.packageName, DeviceFixtureActivity::class.java.name))
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TASK)
        testContext.startActivity(fixture)
        lateinit var panel: SkillControls
        val sent = java.util.concurrent.atomic.AtomicReference<String>()
        val confirmed = java.util.concurrent.atomic.AtomicReference<String>()
        instrumentation.runOnMainSync {
            panel = SkillControls(service, testContext.packageName, { text ->
                sent.set(text)
                panel.record("user", text)
                panel.render("正在选择技能…", running = true)
            }, { confirmed.set(it) }, {
                panel.record("assistant", "已停止。")
                panel.render("", running = false)
            }, { panel.hide() })
            panel.show()
        }
        try {
            tapControl(automation, "收起悬浮窗")
            assertNotNull(awaitControl(automation, "展开悬浮窗"))
            assertNull(findControl(automation, "输入请求"))
            tapControl(automation, "展开悬浮窗")
            assertNotNull(awaitControl(automation, "收起悬浮窗"))
            assertNull(findControl(automation, "打开战报"))
            tapControl(automation, "输入请求")
            ParcelFileDescriptor.AutoCloseInputStream(automation.executeShellCommand("input text open_reports")).use {
                it.readBytes()
            }
            tapControl(automation, "发送")
            assertNotNull(awaitControl(automation, "正在选择技能…"))
            assertEquals("open_reports", sent.get())
            assertNull(findControl(automation, "收起悬浮窗"))
            tapControl(automation, "停止")
            assertNotNull(awaitControl(automation, "已停止。"))
            tapControl(automation, "收起悬浮窗")
            tapControl(automation, "展开悬浮窗")
            assertNotNull(awaitControl(automation, "已停止。"))
            instrumentation.runOnMainSync {
                assertEquals(listOf("open_reports", "已停止。"), panel.history().map { it.text })
            }

            instrumentation.runOnMainSync {
                panel.render("若免费冷却，将消耗 300 铜钱。", running = false, confirmation = "sanguo.recruit.free")
            }
            assertNotNull(awaitControl(automation, "若免费冷却，将消耗 300 铜钱。"))
            tapControl(automation, "取消")
            assertNull(confirmed.get())
            assertNotNull(awaitControl(automation, "已取消。"))
            instrumentation.runOnMainSync {
                panel.render("若免费冷却，将消耗 300 铜钱。", running = false, confirmation = "sanguo.recruit.free")
            }
            tapControl(automation, "确认执行")
            instrumentation.waitForIdleSync()
            assertEquals("sanguo.recruit.free", confirmed.get())
        } finally {
            instrumentation.runOnMainSync { panel.hide() }
        }
    }

    private fun tapControl(automation: UiAutomation, label: String) {
        assertNotNull(label, awaitControl(automation, label))
        automation.waitForIdle(200, 5_000)
        tap(automation, checkNotNull(awaitControl(automation, label)) { "Control $label is no longer visible" })
    }

    private fun findControl(automation: UiAutomation, label: String): Rect? {
        fun find(node: AccessibilityNodeInfo): Rect? {
            if (!node.isVisibleToUser) return null
            val labels = listOf(node.text, node.contentDescription, node.hintText)
            if (node.isEnabled && labels.any { it?.toString() == label }) {
                return Rect().also(node::getBoundsInScreen)
            }
            for (i in 0 until node.childCount) node.getChild(i)?.let(::find)?.let { return it }
            return null
        }
        return automation.windows.asSequence()
            .filter { it.type == AccessibilityWindowInfo.TYPE_ACCESSIBILITY_OVERLAY }
            .mapNotNull { it.root }.mapNotNull(::find).firstOrNull()
    }

    private fun awaitControl(automation: UiAutomation, label: String, before: Rect? = null): Rect? {
        val deadline = SystemClock.uptimeMillis() + 8_000
        while (SystemClock.uptimeMillis() < deadline) {
            val bounds = findControl(automation, label)
            if (bounds != null && bounds != before) return bounds
            SystemClock.sleep(30)
        }
        return null
    }

    private fun dragUp(automation: UiAutomation, bounds: Rect) {
        val x = bounds.centerX()
        val y = bounds.centerY()
        val command = automation.executeShellCommand("input swipe $x $y $x ${y - 140} 300")
        ParcelFileDescriptor.AutoCloseInputStream(command).use { it.readBytes() }
    }

    private fun awaitHidden(automation: UiAutomation): Boolean {
        val deadline = SystemClock.uptimeMillis() + 3_000
        while (SystemClock.uptimeMillis() < deadline) {
            if (automation.windows.none {
                    it.type == AccessibilityWindowInfo.TYPE_ACCESSIBILITY_OVERLAY && it.title == "CampCat"
                }
            ) return true
            SystemClock.sleep(30)
        }
        return false
    }

    private fun tap(automation: UiAutomation, bounds: Rect) {
        val start = SystemClock.uptimeMillis()
        for (action in listOf(MotionEvent.ACTION_DOWN, MotionEvent.ACTION_UP)) {
            val event = MotionEvent.obtain(
                start, SystemClock.uptimeMillis(), action, bounds.exactCenterX(), bounds.exactCenterY(), 0,
            )
            try {
                event.source = InputDevice.SOURCE_TOUCHSCREEN
                assertTrue(automation.injectInputEvent(event, true))
            } finally {
                event.recycle()
            }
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
            if (frame.argb[frame.width * (frame.height / 2) + frame.width / 10] == color) return frame
            SystemClock.sleep(100)
        }
        return null
    }

    private fun writeAnchor(folder: File, name: String, pixels: IntArray, magnification: Int = 1) {
        val bundle = File(folder, "demo.$name").apply { mkdir() }
        File(bundle, "main.ccat").writeText("if (has(\"anchor.png\")) { return true }\nreturn false\n")
        File(bundle, "golden.md").writeText("---\nkind: page\n---\n$name\n")
        writeTemplate(bundle, "anchor.png", pixels, magnification)
    }

    private fun writeTemplate(folder: File, name: String, pixels: IntArray, magnification: Int = 1) {
        val side = 8 * magnification
        val reference = IntArray(side * side) { index ->
            pixels[index / side / magnification * 8 + index % side / magnification]
        }
        val bitmap = Bitmap.createBitmap(reference, side, side, Bitmap.Config.ARGB_8888)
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
