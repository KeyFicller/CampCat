package com.campcat.edge

/** One verified page for the current overlay. Never stores or replays a screenshot. */
internal class PageCache {
    data class Page(val anchor: String, val signature: String)
    data class Lookup(val scope: DeviceState, val revision: Long, val page: Page?)

    private var revision = 0L
    private var scope: DeviceState? = null
    private var page: Page? = null

    @Synchronized
    fun lookup(window: DeviceState): Lookup {
        // The transcript can grow during normal use. The signature excludes both overlay footprints.
        val identity = window.copy(floatingControls = window.floatingControls?.let { it.copy(bottom = it.top) })
        return Lookup(identity, revision, page.takeIf { identity == scope })
    }

    @Synchronized
    fun current(lookup: Lookup) = lookup.revision == revision

    @Synchronized
    fun record(lookup: Lookup, verified: Page?) {
        // A late screenshot or locate result cannot repopulate an invalidated cache.
        if (lookup.revision != revision) return
        scope = lookup.scope
        page = verified
    }

    @Synchronized
    fun invalidate() {
        revision++
        scope = null
        page = null
    }
}
