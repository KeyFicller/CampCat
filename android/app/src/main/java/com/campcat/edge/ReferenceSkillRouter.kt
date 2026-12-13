package com.campcat.edge

import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlin.math.sqrt

internal class ReferenceSkillRouter(bytes: ByteArray, modelSha256: String) {
    private val actions: List<String>
    private val navigation: Set<String>
    private val instructions: String
    private val definitions: Map<String, String>
    private val patterns: Map<String, Regex>
    private val mean: FloatArray
    private val weights: FloatArray

    init {
        val data = ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN)
        val header = ByteArray(8).also { data.get(it) }
        require(header.decodeToString() == "CCHEAD01") { "端侧分类头格式无效。" }
        val metadataSize = data.int
        require(metadataSize in 1..data.remaining()) { "端侧分类头格式无效。" }
        val metadata = Json.parseToJsonElement(ByteArray(metadataSize).also { data.get(it) }.decodeToString()).jsonObject
        require(metadata.getValue("modelSha256").jsonPrimitive.content == modelSha256) { "端侧分类头与模型不匹配。" }
        actions = metadata.getValue("actions").jsonArray.map { it.jsonPrimitive.content }
        navigation = metadata.getValue("navigation").jsonArray.map { it.jsonPrimitive.content }.toSet()
        instructions = metadata.getValue("instructions").jsonPrimitive.content
        definitions = metadata.getValue("definitions").jsonObject.mapValues { it.value.jsonPrimitive.content }
        patterns = metadata.getValue("patterns").jsonObject.mapValues { Regex(it.value.jsonPrimitive.content) }
        require(actions == (definitions.keys + "clarify" + "no_match").sorted() && navigation.all { it in definitions })
        require(data.remaining() == 4 * FEATURE_SIZE * (1 + actions.size)) { "端侧分类头大小无效。" }
        mean = FloatArray(FEATURE_SIZE) { data.float }
        weights = FloatArray(FEATURE_SIZE * actions.size) { data.float }
        require(mean.all(Float::isFinite) && weights.all(Float::isFinite)) { "端侧分类头参数无效。" }
    }

    fun supports(skills: List<ReviewedSkill>) = skills.size == definitions.size && skills.map { it.name }.toSet() == definitions.keys

    data class Request(val prompts: List<String>, val navigationOnly: Boolean)

    fun request(
        history: List<ChatMessage>, anchor: String, skills: List<ReviewedSkill>, graph: JsonObject, edges: Set<String>,
    ): Request {
        require(supports(skills))
        val latest = history.last()
        val resolved = resolve(history)
        val focused = resolved ?: focus(latest.text)
        val normalized = focused?.let { listOf(ChatMessage("user", it)) }
        val messages = terminalMessages(normalized ?: history, anchor, skills, graph, edges)
        val system = messages.first().copy(text = describe(messages.first().text))
        val fullPrompt = renderLocalMessages(listOf(system) + messages.drop(1))
        val prompts = if (normalized != null || history.size == 1) listOf(fullPrompt)
            else listOf(fullPrompt, renderLocalMessages(listOf(system, latest)))
        val query = latest.text
        val stopAtPage = matches("VIEW", query) && matches("VIEW_TARGET", query + resolved.orEmpty()) &&
            !matches("WHOLE_STOP", query) && !matches("AUTHORIZED_ACTION", query)
        return Request(prompts, stopAtPage)
    }

    fun choose(request: Request, hidden: FloatArray, skills: List<ReviewedSkill>): SkillDecision? {
        require(hidden.size == FEATURE_SIZE * request.prompts.size)
        var logits = scores(hidden, 0)
        if (request.prompts.size == 2) {
            val standalone = scores(hidden, FEATURE_SIZE)
            if (margin(standalone) > margin(logits)) logits = standalone
        }
        val chosen = actions.indices.filter { !request.navigationOnly || actions[it] in navigation }
            .maxByOrNull { logits[it] }?.let(actions::get) ?: return null
        return when (chosen) {
            "clarify" -> SkillDecision.Clarify("你希望 CampCat 执行哪个动作？")
            "no_match" -> SkillDecision.NoMatch
            else -> skills.indexOfFirst { it.name == chosen }.takeIf { it >= 0 }?.let { SkillDecision.Run(it + 1) }
        }
    }

    private fun scores(hidden: FloatArray, offset: Int): FloatArray {
        val features = FloatArray(FEATURE_SIZE)
        for (start in 0 until FEATURE_SIZE step HIDDEN_SIZE) {
            var squares = 0.0
            for (i in start until start + HIDDEN_SIZE) squares += hidden[offset + i].toDouble() * hidden[offset + i]
            require(squares > 0 && squares.isFinite()) { "端侧模型未返回可用特征。" }
            val norm = sqrt(squares).toFloat().coerceAtLeast(1e-8f)
            for (i in start until start + HIDDEN_SIZE) features[i] = hidden[offset + i] / norm - mean[i]
        }
        val norm = sqrt(features.sumOf { it.toDouble() * it }).toFloat().coerceAtLeast(1e-8f)
        val values = FloatArray(actions.size)
        for (i in features.indices) {
            val value = features[i] / norm
            for (j in values.indices) values[j] += value * weights[i * values.size + j]
        }
        return values
    }

    private fun margin(scores: FloatArray): Float {
        val sorted = scores.sortedArray()
        return sorted.last() - sorted[sorted.lastIndex - 1]
    }

    private fun describe(system: String): String {
        val location = "        当前位置 "
        val catalog = "可选的最终技能"
        check(location in system && catalog in system)
        val augmented = system.replaceFirst(location, instructions + location)
        val lines = augmented.substringAfter(catalog).lines().joinToString("\n") { line ->
            val fields = line.split(" | ", limit = 3)
            val summary = definitions[fields.first().trim()]
            if (summary == null) line else "${fields[0]} | ${fields[1]} | $summary"
        }
        return augmented.substringBefore(catalog) + catalog + lines
    }

    private fun resolve(history: List<ChatMessage>): String? {
        val prior = history.getOrNull(history.lastIndex - 1) ?: return null
        val latest = history.last()
        if (prior.role != "assistant" || latest.role != "user") return null
        val text = latest.text
        if (!matches("ACT", text) || matches("DEFER", text)) return null
        val quoted = patterns.getValue("QUOTED").findAll(text).toList()
        if (quoted.size == 1 && matches("QUOTED_TARGET", text)) {
            return "请帮我完成这个选项：${quoted.single().groupValues[1]}。"
        }
        val active = patterns.getValue("COMMA").split(text).filterNot { matches("DEFERRED_OPTION", it) }.joinToString("，")
        val first = matches("FIRST", active)
        val second = matches("SECOND", active)
        if (first == second) return null
        val options = splitOptions(prior.text.takeLast(120)) ?: return null
        return "请帮我完成这个选项：${if (second) options[1] else options[0]}。"
    }

    private fun splitOptions(offer: String): List<String>? {
        val text = offer.trim(' ', '。', '？', '?').replace(patterns.getValue("TRAIL"), "").replace(listIntro, "")
        val comma = patterns.getValue("COMMA")
        val connector = patterns.getValue("CONNECTOR")
        for (separator in listOf(semicolon, Regex(comma.pattern + connector.pattern + """\s*"""), comma, listComma, connector)) {
            val parts = separator.split(text).map { part ->
                part.trim(' ', '，', ',', '。', '；', ';', '：', ':', '？', '?')
                    .replace(patterns.getValue("LEAD"), "").trim().replace(optionSuffix, "").trim()
            }.filter(String::isNotEmpty)
            if (parts.size == 2 && parts.all { it.length >= 3 }) return parts
        }
        return null
    }

    private fun focus(text: String): String? {
        val segment = focusedClause.matchEntire(text)?.groupValues?.get(1) ?: return null
        return segment.takeIf { explicitAction.containsMatchIn(it) && !matches("DEFER", it) }
    }

    private fun matches(key: String, text: String) = patterns.getValue(key).containsMatchIn(text)

    companion object {
        const val ASSET_PATH = "models/reference-head.bin"
        private const val HIDDEN_SIZE = 2048
        private const val FEATURE_SIZE = 2 * HIDDEN_SIZE
        private val semicolon = Regex("""[；;]\s*""")
        private val listComma = Regex("、")
        private val listIntro = Regex("""^(?:有两个(?:选项|入口)|你有两种选择|现在有两项|两个(?:选项|入口))\s*[：:]\s*""")
        private val optionSuffix = Regex("是第[一二12](?:个|项|处|类|件)$")
        private val focusedClause = Regex("""不(?:看|开|读|查)[^，,]{2,12}[，,]\s*(.{4,35})""")
        private val explicitAction = Regex("执行|做掉|实际|来一下|来一回|来一发")
    }
}
