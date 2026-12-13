package com.campcat.edge

import java.io.File
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class TerminalRoutingTest {
    @Test fun anActionAndItsNavigationEdgeRemainDistinct() {
        val skills = reviewedSkills.sortedBy { it.name }
        fun selected(id: String): String {
            val decision = parseTerminalDecision("""{"decision":"run","skill":"$id"}""", skills) as SkillDecision.Run
            return skills[decision.candidate - 1].name
        }
        assertEquals("sanguo.recruit.free", selected("sanguo.recruit.free"))
        assertEquals("sanguo.map-recruit", selected("sanguo.map-recruit"))
        assertNull(parseTerminalDecision("""{"decision":"run","skill":"sanguo.reports-map"}""", skills))
        assertNull(parseTerminalDecision("""{"decision":"run","skill":"sanguo.recruit.free","confirmed":true}""", skills))
    }

    @Test fun exportFrozenBenchmarkWhenRequested() {
        val output = System.getenv("CAMPCAT_TERMINAL_BENCHMARK_OUTPUT") ?: return
        val fixtures = File(checkNotNull(System.getenv("CAMPCAT_TERMINAL_BENCHMARK_FIXTURES")))
        val graph = Json.parseToJsonElement(fixtures.resolve("graph-sanguo.json").readText()).jsonObject
        val skills = candidates(graph, graph, reviewedSkills)
        assertEquals(reviewedSkills.size, skills.size)
        val grammar = terminalGrammar(skills)
        fixtures.resolve("terminal-cases.jsonl").useLines { cases ->
            File(output).bufferedWriter().use { writer ->
                for (line in cases) {
                    val row = Json.parseToJsonElement(line).jsonObject
                    val history = row.getValue("history").jsonArray.map { message ->
                        val turn = message.jsonObject
                        ChatMessage(turn.getValue("role").jsonPrimitive.content, turn.getValue("text").jsonPrimitive.content)
                    }
                    val messages = terminalMessages(history, row.getValue("anchor").jsonPrimitive.content,
                        skills, graph, reviewedNavigation)
                    val example = buildJsonObject {
                        row.forEach { (key, value) -> put(key, value) }
                        put("prompt", renderLocalMessages(messages))
                        put("grammar", grammar)
                    }
                    writer.appendLine(example.toString())
                }
            }
        }
    }
}
