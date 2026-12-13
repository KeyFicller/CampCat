package com.campcat.edge

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class PageCacheTest {
    @Test fun keepsOnlyTheVerifiedPageForTheSameVisibleWindow() {
        val cache = PageCache()
        val page = PageCache.Page("sanguo.map", "signature")
        cache.record(cache.lookup(window), page)
        assertEquals(page, cache.lookup(window).page)
        assertNull(cache.lookup(window.copy(windowId = 42)).page)
        assertNull(cache.lookup(window.copy(floatingControls = WindowBounds(5, 5, 20, 20))).page)
    }

    @Test fun aLateResultCannotRestoreAnInvalidatedPage() {
        val cache = PageCache()
        val pending = cache.lookup(window)
        cache.invalidate()
        cache.record(pending, PageCache.Page("sanguo.map", "signature"))
        assertNull(cache.lookup(window).page)
    }

    private val window = DeviceState(true, true, "test.game", 1, DisplayGeometry(0, 0, 100, 50), WindowBounds(0, 0, 100, 50))
}
