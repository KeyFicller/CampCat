package com.campcat.edge

import io.modelcontextprotocol.kotlin.sdk.client.Client
import io.modelcontextprotocol.kotlin.sdk.client.ClientOptions
import io.modelcontextprotocol.kotlin.sdk.server.Server
import io.modelcontextprotocol.kotlin.sdk.server.ServerOptions
import io.modelcontextprotocol.kotlin.sdk.testing.ChannelTransport
import io.modelcontextprotocol.kotlin.sdk.types.CallToolResult
import io.modelcontextprotocol.kotlin.sdk.types.Implementation
import io.modelcontextprotocol.kotlin.sdk.types.ServerCapabilities
import io.modelcontextprotocol.kotlin.sdk.types.TextContent
import io.modelcontextprotocol.kotlin.sdk.types.ToolSchema
import java.util.concurrent.atomic.AtomicBoolean
import kotlinx.serialization.json.*

internal data class ReviewedSkill(
    val name: String, val from: String, val to: String, val summary: String, val label: String = summary,
    val success: String = "已完成${label}", val confirmation: String? = null,
)

internal val reportsSkill = ReviewedSkill(
    SkillLibrary.BUNDLE, SkillLibrary.START, SkillLibrary.END,
    "从大地图打开个人战报列表。只导航，不读取条目、不标为已读、不花费资源。",
    "个人战报",
    "已打开个人战报",
)

internal val reviewedSkills = listOf(
    reportsSkill,
    ReviewedSkill("sanguo.map-mail", "sanguo.map", "sanguo.mail", "打开信件收件箱，不读信。", "信件", "已打开信件"),
    ReviewedSkill("sanguo.map-recruit", "sanguo.map", "sanguo.recruit", "打开招募页面，不抽卡。", "招募页", "已打开招募页"),
    ReviewedSkill("sanguo.recruit-cardbook", "sanguo.recruit", "sanguo.cardbook",
        "打开武将卡收集图鉴，只浏览。", "武将卡图鉴", "已打开武将卡图鉴"),
    ReviewedSkill("sanguo.recruit.free", "sanguo.recruit", "sanguo.recruit",
        "招募金币武将一次。脚本先尝试免费招募，免费冷却时改为花 300 铜钱招募。", "招募武将",
        confirmation = "先尝试免费招募。若免费冷却，将消耗 300 铜钱。"),
)

internal val reviewedNavigation = setOf(
    "sanguo.reports-map", "sanguo.map-reports", "sanguo.mail-map", "sanguo.map-mail",
    "sanguo.map-recruit", "sanguo.recruit-map", "sanguo.recruit-cardbook", "sanguo.cardbook-recruit",
)

internal interface SkillBackend {
    fun describe(): String
    fun locate(): Located
    fun checkAnchor(anchor: String): Boolean
    fun navigateTo(anchor: String, allowedEdges: Set<String>): String?
    fun runBundle(name: String): RunResult
}

internal class SkillMcp(
    private val backend: SkillBackend, private val reviewed: List<ReviewedSkill>,
    private val allowedEdges: Set<String> = emptySet(), private val confirmedSkill: String? = null,
) {
    private val description by lazy { Json.parseToJsonElement(backend.describe()).jsonObject }
    private val runStarted = AtomicBoolean()

    suspend fun <T> connect(block: suspend (Client) -> T): T {
        val server = Server(
            Implementation("campcat-device", "1.0"),
            ServerOptions(ServerCapabilities(tools = ServerCapabilities.Tools())),
        )
        server.addTool("list_scripts", "List installed CCAT scripts in the current graph") {
            result(buildJsonObject { put("scripts", description.getValue("scripts")) })
        }
        server.addTool("read_graph", "Read the installed graph anchors and script links") {
            result(buildJsonObject {
                for (key in listOf("graph", "anchors", "links")) put(key, description.getValue(key))
                description["descriptions"]?.let { put("descriptions", it) }
            })
        }
        server.addTool("locate", "Locate the current page from a fresh device screenshot") {
            var location = backend.locate()
            if (location.kind == LocateKind.UNKNOWN) location = backend.locate()
            result(buildJsonObject {
                put("kind", location.kind.name)
                location.anchor?.let { put("anchor", it) }
                put("message", location.message)
            })
        }
        server.addTool(
            "run_bundle", "Run an installed reviewed CCAT skill from its required page",
            ToolSchema(
                properties = buildJsonObject {
                    put("name", buildJsonObject { put("type", "string") })
                },
                required = listOf("name"),
            ),
        ) { request ->
            val name = (request.arguments?.get("name") as? JsonPrimitive)?.takeIf { it.isString }?.content
            val skill = reviewed.firstOrNull { it.name == name && it in candidates(description, description, reviewed) }
            when {
                skill == null -> failure("技能未安装或不在已审核的目录中")
                skill.confirmation != null && skill.name != confirmedSkill -> result(buildJsonObject {
                    put("message", "已选择「${skill.label}」。${skill.confirmation}")
                    put("confirmation", skill.name)
                })
                !runStarted.compareAndSet(false, true) -> failure("本次请求已经尝试执行一个技能")
                else -> {
                    if (!backend.checkAnchor(skill.from)) {
                        if (allowedEdges.isEmpty()) return@addTool failure("游戏页面已变化，请回到起始页面后重试")
                        backend.navigateTo(skill.from, allowedEdges)?.let { return@addTool failure(it) }
                        if (!backend.checkAnchor(skill.from)) return@addTool failure("未确认到达技能的起始页面")
                    }
                    val outcome = backend.runBundle(skill.name)
                    val verified = outcome.ok && outcome.finalLocation?.kind == LocateKind.PAGE &&
                        outcome.finalAnchor == skill.to
                    result(buildJsonObject {
                        put("message", if (verified) skill.success else
                            outcome.message.ifBlank { "技能执行后未确认目标页面" })
                        put("skill", skill.name)
                        outcome.finalAnchor?.let { put("anchor", it) }
                    }, error = !verified)
                }
            }
        }
        val client = Client(Implementation("campcat-agent", "1.0"), ClientOptions())
        val (clientTransport, serverTransport) = ChannelTransport.createLinkedPair()
        return try {
            server.createSession(serverTransport)
            client.connect(clientTransport)
            block(client)
        } finally {
            try { client.close() } finally { server.close() }
        }
    }

    private fun failure(message: String) = result(buildJsonObject { put("message", message) }, error = true)

    private fun result(value: JsonObject, error: Boolean = false) = CallToolResult(
        content = listOf(TextContent(value.toString())),
        structuredContent = value,
        isError = error,
    )
}

internal fun candidates(list: JsonObject, graph: JsonObject, reviewed: List<ReviewedSkill>): List<ReviewedSkill> {
    val installed = list.getValue("scripts").jsonArray.map { it.jsonPrimitive.content }.toSet()
    val anchors = graph.getValue("anchors").jsonArray.map { it.jsonPrimitive.content }.toSet()
    val links = graph.getValue("links").jsonArray.map { it.jsonObject }
    return reviewed.filter { skill ->
        skill.name in installed && skill.from in anchors && skill.to in anchors &&
            links.any { link ->
                link["name"]?.jsonPrimitive?.content == skill.name &&
                    link["from"]?.jsonPrimitive?.content == skill.from &&
                    link["to"]?.jsonPrimitive?.content == skill.to
            }
    }.sortedBy { it.name }
}
