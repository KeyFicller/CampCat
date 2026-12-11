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
): String {
    val useLocal = history.isNotEmpty() && SkillModelSettings.useLocal(context)
    val config = if (history.isEmpty() || useLocal) null else {
        CloudConfig.load(context) ?: return "请先在 CampCat 的「云端模型设置」中填写连接信息。"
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
                return@connect location["message"]?.jsonPrimitive?.content?.takeIf { it.isNotBlank() }
                    ?: "无法确认当前游戏页面，请回到大地图后重试。"
            }
            val graph = tool("read_graph")
            val skills = candidates(tool("list_scripts"), graph, catalog).filter { it.from == anchor }.take(8)
            if (skills.isEmpty()) return@connect "当前页面没有可执行的技能，请回到游戏大地图。"
            if (session.shouldStop()) return@connect "已停止"
            val selected = if (history.isEmpty()) {
                skills.singleOrNull { it.name == SkillLibrary.BUNDLE }
                    ?: return@connect "当前页面无法运行个人战报技能。"
            } else {
                val graphContext = selectionGraphContext(graph, anchor, skills)
                val decision = if (useLocal) {
                    showStatus("端侧模型正在选择技能…")
                    LocalSkillModel(context, session).select(history, anchor, skills, graphContext)
                } else {
                    showStatus("正在请云端模型选择技能…")
                    try {
                        CloudSkillModel(checkNotNull(config)).select(history, anchor, skills, graphContext)
                    } catch (error: java.io.IOException) {
                        return@connect "连接云端模型失败，请检查网络和模型设置。"
                    }
                }
                when (decision) {
                    is SkillDecision.Run -> skills[decision.candidate - 1]
                    is SkillDecision.Clarify -> return@connect decision.question
                    SkillDecision.NoMatch -> return@connect "当前技能库里没有适合这个请求的技能。"
                }
            }
            if (session.shouldStop()) return@connect "已停止"
            val source = if (useLocal) "端侧模型" else ""
            showStatus("${source}已选择 ${selected.name}，正在设备上执行…")
            val execution = tool("run_bundle", mapOf("name" to selected.name))
            execution.getValue("message").jsonPrimitive.content
        }
    }
}
