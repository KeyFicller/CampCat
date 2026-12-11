package com.campcat.edge

import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull

private const val GRAPH_RULE = "图资料只用于判断页面和路径。只能执行已编号的单步候选。其他边仅供参考。页面上有控件不代表技能会操作它。"
private const val DESCRIPTION_LIMIT = 80
private const val NEARBY_LIMIT = 4
private val whitespace = Regex("[\\s\\p{Z}]+")

internal fun selectionGraphContext(graph: JsonObject, anchor: String, skills: List<ReviewedSkill>): String {
    val descriptions = graph["descriptions"] as? JsonObject
    fun description(id: String): String {
        val text = (descriptions?.get(id) as? JsonPrimitive)?.contentOrNull.orEmpty()
            .replace(whitespace, " ").trim().replace('<', '＜')
        if (text.isEmpty()) return ""
        val points = text.codePoints().limit(DESCRIPTION_LIMIT.toLong()).toArray()
        return " " + JsonPrimitive(String(points, 0, points.size)).toString()
    }

    val destinations = skills.mapTo(mutableSetOf()) { it.to }
    val numberedRoutes = skills.mapTo(mutableSetOf()) { it.from to it.to }
    val routes = (graph["links"] as? JsonArray).orEmpty().mapNotNull { value ->
        val link = value as? JsonObject ?: return@mapNotNull null
        val from = (link["from"] as? JsonPrimitive)?.contentOrNull ?: return@mapNotNull null
        val to = (link["to"] as? JsonPrimitive)?.contentOrNull ?: return@mapNotNull null
        (from to to).takeIf { from != to && it !in numberedRoutes && (from == anchor || from in destinations) }
    }.distinct().sortedWith(compareBy({ it.first == anchor }, { it.first }, { it.second })).take(NEARBY_LIMIT)

    return buildString {
        append(GRAPH_RULE)
        append("\n当前位置 ").append(anchor).append(description(anchor))
        skills.forEachIndexed { index, skill ->
            append("\n候选 ").append(index + 1).append(' ').append(skill.from).append(" -> ")
                .append(skill.to).append(description(skill.to))
        }
        routes.forEach { (from, to) ->
            append("\n参考边 ").append(from).append(" -> ").append(to)
        }
    }
}

internal fun selectionMessages(
    system: String, graphContext: String, history: List<ChatMessage>,
): List<ChatMessage> = if (graphContext.isEmpty()) {
    listOf(ChatMessage("system", system)) + history.takeLast(6)
} else {
    val recent = history.takeLast(4)
    listOf(ChatMessage("system", "$system\n\n$graphContext")) + recent.mapIndexed { i, message ->
        val text = if (i == recent.lastIndex) message.text else message.text.takeLast(120)
        message.copy(text = text.replace('<', '＜'))
    }
}
