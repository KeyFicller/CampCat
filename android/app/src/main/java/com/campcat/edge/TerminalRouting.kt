package com.campcat.edge

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonObject

private const val TERMINAL_DESCRIPTION_LIMIT = 48
private val terminalId = Regex("[a-z0-9_.-]+")
private val space = Regex("[\\s\\p{Z}]+")

internal fun terminalMessages(
    history: List<ChatMessage>, anchor: String, skills: List<ReviewedSkill>,
    graph: JsonObject, navigation: Set<String>,
): List<ChatMessage> {
    val descriptions = graph["descriptions"] as? JsonObject
    val pages = (skills.flatMap { listOf(it.from, it.to) } + anchor).distinct().sorted().joinToString("\n") { id ->
        val text = (descriptions?.get(id) as? JsonPrimitive)?.contentOrNull.orEmpty().replace(space, " ").trim()
        val points = text.codePoints().limit(TERMINAL_DESCRIPTION_LIMIT.toLong()).toArray()
        "$id | " + String(points, 0, points.size)
    }
    val links = (graph["links"] as? JsonArray).orEmpty().mapNotNull { item ->
        val edge = item as? JsonObject ?: return@mapNotNull null
        if ((edge["name"] as? JsonPrimitive)?.contentOrNull !in navigation) return@mapNotNull null
        val from = (edge["from"] as? JsonPrimitive)?.contentOrNull ?: return@mapNotNull null
        val to = (edge["to"] as? JsonPrimitive)?.contentOrNull ?: return@mapNotNull null
        "$from -> $to"
    }.distinct().sorted().joinToString("\n")
    val menu = skills.joinToString("\n") { "${it.name} | 起点 ${it.from} | ${it.summary}" }
    val system = """
        你为 CampCat 判断用户最后一句是否要求执行，然后选择一个能完成该请求的最终技能。
        仅当用户明确要求开始执行，且用途和约束相符，才返回 {"decision":"run","skill":"技能ID"}。
        路径由程序规划，导航边仅供参考。要求打开页面就选打开页面的技能，要求在页面执行动作就选对应动作。起点与当前位置不同可以正常选。
        只问怎么做、讨论、引用旧命令、否定、先别动、约束不符或无此技能时，返回 {"decision":"no_match"}。
        需要用户选定对象时返回 {"decision":"clarify"}。只输出一个 JSON 对象。
        当前位置 $anchor
        页面说明
        $pages
        已审核导航边
        $links
        可选的最终技能
        $menu
    """.trimIndent()
    val recent = history.takeLast(4)
    return listOf(ChatMessage("system", system.replace('<', '＜'))) +
        recent.mapIndexed { index, message ->
            val text = if (index == recent.lastIndex) message.text else message.text.takeLast(120)
            message.copy(text = text.replace('<', '＜'))
        }
}

internal fun terminalGrammar(skills: List<ReviewedSkill>): String {
    require(skills.isNotEmpty() && skills.all { terminalId.matches(it.name) })
    val ids = skills.joinToString(" | ") { "\"\\\"${it.name}\\\"\"" }
    return """
        root ::= run | clarify | no-match
        run ::= "{\"decision\":\"run\",\"skill\":" ($ids) "}"
        clarify ::= "{\"decision\":\"clarify\"}"
        no-match ::= "{\"decision\":\"no_match\"}"
    """.trimIndent()
}

internal fun parseTerminalDecision(output: String, skills: List<ReviewedSkill>): SkillDecision? {
    val json = runCatching { Json.parseToJsonElement(output.trim()).jsonObject }.getOrNull() ?: return null
    val decision = (json["decision"] as? JsonPrimitive)?.takeIf { it.isString }?.content
    return when (decision) {
        "run" -> {
            if (json.keys != setOf("decision", "skill")) return null
            val skill = (json["skill"] as? JsonPrimitive)?.takeIf { it.isString }?.content ?: return null
            val index = skills.indexOfFirst { it.name == skill }
            if (index < 0) null else SkillDecision.Run(index + 1)
        }
        "clarify" -> if (json.size == 1) SkillDecision.Clarify("你希望 CampCat 执行哪个动作？") else null
        "no_match" -> if (json.size == 1) SkillDecision.NoMatch else null
        else -> null
    }
}
