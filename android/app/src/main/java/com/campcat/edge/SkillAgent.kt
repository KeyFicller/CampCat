package com.campcat.edge

import android.content.Context
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonPrimitive

internal fun runSkillRequest(
    context: Context,
    session: DeviceSession,
    history: List<ChatMessage>,
    showStatus: (String) -> Unit,
): SkillReply {
    val useLocal = history.isNotEmpty() && SkillModelSettings.useLocal(context)
    val config = if (history.isEmpty() || useLocal) null else {
        CloudConfig.load(context) ?: return SkillReply("请先在 CampCat 的「云端模型设置」中填写连接信息。")
    }
    val library = SkillLibrary.install(context)
    val scale = session.templateScale(SkillLibrary.REFERENCE_WIDTH, SkillLibrary.REFERENCE_HEIGHT)
    val runtime = NativeRuntime(library, SkillLibrary.GRAPH, session, scale)
    val catalog = listOf(reportsSkill)
    return runBlocking {
        SkillMcp(runtime, catalog).connect { client ->
            suspend fun tool(name: String, arguments: Map<String, String> = emptyMap()): JsonObject =
                checkNotNull(client.callTool(name, arguments).structuredContent) { "设备技能服务未返回结果" }

            val location = tool("locate")
            val anchor = location["anchor"]?.jsonPrimitive?.content
            if (location["kind"]?.jsonPrimitive?.content != "PAGE" || anchor == null) {
                return@connect SkillReply(location["message"]?.jsonPrimitive?.content?.takeIf { it.isNotBlank() }
                    ?: "无法确认当前游戏页面，请回到大地图后重试。")
            }
            val graph = tool("read_graph")
            val skills = candidates(tool("list_scripts"), graph, catalog).filter { it.from == anchor }.take(8)
            if (skills.isEmpty()) return@connect SkillReply("当前页面没有可执行的技能，请回到游戏大地图。")
            if (session.shouldStop()) return@connect SkillReply("已停止")
            val selected = if (history.isEmpty()) {
                skills.singleOrNull { it.name == SkillLibrary.BUNDLE }
                    ?: return@connect SkillReply("当前页面无法运行个人战报技能。")
            } else {
                val decision = try {
                    showStatus(if (useLocal) "端侧模型正在选择技能…" else "正在请云端模型选择技能…")
                    selectSkill(context, session, config, history, anchor, skills, graph)
                } catch (error: java.io.IOException) {
                    return@connect SkillReply("连接云端模型失败，请检查网络和模型设置。")
                }
                when (decision) {
                    is SkillDecision.Run -> skills[decision.candidate - 1]
                    is SkillDecision.Clarify -> return@connect clarificationReply(decision.question, skills)
                    SkillDecision.NoMatch -> return@connect SkillReply("当前技能库里没有适合这个请求的技能。")
                }
            }
            if (session.shouldStop()) return@connect SkillReply("已停止")
            val source = if (useLocal) "端侧模型" else ""
            showStatus("${source}已选择 ${selected.name}，正在设备上执行…")
            val execution = tool("run_bundle", mapOf("name" to selected.name))
            SkillReply(execution.getValue("message").jsonPrimitive.content)
        }
    }
}

private fun selectSkill(
    context: Context, session: DeviceSession, config: CloudConfig?, history: List<ChatMessage>,
    anchor: String, skills: List<ReviewedSkill>, graph: JsonObject,
): SkillDecision {
    if (config == null && !BuildConfig.LOCAL_TARGET_ROUTING) {
        val prompt = localPrompt(history, anchor, skills, selectionGraphContext(graph, anchor, skills))
        val output = LocalSkillModel(context, session).complete(prompt, selectionGrammar(skills.size))
        return parseSkillDecision(output, skills.size) ?: error("端侧模型没有返回有效的技能选择。")
    }
    val messages = targetMessages(history, anchor, skills, graph)
    val options = conversationOptions(history)
    val output = if (config == null) {
        LocalSkillModel(context, session).complete(renderLocalMessages(messages), targetGrammar(skills, options.size))
    } else {
        CloudSkillModel(config).complete(messages)
    }
    return resolveTargetDecision(output, skills, options) ?: error("模型没有返回有效的目标页面。")
}
