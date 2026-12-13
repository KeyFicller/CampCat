package com.campcat.edge

import android.content.Context
import android.os.SystemClock
import android.util.AtomicFile
import android.util.Log
import java.io.File

internal class LocalSkillModel(private val context: Context, private val session: DeviceSession) {
    fun complete(prompt: String, grammar: String): String {
        val model = modelFile()
        System.loadLibrary("campcat_llama")
        val start = SystemClock.elapsedRealtime()
        val response = nativeSelect(
            model.absolutePath.encodeToByteArray(),
            prompt.encodeToByteArray(),
            grammar.encodeToByteArray(),
            session,
        ) ?: error("端侧模型未完成推理。")
        Log.i("CampCatModel", "Local inference ${SystemClock.elapsedRealtime() - start} ms")
        return response.decodeToString()
    }

    fun features(prompts: List<String>): FloatArray {
        val model = modelFile()
        System.loadLibrary("campcat_llama")
        val start = SystemClock.elapsedRealtime()
        val response = nativeFeatures(model.absolutePath.encodeToByteArray(),
            prompts.map { it.encodeToByteArray() }.toTypedArray(), session)
            ?: error("端侧模型未完成分类推理。")
        Log.i("CampCatModel", "Local reference inference ${SystemClock.elapsedRealtime() - start} ms")
        return response
    }

    private fun modelFile() = try {
        installModel()
    } catch (_: java.io.IOException) {
        error("无法读取内置模型，请检查设备剩余空间。")
    }

    private fun installModel(): File {
        // Persist only this APK's verified weights and never reopen a partial extraction.
        val target = AtomicFile(File(context.noBackupFilesDir, "${BuildConfig.LOCAL_MODEL_SHA256}.gguf"))
        context.assets.openFd("models/qwen3-1.7b-q4-k-m.gguf").use { asset ->
            if (target.baseFile.length() == asset.length) return target.baseFile
            val output = target.startWrite()
            try {
                asset.createInputStream().use { input ->
                    val buffer = ByteArray(1024 * 1024)
                    var count = input.read(buffer)
                    while (count >= 0) {
                        check(!session.shouldStop()) { "已停止" }
                        output.write(buffer, 0, count)
                        count = input.read(buffer)
                    }
                }
                check(output.channel.size() == asset.length) { "内置模型文件不完整。" }
                target.finishWrite(output)
            } catch (error: Exception) {
                target.failWrite(output)
                throw error
            }
        }
        return target.baseFile
    }

    private external fun nativeSelect(
        path: ByteArray, prompt: ByteArray, grammar: ByteArray, session: DeviceSession,
    ): ByteArray?

    private external fun nativeFeatures(path: ByteArray, prompts: Array<ByteArray>, session: DeviceSession): FloatArray?
}

internal fun localPrompt(
    history: List<ChatMessage>, anchor: String, skills: List<ReviewedSkill>, graphContext: String = "",
): String = renderLocalMessages(
    selectionMessages(selectionInstruction(anchor, skills), graphContext, history), graphContext.isEmpty(),
)

internal fun renderLocalMessages(messages: List<ChatMessage>, shortenHistory: Boolean = false): String =
    buildString {
        for ((index, message) in messages.withIndex()) {
            append("<|im_start|>").append(message.role).append('\n')
            val text = if (!shortenHistory || index == 0 || index == messages.lastIndex) message.text
                else message.text.takeLast(200)
            append(text.replace('<', '＜')).append("<|im_end|>\n")
        }
        // Qwen3's non-thinking assistant prefix.
        append("<|im_start|>assistant\n<think>\n\n</think>\n\n")
    }

internal fun selectionGrammar(count: Int): String {
    require(count > 0)
    val allowed = (1..count).joinToString(" | ") { "\"$it\"" }
    return """
        root ::= run | clarify | no-match
        run ::= "{\"decision\":\"run\",\"candidate\":" ($allowed) "}"
        clarify ::= "{\"decision\":\"clarify\",\"question\":\"" [^"\\\x00-\x1F]{1,48} "\"}"
        no-match ::= "{\"decision\":\"no_match\"}"
    """.trimIndent()
}

internal object SkillModelSettings {
    private fun preferences(context: Context) = context.getSharedPreferences("skill_model", Context.MODE_PRIVATE)

    fun useLocal(context: Context): Boolean =
        BuildConfig.HAS_LOCAL_MODEL && preferences(context).getBoolean("local", true)

    fun save(context: Context, local: Boolean) {
        preferences(context).edit().putBoolean("local", local).apply()
    }
}
