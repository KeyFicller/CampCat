package com.campcat.edge

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class DeviceSessionTest {
    private val backend = FakeDevice()
    private val session = DeviceSession("target.game", backend) { it.run() }

    @Test fun screenshotPixelsAndGestureUseTheSameDisplayCoordinates() {
        val pixels = intArrayOf(0xff0033ff.toInt(), 0xffff8800.toInt(), 0, 0, 0, 0)
        backend.results.add(CaptureResult.Image(CapturedFrame(3, 2, pixels)))
        assertTrue(session.awaitTarget(200))
        assertArrayEquals(pixels, session.capture(200)!!.argb)
        assertTrue(session.gesture(2, 1, 2, 1, 50))
        assertEquals(Gesture(0, 2, 1, 2, 1, 50), backend.gestures.single())
    }

    @Test fun rotationInvalidatesCapturedCoordinates() {
        armWithFrame()
        backend.state = backend.state.copy(display = DisplayGeometry(0, 1, 2, 3))
        assertFalse(session.gesture(2, 1, 2, 1, 50))
        assertEquals(DeviceFailure.DISPLAY_CHANGED, session.failure)
        assertTrue(backend.gestures.isEmpty())
    }

    @Test fun targetCanFinishRotatingBeforeTheFirstFrame() {
        val landscape = backend.state.copy(
            display = DisplayGeometry(0, 1, 2, 3), windowBounds = WindowBounds(0, 0, 2, 3),
        )
        backend.snapshots.add(backend.state)
        backend.snapshots.add(landscape)
        backend.results.add(CaptureResult.Image(CapturedFrame(2, 3, intArrayOf(0, 1, 2, 3, 4, 5))))

        assertTrue(session.awaitTarget(1_000))
        assertNotNull(session.capture(200))
        assertTrue(session.gesture(1, 2, 1, 2, 50))
    }

    @Test fun templateScaleUsesTheTargetWindowInsideTheDisplay() {
        backend.state = backend.state.copy(
            display = DisplayGeometry(0, 1, 2400, 1080), windowBounds = WindowBounds(240, 40, 2160, 1040),
        )
        assertTrue(session.awaitTarget(500))
        assertEquals(1000.0 / 1440.0, session.templateScale(2560, 1440), 0.000001)
    }

    @Test fun captureThatReturnsAfterTimeoutCannotRestoreInput() {
        assertTrue(session.awaitTarget(500))
        backend.withholdCapture = true
        assertNull(session.capture(30))
        backend.pendingCapture?.invoke(CaptureResult.Image(CapturedFrame(3, 2, IntArray(6))))
        assertFalse(session.gesture(1, 1, 1, 1, 50))
        assertTrue(backend.gestures.isEmpty())
    }

    @Test fun switchAwayAndBackStillStopsTheSession() {
        armWithFrame()
        val original = backend.state
        backend.state = original.copy(packageName = "other.app")
        session.observe()
        backend.state = original
        assertFalse(session.gesture(1, 1, 1, 1, 50))
        assertEquals(DeviceFailure.TARGET_CHANGED, session.failure)
        assertTrue(backend.gestures.isEmpty())
    }

    @Test fun lockedOrRevokedDevicesCannotSendInput() {
        for ((state, expected) in listOf(
            backend.state.copy(unlocked = false) to DeviceFailure.LOCKED,
            backend.state.copy(authorized = false) to DeviceFailure.UNAVAILABLE,
        )) {
            val testDevice = FakeDevice()
            val testSession = DeviceSession("target.game", testDevice) { it.run() }
            assertTrue(testSession.awaitTarget(200))
            assertNotNull(testSession.capture(200))
            testDevice.state = state
            assertFalse(testSession.gesture(1, 1, 1, 1, 50))
            assertEquals(expected, testSession.failure)
            assertTrue(testDevice.gestures.isEmpty())
        }
    }

    @Test fun throttledCaptureWaitsForANewFrameOrTimesOut() {
        backend.results.add(CaptureResult.Throttled)
        assertTrue(session.awaitTarget(200))
        assertNotNull(session.capture(1_000))
        assertEquals(2, backend.captureCalls)

        backend.alwaysThrottle = true
        assertNull(session.capture(50))
        assertEquals(DeviceFailure.CAPTURE_TIMEOUT, session.failure)
        assertFalse(session.gesture(1, 1, 1, 1, 50))
    }

    @Test fun blankGamePixelsAreRetriedEvenWhenTheFloatingControlsAreVisible() {
        backend.state = backend.state.copy(floatingControls = WindowBounds(2, 0, 3, 1))
        backend.results.add(CaptureResult.Image(CapturedFrame(3, 2, intArrayOf(0, 0, 7, 0, 0, 0))))
        val game = CapturedFrame(3, 2, intArrayOf(5, 9, 7, 0, 0, 0))
        backend.results.add(CaptureResult.Image(game))
        assertTrue(session.awaitTarget(500))
        assertEquals(game, session.capture(500))
        assertEquals(2, backend.captureCalls)
        assertTrue(session.gesture(1, 1, 1, 1, 50))
    }

    @Test fun persistentBlankFramesCannotAuthorizeATap() {
        armWithFrame()
        backend.results.add(CaptureResult.Image(CapturedFrame(3, 2, IntArray(6))))
        assertNull(session.capture(50))
        assertEquals(DeviceFailure.BLANK_CAPTURE, session.failure)
        assertFalse(session.gesture(1, 1, 1, 1, 50))
        assertTrue(backend.gestures.isEmpty())
    }

    @Test fun cancelledGestureDoesNotAllowAnotherGesture() {
        armWithFrame()
        backend.gestureCompletes = false
        assertFalse(session.gesture(1, 1, 1, 1, 50))
        assertEquals(DeviceFailure.GESTURE_CANCELLED, session.failure)
        assertFalse(session.gesture(1, 1, 1, 1, 50))
        assertEquals(1, backend.gestures.size)
    }

    @Test fun stoppingWhileAGestureCallbackIsPendingBlocksTheNextInput() {
        armWithFrame()
        backend.onGesture = { session.stop() }
        assertFalse(session.gesture(1, 1, 1, 1, 50))
        assertEquals(DeviceFailure.STOPPED, session.failure)
        assertFalse(session.gesture(1, 1, 1, 1, 50))
        assertEquals(1, backend.gestures.size)
    }

    @Test fun aDifferentWindowCannotInheritAnOldFrame() {
        armWithFrame()
        backend.state = backend.state.copy(windowId = 99)
        assertFalse(session.gesture(1, 1, 1, 1, 50))
        assertEquals(DeviceFailure.FRAME_CHANGED, session.failure)
        assertTrue(backend.gestures.isEmpty())
    }

    @Test fun returningToAnEarlierWindowStillRequiresANewCapture() {
        armWithFrame()
        val original = backend.state
        backend.state = original.copy(windowId = 99)
        session.observe()
        backend.state = original
        session.observe()
        assertFalse(session.gesture(1, 1, 1, 1, 50))
        assertEquals(DeviceFailure.FRAME_CHANGED, session.failure)
        assertTrue(backend.gestures.isEmpty())
    }

    @Test fun windowRoundTripDuringCaptureDiscardsTheInFlightFrame() {
        val original = backend.state
        backend.beforeCaptureReply = {
            backend.state = original.copy(windowId = 99)
            session.observe()
            backend.state = original
            session.observe()
        }
        assertTrue(session.awaitTarget(500))
        assertNull(session.capture(200))
        assertEquals(DeviceFailure.FRAME_CHANGED, session.failure)
    }

    @Test fun pixelsAndGesturesStayWithinTheSelectedWindow() {
        val white = 0xffffffff.toInt()
        val black = 0xff000000.toInt()
        backend.state = backend.state.copy(windowBounds = WindowBounds(1, 0, 3, 2))
        backend.results.add(CaptureResult.Image(CapturedFrame(3, 2, intArrayOf(white, white, black, white, white, white))))

        assertTrue(session.awaitTarget(500))
        assertArrayEquals(intArrayOf(black, white, black, black, white, white), session.capture(200)!!.argb)
        assertFalse(session.gesture(2, 1, 0, 1, 50))
        assertTrue(backend.gestures.isEmpty())
    }

    @Test fun targetWindowMissingFromTheCapturedDisplayStopsInput() {
        armWithFrame()
        backend.state = backend.state.copy(windowBounds = null)
        assertFalse(session.gesture(1, 1, 1, 1, 50))
        assertEquals(DeviceFailure.WINDOW_UNAVAILABLE, session.failure)
        assertTrue(backend.gestures.isEmpty())
    }

    @Test fun floatingControlsMaskTheirPixelsAndBlockGesturesAcrossThem() {
        val white = 0xffffffff.toInt()
        val black = 0xff000000.toInt()
        backend.state = backend.state.copy(floatingControls = WindowBounds(1, 0, 2, 1))
        repeat(2) {
            backend.results.add(CaptureResult.Image(CapturedFrame(3, 2, intArrayOf(white, white, white, white, white, black))))
        }
        assertTrue(session.awaitTarget(500))
        assertArrayEquals(intArrayOf(white, black, white, white, white, black), session.capture(200)!!.argb)
        assertTrue(session.gesture(0, 1, 2, 1, 50))
        assertNotNull(session.capture(200))
        assertFalse(session.gesture(0, 0, 2, 0, 50))
        assertEquals(DeviceFailure.CONTROLS_IN_WAY, session.failure)
        assertEquals(1, backend.gestures.size)
    }

    @Test fun movingFloatingControlsInvalidatesPreviousFrame() {
        armWithFrame()
        backend.state = backend.state.copy(floatingControls = WindowBounds(0, 0, 1, 1))
        session.observe()
        backend.state = backend.state.copy(floatingControls = null)
        session.observe()
        assertFalse(session.gesture(2, 1, 2, 1, 50))
        assertEquals(DeviceFailure.FRAME_CHANGED, session.failure)
        assertTrue(backend.gestures.isEmpty())
    }

    private fun armWithFrame() {
        assertTrue(session.awaitTarget(200))
        assertNotNull(session.capture(200))
    }

    private class FakeDevice : DeviceBackend {
        var state = DeviceState(
            authorized = true,
            unlocked = true,
            packageName = "target.game",
            windowId = 7,
            display = DisplayGeometry(0, 0, 3, 2),
            windowBounds = WindowBounds(0, 0, 3, 2),
        )
        val results = ArrayDeque<CaptureResult>()
        val snapshots = ArrayDeque<DeviceState>()
        val gestures = mutableListOf<Gesture>()
        var alwaysThrottle = false
        var gestureCompletes = true
        var captureCalls = 0
        var onGesture: (() -> Unit)? = null
        var withholdCapture = false
        var pendingCapture: ((CaptureResult) -> Unit)? = null
        var beforeCaptureReply: (() -> Unit)? = null

        override fun snapshot(): DeviceState {
            snapshots.removeFirstOrNull()?.let { state = it }
            return state
        }

        override fun screenshot(displayId: Int, reply: (CaptureResult) -> Unit) {
            captureCalls++
            if (withholdCapture) {
                pendingCapture = reply
                return
            }
            beforeCaptureReply?.invoke()
            reply(
                if (alwaysThrottle) CaptureResult.Throttled else
                    results.removeFirstOrNull() ?: CaptureResult.Image(CapturedFrame(3, 2, intArrayOf(0, 1, 2, 3, 4, 5))),
            )
        }

        override fun gesture(gesture: Gesture, reply: (Boolean) -> Unit) {
            gestures += gesture
            onGesture?.invoke()
            reply(gestureCompletes)
        }
    }
}
