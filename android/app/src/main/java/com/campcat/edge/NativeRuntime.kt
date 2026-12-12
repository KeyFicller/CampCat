package com.campcat.edge

import java.io.File
import org.json.JSONObject

internal enum class LocateKind { PAGE, TRANSIENT, POPUP, UNKNOWN, AMBIGUOUS, ERROR }

internal data class Located(val kind: LocateKind, val anchor: String?, val message: String = "")

internal data class RunResult(
    val ok: Boolean,
    val message: String,
    val errorCode: String,
    val finalLocation: Located?,
) {
    val finalAnchor: String? get() = finalLocation?.anchor
}

/** Synchronous and single-worker, except for stop(). */
internal class NativeRuntime(
    library: File,
    graph: String,
    private val session: DeviceSession,
    private val templateScale: Double = 1.0,
) : SkillBackend {
    private val pathBytes = library.absolutePath.toByteArray()
    private val graphBytes = graph.toByteArray()

    override fun describe(): String = nativeDescribe(session, pathBytes, graphBytes, templateScale).toString(Charsets.UTF_8)

    override fun checkAnchor(anchor: String): Boolean = decode(
        nativeCheckAnchor(session, pathBytes, graphBytes, templateScale, anchor.toByteArray()),
    ).getBoolean("here")

    override fun locate(): Located {
        val reply = decode(nativeLocate(session, pathBytes, graphBytes, templateScale))
        return Located(
            LocateKind.valueOf(reply.getString("kind").uppercase()),
            reply.optString("anchor").ifEmpty { null },
            session.failure?.description ?: reply.optString("message"),
        )
    }

    override fun navigateTo(anchor: String, allowedEdges: Set<String>): String? {
        val reply = decode(nativeNavigate(session, pathBytes, graphBytes, templateScale,
            anchor.toByteArray(), org.json.JSONArray(allowedEdges.toList()).toString().toByteArray()))
        return if (reply.getBoolean("ok")) null
        else session.failure?.description ?: reply.optString("message").ifBlank { "导航中止" }
    }

    override fun runBundle(name: String): RunResult {
        val reply = decode(nativeRunBundle(session, pathBytes, graphBytes, name.toByteArray(), templateScale))
        val ok = reply.getBoolean("ok")
        val after = if (ok && !session.shouldStop()) locate() else null
        session.failure?.let {
            return RunResult(false, it.description, it.code, after)
        }
        if (after?.kind == LocateKind.ERROR) {
            return RunResult(false, after.message, "location_error", after)
        }
        return RunResult(ok, reply.getString("message"), reply.getString("errorCode"), after)
    }

    fun stop() = session.stop()

    private fun decode(bytes: ByteArray) = JSONObject(bytes.toString(Charsets.UTF_8))

    private external fun nativeLocate(
        session: DeviceSession, library: ByteArray, graph: ByteArray, templateScale: Double,
    ): ByteArray

    private external fun nativeDescribe(
        session: DeviceSession, library: ByteArray, graph: ByteArray, templateScale: Double,
    ): ByteArray

    private external fun nativeCheckAnchor(
        session: DeviceSession, library: ByteArray, graph: ByteArray, templateScale: Double, anchor: ByteArray,
    ): ByteArray

    private external fun nativeNavigate(
        session: DeviceSession, library: ByteArray, graph: ByteArray, templateScale: Double,
        anchor: ByteArray, edges: ByteArray,
    ): ByteArray

    private external fun nativeRunBundle(
        session: DeviceSession, library: ByteArray, graph: ByteArray, name: ByteArray, templateScale: Double,
    ): ByteArray

    companion object {
        init { System.loadLibrary("campcat_edge") }
    }
}
