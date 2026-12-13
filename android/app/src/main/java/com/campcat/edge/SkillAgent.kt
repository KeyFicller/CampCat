package com.campcat.edge

import android.content.Context
import android.util.Log
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonPrimitive

internal fun runSkillRequest(
    context: Context,
    session: DeviceSession,
    history: List<ChatMessage>,
    confirmedSkill: String? = null,
    pageCache: PageCache? = null,
    showStatus: (String) -> Unit,
): SkillReply {
    if (history.isEmpty() && confirmedSkill == null) return SkillReply("请输入请求。")
    val useLocal = confirmedSkill == null && SkillModelSettings.useLocal(context)
    val useLegacyTarget = useLocal && BuildConfig.LOCAL_TARGET_ROUTING
    val config = if (confirmedSkill != null || useLocal) null else {
        CloudConfig.load(context) ?: return SkillReply("请先在 CampCat 的「云端模型设置」中填写连接信息。")
    }
    val library = SkillLibrary.install(context)
    val scale = session.templateScale(SkillLibrary.REFERENCE_WIDTH, SkillLibrary.REFERENCE_HEIGHT)
    val runtime = NativeRuntime(library, SkillLibrary.GRAPH, session, scale, pageCache)
    val catalog = if (useLegacyTarget) listOf(reportsSkill) else reviewedSkills
    return runBlocking {
        SkillMcp(runtime, catalog, reviewedNavigation, confirmedSkill).connect { client ->
            suspend fun tool(name: String, arguments: Map<String, String> = emptyMap()): JsonObject =
                checkNotNull(client.callTool(name, arguments).structuredContent) { "设备技能服务未返回结果" }

            val location = tool("locate")
            val anchor = location["anchor"]?.jsonPrimitive?.content
            if (location["kind"]?.jsonPrimitive?.content != "PAGE" || anchor == null) {
                return@connect SkillReply(location["message"]?.jsonPrimitive?.content?.takeIf { it.isNotBlank() }
                    ?: "无法确认当前游戏页面。")
            }
            val graph = tool("read_graph")
            val skills = candidates(tool("list_scripts"), graph, catalog)
            if (skills.isEmpty()) return@connect SkillReply("当前游戏未安装可执行的技能。")
            if (session.shouldStop()) return@connect SkillReply("已停止")

            val selected = if (confirmedSkill != null) {
                skills.singleOrNull { it.name == confirmedSkill }
                    ?: return@connect SkillReply("技能未安装或不在已审核的目录中。")
            } else {
                val decision = try {
                    showStatus(if (useLocal) "端侧模型正在选择最终技能…" else "正在请云端模型选择最终技能…")
                    val reference = if (useLocal && BuildConfig.LOCAL_REFERENCE_ROUTING) {
                        context.assets.open(ReferenceSkillRouter.ASSET_PATH).use { input ->
                            ReferenceSkillRouter(input.readBytes(), BuildConfig.LOCAL_MODEL_SHA256)
                        }.takeIf { it.supports(skills) }
                    } else null
                    if (reference != null) {
                        val request = reference.request(history, anchor, skills, graph, reviewedNavigation)
                        val hidden = LocalSkillModel(context, session).features(request.prompts)
                        reference.choose(request, hidden, skills).also { choice ->
                            val label = when (choice) {
                                is SkillDecision.Run -> skills[choice.candidate - 1].name
                                is SkillDecision.Clarify -> "clarify"
                                SkillDecision.NoMatch -> "no_match"
                                null -> "invalid"
                            }
                            Log.i("CampCatModel", "Local reference decision $label")
                        }
                    } else if (useLegacyTarget) {
                        val messages = targetMessages(history, anchor, skills, graph)
                        val options = conversationOptions(history)
                        val output = LocalSkillModel(context, session)
                            .complete(renderLocalMessages(messages), targetGrammar(skills, options.size))
                        resolveTargetDecision(output, skills, options)
                    } else {
                        val messages = terminalMessages(history, anchor, skills, graph, reviewedNavigation)
                        val output = if (useLocal) {
                            LocalSkillModel(context, session).complete(renderLocalMessages(messages), terminalGrammar(skills))
                        } else {
                            CloudSkillModel(checkNotNull(config)).complete(messages)
                        }
                        parseTerminalDecision(output, skills)
                    }
                } catch (_: java.io.IOException) {
                    return@connect SkillReply(if (useLocal) "无法读取内置端侧分类头。" else "连接云端模型失败，请检查网络和模型设置。")
                }
                when (decision) {
                    is SkillDecision.Run -> skills[decision.candidate - 1]
                    is SkillDecision.Clarify -> return@connect if (useLegacyTarget) clarificationReply(decision.question, skills)
                        else SkillReply(decision.question)
                    SkillDecision.NoMatch -> return@connect SkillReply("当前技能库里没有适合这个请求的技能。")
                    null -> return@connect SkillReply("模型没有返回有效的最终技能。")
                }
            }

            if (session.shouldStop()) return@connect SkillReply("已停止")
            val needsConfirmation = selected.confirmation != null && selected.name != confirmedSkill
            if (!needsConfirmation) showStatus("已选择「${selected.label}」，正在导航并执行…")
            val execution = tool("run_bundle", mapOf("name" to selected.name))
            SkillReply(execution.getValue("message").jsonPrimitive.content,
                confirmation = execution["confirmation"]?.jsonPrimitive?.content)
        }
    }
}
